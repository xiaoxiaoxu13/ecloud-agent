"""NL2SQL 模块（B 负责，契约见 docs/contract.md）。

一句话：**LLM 主路径 + 规则兜底**。
配了 LLM Key 就走大模型做 Schema Linking 和 SQL 生成；没配 Key、或模型报错时，
自动退回规则版（A 的基线实现），保证离线、断网演示和契约测试都稳。

trace 步骤（工具名固定，不许自创）：
    schema_linking → nl2sql_generate → sql_validate → sql_execute
    （执行失败时追加 sql_repair）

三条铁律（契约要求）：
    1. 绝不抛异常给上层 —— 所有失败都走返回值里的 error 字段
    2. 返回值必须 JSON 可序列化
    3. 不许 print —— 用 trace.step 留痕，用 logger 记日志

作者：B
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

from app.core.config import settings
from app.core.logging_setup import get_logger
from app.services import llm, semantic, sql_engine

logger = get_logger(__name__)

# SQL 自修复最多重试几次（每次把报错信息喂回模型）
MAX_REPAIR_ATTEMPTS = 1


# =====================================================================
# 提示词
# =====================================================================

_SCHEMA_LINKING_SYSTEM = """你是企业数据分析助手，负责把用户问题翻译成结构化的查询意图。

只输出一个 JSON 对象，不要任何解释或 Markdown 代码块。字段如下：
{
  "table": "命中的表名，或 null",
  "metric_label": "指标中文名，如 销售额；或 null",
  "metric_expr": "指标聚合表达式，如 SUM(amount)；或 null",
  "dimension_column": "分组维度字段名，如 region；或 null",
  "dimension_label": "分组维度中文名，如 地区；或 null",
  "where": ["SQL 过滤条件数组，如 month = '2024-01'"],
  "reason": "一句话说明为什么选这张表和这些字段",
  "rewritten_question": "改写后的规范问句，如：指标=销售额；维度=地区；筛选=month='2024-01'",
  "need_clarification": false,
  "clarification_question": null,
  "confidence": 0.0
}

规则：
1. 指标必须来自给定 schema 的 metrics 列表，表达式照抄，不要自己发明。
2. 指标自带的 default_where 必须体现在 where 里（例如 status = '已完成'），否则口径不一致。
3. 用户说"按/各/分/每"才是分组维度；只说"线上渠道的订单数"是过滤，不是分组。
4. 年份用 substr(month, 1, 4) = '2024'，月份用 month = '2024-01'，不要用 order_date 做时间聚合。
5. 用户可能用同义词、简称或错别字，请映射到 schema 里的标准取值。
6. 信息不足以确定指标时，把 need_clarification 设为 true 并给出 clarification_question。
7. confidence 是你对本次识别的把握，0~1 之间的小数。
"""

_SQL_GENERATE_SYSTEM = """你是 SQLite 专家。根据表结构、查询意图和用户问题，写出一条可执行的 SELECT 语句。

要求：
1. 只输出 SQL 本身，不要 Markdown 代码块，不要解释。
2. 只允许单条 SELECT / WITH 语句，禁止任何写操作。
3. 表名、字段名必须来自给定结构，不要编造。
4. 分组统计用 GROUP BY，排名用 ORDER BY ... DESC。
5. 输出列用中文别名，方便展示给评委，例如 SUM(amount) AS 销售额。
"""

_SQL_REPAIR_SYSTEM = """你是 SQLite 专家。下面这条 SQL 执行报错了，请修正它。

只输出修正后的 SQL，不要解释，不要 Markdown 代码块，保持单条 SELECT / WITH 语句。
"""

_ANSWER_SYSTEM = """你是数据分析助手。根据用户问题和 SQL 查询结果，用一到两句话给出结论。

要求：
1. 必须包含具体数字，金额加千分位（如 22,043,600 元）。
2. 不要罗列全部数据行；多组结果时只说前几组并说明总组数。
3. 不要出现"根据 SQL""数据库返回"这类字眼，直接给结论。
4. 查询结果为空时，说明在该条件下没有数据。
"""


# =====================================================================
# 规则版兜底（**全部从语义层读取**，不再硬编码表名/列名/指标名）
#
# 设计：schema_description.json 是唯一事实来源。
#   - 指标：business_metrics（label / aliases / formula / default_where）
#   - 字段：columns（name / chinese_name / aliases / enum / type）
#   - 过滤取值：直接查库拿真实值（semantic.values），不维护别名表
# 这样 A 改数据层时，这里不必跟着改 —— 之前硬编码 sales_orders/channel/category
# 就是数据层换掉后规则版全线失配的根因。
# =====================================================================

_AGG_EXPR_RE = re.compile(r"^(sum|count|avg|max|min)\s*\(\s*(?:\w+\s*\.\s*)?(\w+)\s*\)$", re.I)
_GROUP_MARKERS = ("按", "各", "分", "每", "排名", "排行", "对比", "top", "最高", "最低")

# 销售冠军这类"公式不是聚合"的指标：需要专门 SQL 形态，不能套模板
_CHAMPION_WORDS = ("冠军", "销冠", "业绩冠军", "销售第一")
# Top-N：前 3 名 / 排名前 2 / top3
_TOP_N_PATTERN = re.compile(r"(?:前|top)\s*([0-9一二三四五]+)\s*(?:名|位|个)?", re.I)
_TOP_N_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5}

# 时间正则在 [P0] 修复中把写死的 `20\d{2}` 放宽为 `\d{4}`：
# 原来只认 20xx 年，导致"1999年/1998年"这类**非 20xx 年份的时间条件被静默丢弃**，
# SQL 退化成不带时间过滤的全量聚合 —— 会对用户给出错误的总数（且置信度仍是 0.85）。
# 见 docs 里的鲁棒性专项测试报告 #13 / #16。
# 再加数字边界 `(?<!\d)…(?!\d)`：放宽成 `\d{4}` 后，"12345年""订单号98765年" 这类
# 长数字会被截取后四位当成年份（实测 year=2345 / 8765），边界保护把这种误匹配挡掉。
_MONTH_PATTERN = re.compile(r"(?<!\d)(\d{4})(?!\d)\s*年\s*(\d{1,2})\s*月")
_MONTH_ITEM_PATTERN = re.compile(
    r"(?:(?<!\d)(\d{4})(?!\d)\s*年\s*)?(?<!\d)(\d{1,2})\s*月"
)
_YEAR_PATTERN = re.compile(r"(?<!\d)(\d{4})(?!\d)\s*年")
# 季度：2024年第一季度 / 2024Q1 / 2024 年 2 季度（年份放宽为任意四位 + 数字边界）
_QUARTER_PATTERN = re.compile(
    r"(?<!\d)(\d{4})(?!\d)\s*年?\s*(?:第\s*)?([一二三四1234])\s*季度"
    r"|(?<!\d)(\d{4})(?!\d)\s*[Qq]([1-4])"
)
_QUARTER_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "1": 1, "2": 2, "3": 3, "4": 4}
_MOM_WORDS = ("环比",)

# 跨表关联规则：规则版只覆盖这一条（B 的 LLM 路径可自行推断）
_JOIN_RULES: Dict[Tuple[str, str], str] = {
    ("sales", "employees"): "{sales}.salesperson = {employees}.name",
}


def _metric_expr(formula: str) -> Optional[str]:
    """把语义层公式转成可直接使用的聚合表达式：'SUM(sales.amount)' -> 'SUM(amount)'。

    非聚合公式（销售冠军的整条 SELECT、增长率的算术式）返回 None —— 由专门分支处理，
    不要硬塞进模板 SQL。
    """
    match = _AGG_EXPR_RE.match(str(formula or "").strip())
    if not match:
        return None
    return f"{match.group(1).upper()}({match.group(2)})"


def _normalize_schema(desc: Dict[str, Any]) -> Dict[str, Any]:
    """把语义层归一化成统一的「表 -> {columns, metrics}」视图。

    兼容两种字段写法（早期 name/alias + 表内 metrics；当前 table_name/chinese_name +
    顶层 business_metrics），下游（规则版 Linking、LLM 的 schema_brief、default_where 查询）
    只认这一种结构，避免再出现"改了数据层、代码全瞎"的情况。
    """
    metrics_by_table: Dict[str, List[Dict[str, Any]]] = {}
    for metric in desc.get("business_metrics", []) or []:
        label = metric.get("metric") or metric.get("name") or ""
        if not label:
            continue
        formula = str(metric.get("formula") or metric.get("expr") or "")
        metrics_by_table.setdefault(str(metric.get("table") or ""), []).append({
            "name": label,
            "expr": _metric_expr(formula) or formula,
            "formula": formula,
            "synonyms": [str(a) for a in (metric.get("aliases") or metric.get("synonyms") or [])],
            "default_where": [str(w) for w in (metric.get("default_where") or [])],
            "description": metric.get("description") or "",
        })

    tables: List[Dict[str, Any]] = []
    for table in desc.get("tables", []) or []:
        name = table.get("table_name") or table.get("name") or ""
        if not name:
            continue
        columns: List[Dict[str, Any]] = []
        for col in table.get("columns", []) or []:
            columns.append({
                "name": col.get("name") or "",
                "type": col.get("type") or "",
                "alias": col.get("chinese_name") or col.get("alias") or "",
                "aliases": [str(a) for a in (col.get("aliases") or [])],
                "enum": [str(v) for v in (col.get("enum") or [])],
                "unit": col.get("unit") or "",
                "note": col.get("note") or col.get("format") or "",
            })
        tables.append({
            "name": name,
            "alias": table.get("chinese_name") or table.get("alias") or name,
            "description": table.get("description") or "",
            "grain": table.get("grain") or "",
            "columns": columns,
            "metrics": metrics_by_table.get(name) or list(table.get("metrics") or []),
            "caveats": list(table.get("caveats") or []),
        })
    return {"tables": tables}


@lru_cache(maxsize=1)
def _schema_desc() -> Dict[str, Any]:
    """语义层（归一化视图，带缓存）。调用方只读，不要修改返回值。"""
    try:
        return _normalize_schema(sql_engine.get_schema_description() or {})
    except Exception as exc:
        logger.warning("读取 schema 描述失败：%s", exc)
        return {"tables": []}


# --------------------------------------------------------------------- 识别
def _all_metrics() -> List[Dict[str, Any]]:
    """语义层里登记的全部指标（标准名 + 同义词 -> 指标定义）。"""
    metrics: List[Dict[str, Any]] = []
    for table in _schema_desc().get("tables", []):
        for metric in table.get("metrics", []):
            metrics.append({**metric, "table": table["name"], "table_alias": table["alias"]})
    return metrics


def _match_metric(question: str) -> Optional[Dict[str, Any]]:
    """最长匹配优先：先说指标（语义层），再退到数值列的中文名/同义词。

    语义层没登记的数值列（例如 quantity=销售数量）也要能用 —— 否则
    "查询2024年3月的销售数量" 会因为"没有这个指标"被误判成需要澄清。
    """
    best: Optional[Dict[str, Any]] = None
    best_len = 0
    # “销售总数量”与“销售数量”是同一个聚合指标；只规范指标措辞，
    # 原问题仍用于时间、人员、地区和状态过滤。
    metric_question = re.sub(r"总(?=数量|销量|额)", "", question)

    for metric in _all_metrics():
        for word in [metric["name"], *(metric.get("synonyms") or [])]:
            if word and word in metric_question and len(str(word)) > best_len:
                # label 是 B 的下游代码沿用的键名，这里与 name 保持一致，避免两边改名
                best, best_len = {**metric, "label": metric["name"], "kind": "agg"}, len(str(word))

    if best:
        # 「专门 SQL 形态」的指标：语义层里它的 formula 本身就是**一整条 SELECT 语句**
        # （如销售冠军：`SELECT salesperson ... WHERE status='已完成' ... LIMIT 1`）。
        # 判据取自语义层，而不是只认写死的 _CHAMPION_WORDS ——
        # 否则在语义层加一个口语别名（"老大"）之后，指标能被匹配到，
        # 却因为词表里没有它而被判成 unsupported，整条链路退化成澄清反问。
        formula_upper = str(best.get("formula") or "").strip().upper()
        is_statement_metric = formula_upper.startswith("SELECT")
        if (is_statement_metric
                or any(w in question for w in _CHAMPION_WORDS)
                or best["name"] in _CHAMPION_WORDS):
            best["kind"] = "champion"
            best["expr"] = "COUNT(*)"       # 占位，冠军走专门的 SQL 形态
        elif not _metric_expr(best.get("formula") or ""):
            best["kind"] = "unsupported"    # 如"增长率"：公式不是聚合，需要两个期间
        return best

    for table in _schema_desc().get("tables", []):
        for col in table.get("columns", []):
            if (col.get("type") or "").upper() not in ("REAL", "INTEGER"):
                continue
            for label in [col.get("alias"), *(col.get("aliases") or [])]:
                if label and label in metric_question and len(str(label)) > best_len:
                    best, best_len = {
                        "name": label, "label": label, "expr": f"SUM({col['name']})",
                        "formula": f"SUM({col['name']})", "synonyms": [], "default_where": [],
                        "table": table["name"], "table_alias": table["alias"], "kind": "agg",
                    }, len(str(label))
    return best


def _match_dimension(question: str) -> Optional[Dict[str, str]]:
    """分组维度：必须有明确分组意图（按/各/分/每/排名…），否则不做 GROUP BY。"""
    if not any(marker in question for marker in _GROUP_MARKERS):
        return None
    for table in _schema_desc().get("tables", []):
        for col in table.get("columns", []):
            if (col.get("type") or "").upper() not in ("TEXT", ""):
                continue
            if col["name"] in ("month", "hire_date", "id"):
                continue
            for label in semantic.dimension_labels(col["name"]):
                if label and len(str(label)) >= 2 and str(label) in question:
                    return {"column": col["name"], "label": col.get("alias") or col["name"],
                            "table": table["name"]}
    return None


def _parse_month_list(question: str) -> List[str]:
    """识别用和/及/顿号连接的离散月份，后项可继承前项年份。

    “1月至3月”不是离散列表，不在这里按两个端点处理。
    """
    matches = list(_MONTH_ITEM_PATTERN.finditer(question))
    if len(matches) < 2:
        return []
    separators = [question[a.end():b.start()] for a, b in zip(matches, matches[1:])]
    if any(re.search(r"至|到|[-~～]", s) for s in separators):
        return []
    if not all(re.search(r"和|及|与|、|,|，", s) for s in separators):
        return []
    year = None
    months: List[str] = []
    for match in matches:
        year = match.group(1) or year
        month = int(match.group(2))
        if year is None or not 1 <= month <= 12:
            return []
        value = f"{year}-{month:02d}"
        if value not in months:
            months.append(value)
    return months


def _wants_total(question: str) -> bool:
    return any(word in question for word in (
        "总销售", "销售总", "总金额", "总数量", "总销量", "总额", "总计", "合计", "汇总", "统计",
    ))


def _match_filters(question: str, table: Optional[str]) -> List[str]:
    """时间 + 取值过滤。取值直接查库里的真实值，不维护别名表。"""
    where: List[str] = []
    quarter = _parse_quarter(question)
    month_match = _MONTH_PATTERN.search(question)
    month_list = _parse_month_list(question)
    if quarter:
        where.append(f"month BETWEEN '{quarter[0]}' AND '{quarter[1]}'")
    elif len(month_list) > 1:
        where.append("month IN (" + ", ".join(f"'{m}'" for m in month_list) + ")")
    elif month_match:
        where.append(f"month = '{month_match.group(1)}-{int(month_match.group(2)):02d}'")
    else:
        year_match = _YEAR_PATTERN.search(question)
        if year_match:
            where.append(f"substr(month, 1, 4) = '{year_match.group(1)}'")

    if not table:
        return where
    prefix = f"{table}."
    for key, values in semantic.values().items():
        if not key.startswith(prefix):
            continue
        column = key.split(".", 1)[1]
        for value in values:
            if value and value in question:
                clause = f"{column} = '{value}'"
                if clause not in where:
                    where.append(clause)
                break
    return where


# =====================================================================
# 时间条件识别与合并（LLM 路径与规则路径的口径对齐）
# =====================================================================
_TIME_COLUMN_RE = re.compile(r"\bmonth\b", re.IGNORECASE)


def _is_time_clause(clause: str) -> bool:
    """判断一段文本是否作用于时间列 `month`。

    用途有二：
      ① 判断 LLM 返回的 where 里**有没有**时间条件；
      ② 判断 LLM 生成的整条 SQL 里**有没有**引用 month。
    """
    return bool(_TIME_COLUMN_RE.search(str(clause or "")))


def _merge_where(primary: List[str], fallback: List[str]) -> List[str]:
    """把兜底条件合并进主体条件：按归一化文本去重，保持原顺序。

    去重键做了空白归一 + 小写，避免 `month = '2024-01'` 与
    `month  =  '2024-01'` 被当成两条不同条件重复拼接。
    """
    merged: List[str] = []
    seen = set()
    for clause in list(primary) + list(fallback):
        text = str(clause or "").strip()
        if not text:
            continue
        key = re.sub(r"\s+", " ", text).lower()
        if key in seen:
            continue
        seen.add(key)
        merged.append(text)
    return merged


def _match_join(question: str, base_table: Optional[str]) -> Optional[Dict[str, Any]]:
    """问句点名了**另一张表**的列（如 employees.职位）→ 需要跨表关联。"""
    if not base_table:
        return None
    tables = {t["name"]: t for t in _schema_desc().get("tables", [])}
    for (base, other), condition in _JOIN_RULES.items():
        if base != base_table or other not in tables:
            continue
        other_columns = tables[other].get("columns", [])

        # ① 另一张表上的取值过滤（如 employees.department = '销售部'）
        extra_where: List[str] = []
        for key, values in semantic.values().items():
            if not key.startswith(f"{other}."):
                continue
            column = key.split(".", 1)[1]
            for value in values:
                if value and value in question:
                    extra_where.append(f"e.{column} = '{value}'")
                    break

        # ② 另一张表被点名的列（如 职位）
        for col in other_columns:
            if col["name"] == "id":
                continue
            for label in [col.get("alias"), *(col.get("aliases") or [])]:
                if label and len(str(label)) >= 2 and str(label) in question:
                    return {"table": other, "column": col["name"], "label": col.get("alias"),
                            "on": condition, "extra_where": extra_where}
    return None


def _parse_quarter(question: str) -> Optional[Tuple[str, str]]:
    """'2024年第一季度' -> ('2024-01', '2024-03')。"""
    match = _QUARTER_PATTERN.search(question)
    if not match:
        return None
    if match.group(1):
        year, quarter = match.group(1), _QUARTER_NUM.get(match.group(2), 0)
    else:
        year, quarter = match.group(3) or "", int(match.group(4))
    if not year or not quarter:
        return None
    return f"{year}-{(quarter - 1) * 3 + 1:02d}", f"{year}-{quarter * 3:02d}"


def _parse_top_n(question: str) -> Optional[int]:
    match = _TOP_N_PATTERN.search(question)
    if not match:
        return None
    raw = match.group(1)
    value = _TOP_N_NUM.get(raw) if raw in _TOP_N_NUM else int(raw) if raw.isdigit() else None
    return value if value and value > 0 else None


def _month_minus_one(month: str) -> str:
    year, mon = (int(part) for part in month.split("-"))
    mon -= 1
    if mon == 0:
        year, mon = year - 1, 12
    return f"{year}-{mon:02d}"


def _linking_by_rules(question: str, trace) -> Dict[str, Any]:
    """规则版 Schema Linking（兜底路径）—— 指标/维度/过滤全部来自语义层 + 库里真实取值。"""
    with trace.step("schema_linking", {"question": question, "mode": "rules"}) as s:
        metric = _match_metric(question)
        dimension = _match_dimension(question)
        # “分别统计1月和2月的销售额”按月份分组；“销售”这个字段别名
        # 本身不能把这类句子误判成按销售员分组。明确指定的其他维度仍保留。
        explicit_dimension = dimension and any(
            re.search(r"(?:按|各|分|每)\s*" + re.escape(str(label)), question)
            for label in semantic.dimension_labels(dimension["column"]) if label
        )
        if (len(_parse_month_list(question)) > 1
                and any(word in question for word in ("分别", "各月", "按月", "每月"))
                and not explicit_dimension):
            dimension = {"column": "month", "label": "月份", "table": "sales"}
        where = _match_filters(question, (metric or {}).get("table"))
        join = _match_join(question, (metric or {}).get("table"))

        # 具体过滤值优先于分组：说"华东地区的销售额"是要过滤，而非按地区拆开
        if dimension and not any(m in question for m in ("按", "各", "分", "每")):
            column = dimension["column"]
            if any(w.startswith(f"{column} ") for w in where):
                dimension = None

        s["output"] = {
            "mode": "rules",
            "metric": metric["name"] if metric else None,
            "metric_kind": metric.get("kind") if metric else None,
            "dimension": dimension["label"] if dimension else None,
            "filters": where,
            "table": metric.get("table") if metric else None,
            "join": join["table"] if join else None,
        }
        return {
            "metric": metric,
            "dimension": dimension,
            "where": where,
            "join": join,
            "columns": _used_columns(metric, dimension, where),
            "reason": (
                f"语义层命中指标「{metric['name']}」"
                + (f"，按「{dimension['label']}」分组" if dimension else "")
                + (f"，关联 {join['table']}" if join else "")
                if metric else ""
            ),
            "mode": "rules",
        }


async def _linking_by_llm(
    question: str,
    history: Optional[List[dict]],
    schema_brief: str,
    trace,
) -> Dict[str, Any]:
    """LLM 版 Schema Linking。返回结构与规则版一致，方便下游共用。"""
    with trace.step("schema_linking", {"question": question, "mode": "llm"}) as s:
        messages = [{"role": "system", "content": _SCHEMA_LINKING_SYSTEM}]
        ctx = _history_context(history)
        if ctx:
            messages.append({"role": "user", "content": f"最近的对话上下文：\n{ctx}"})
        messages.append({
            "role": "user",
            "content": f"表结构：\n{schema_brief}\n\n用户问题：{question}",
        })

        parsed = await _llm_json(messages)
        table = parsed.get("table")
        metric_expr = parsed.get("metric_expr")

        metric = None
        if table and metric_expr:
            metric = {
                "table": table,
                "expr": metric_expr,
                "label": parsed.get("metric_label") or metric_expr,
                "default_where": _default_where_for(table, parsed.get("metric_label")),
            }

        dimension = None
        if parsed.get("dimension_column"):
            dimension = {
                "column": parsed["dimension_column"],
                "label": parsed.get("dimension_label") or parsed["dimension_column"],
            }

        where = [w for w in (parsed.get("where") or []) if isinstance(w, str)]

        # ---- [修复] 用规则路径的时间条件兜底 ----
        # 根因：当 LLM 成功返回指标时，query() 不会再调用 _linking_by_rules()，
        # 于是 _match_filters() 的时间正则（年 / 月 / 季度）**根本不执行**，
        # where 完全由模型输出决定。模型一旦漏掉日期条件，
        # "查询1999年的销售额" 就退化成 `SELECT SUM(amount) FROM sales` ——
        # 返回全量数据，属于**答错**而不是"查不到"（鲁棒性用例 #13 / #16）。
        #
        # 为什么只补时间条件、不补取值条件：
        #   时间条件是**互斥**的（两条不同时间过滤 AND 在一起必然 0 行），
        #   所以只在模型完全没给时间条件时补，绝不与模型的条件叠加；
        #   而 region/salesperson/status 这类取值等值条件模型通常能正确提取，
        #   强行补上反而可能 AND 进一个模型刻意省略的过滤。
        rule_where = _match_filters(question, table)
        rule_time = [w for w in rule_where if _is_time_clause(w)]
        llm_time = [w for w in where if _is_time_clause(w)]
        merged_time: List[str] = []
        if rule_time and not llm_time:
            where = _merge_where(where, rule_time)
            merged_time = rule_time

        s["output"] = {
            "mode": "llm",
            "table": table,
            "metric": metric["label"] if metric else None,
            "dimension": dimension["label"] if dimension else None,
            "filters": where,
            "reason": parsed.get("reason"),
            # 可解释性：把"规则路径补了哪些时间条件"显式记下来，
            # 否则无法区分"模型自己写对了"与"规则兜底补上的"
            "rule_time_fallback": merged_time or None,
        }
        return {
            "metric": metric,
            "dimension": dimension,
            "where": where,
            "columns": _used_columns(metric, dimension, where),
            "reason": parsed.get("reason"),
            "rewritten_question": parsed.get("rewritten_question"),
            "need_clarification": bool(parsed.get("need_clarification")),
            "clarification_question": parsed.get("clarification_question"),
            "confidence": _clamp01(parsed.get("confidence"), 0.75),
            "mode": "llm",
        }


# =====================================================================
# SQL 生成 / 校验 / 自修复
# =====================================================================

def _generate_sql_by_template(question: str, linking: Dict[str, Any]) -> Optional[str]:
    """规则版模板 SQL（兜底）。

    覆盖：聚合 / Top-N / 多表关联 / 销售冠军 / 环比 / 时间过滤下的按产品拆分。
    linking 会被回写 kind / top_n / implicit_dimension，供答案模板分支使用。
    """
    metric = linking.get("metric")
    if not metric:
        return None
    if metric.get("kind") == "unsupported":
        return None                       # 需要两个期间的指标（增长率）→ 由上层澄清

    table = metric["table"]
    expr = metric.get("expr") or f"SUM({metric.get('column') or 'amount'})"
    label = metric.get("label") or metric["name"]
    where = list(metric.get("default_where") or []) + list(linking.get("where") or [])
    dimension = linking.get("dimension")
    join = linking.get("join")

    # ---- ① 销售冠军：专门的 SQL 形态（口径由语义层的 default_where 提供）----
    if metric.get("kind") == "champion":
        where = [w for w in where if not w.startswith("salesperson")]
        linking["kind"] = "champion"
        return (
            f"SELECT salesperson AS 销售员, SUM(amount) AS 销售额\n"
            f"FROM {table}"
            + (f"\nWHERE {' AND '.join(where)}" if where else "")
            + "\nGROUP BY salesperson\nORDER BY 销售额 DESC\nLIMIT 1"
        )

    # ---- ② 环比：LAG 窗口函数。必须先在 CTE 里物化窗口，再在外层 WHERE 过滤，
    #         否则同层过滤会把上一行裁掉，LAG 返回 NULL。
    if any(w in question for w in _MOM_WORDS):
        target_match = _MONTH_PATTERN.search(question)
        if not target_match:
            return None
        target = f"{target_match.group(1)}-{int(target_match.group(2)):02d}"
        base_filters = [w for w in where if not w.startswith(("month", "substr(month"))]
        linking["kind"] = "mom"
        return (
            "WITH monthly AS (\n"
            f"  SELECT month, {expr} AS 月{label}\n"
            f"  FROM {table}"
            + (f"\n  WHERE {' AND '.join(base_filters)}" if base_filters else "")
            + "\n  GROUP BY month\n"
            "), with_prev AS (\n"
            f"  SELECT month, 月{label}, LAG(月{label}) OVER (ORDER BY month) AS 上月{label}\n"
            "  FROM monthly\n"
            ")\n"
            f"SELECT month AS 月份, 月{label}, 上月{label},\n"
            f"       ROUND((月{label} - 上月{label}) * 100.0 / 上月{label}, 2) AS 环比增长率\n"
            "FROM with_prev\n"
            f"WHERE month = '{target}'\n"
            "LIMIT 5"
        )

    # ---- ③ 多表关联：问句点名了另一张表的列（如 employees.职位 / 部门）----
    if join:
        dim = dimension or {"column": "salesperson", "label": "销售员"}
        extra = list(join.get("extra_where") or [])
        aliased = [w if w.startswith(("s.", "e.")) else f"s.{w}" for w in where + extra]
        on_clause = join["on"].format(sales="s", employees="e")
        linking["dimension"] = dim
        linking["kind"] = "join"
        return (
            f"SELECT s.{dim['column']} AS {dim['label']}, e.{join['column']} AS {join['label']}, "
            f"{expr} AS {label}\n"
            f"FROM {table} s\n"
            f"JOIN {join['table']} e ON {on_clause}"
            + (f"\nWHERE {' AND '.join(aliased)}" if aliased else "")
            + f"\nGROUP BY s.{dim['column']}, e.{join['column']}\nORDER BY 3 DESC"
        )

    # ---- ④ 有月份/季度过滤但没说拆分维度 → 默认按产品拆开（口径约定：既给明细又给合计）----
    if (dimension is None and table == "sales" and not _wants_total(question)
            and any(w.startswith(("month", "substr(month")) for w in where)):
        dimension = {"column": "product_name", "label": "产品"}
        linking["dimension"] = dimension
        linking["implicit_dimension"] = True

    # ---- ⑤ 聚合（可选 GROUP BY）+ Top-N（前 N 名 → LIMIT N）----
    select_parts: List[str] = []
    group_by = ""
    if dimension:
        select_parts.append(f"{dimension['column']} AS {dimension['label']}")
        ordering = dimension['column'] if dimension['column'] == 'month' else '2 DESC'
        group_by = f"\nGROUP BY {dimension['column']}\nORDER BY {ordering}"
    select_parts.append(f"{expr} AS {label}")

    top_n = _parse_top_n(question) if dimension else None
    if top_n:
        group_by += f"\nLIMIT {top_n}"
        linking["top_n"] = top_n
        linking["kind"] = "top_n"
    else:
        linking.setdefault("kind", "agg")

    sql = f"SELECT {', '.join(select_parts)}\nFROM {table}"
    if where:
        sql += "\nWHERE " + "\n  AND ".join(where)
    return sql + group_by


async def _generate_sql_by_llm(
    question: str,
    linking: Dict[str, Any],
    schema_brief: str,
) -> Optional[str]:
    """LLM 版 SQL 生成。"""
    metric = linking.get("metric") or {}
    dimension = linking.get("dimension") or {}
    intent = {
        "table": metric.get("table"),
        "metric": metric.get("label"),
        "metric_expr": metric.get("expr"),
        "dimension": dimension.get("column"),
        "where": linking.get("where") or [],
    }
    messages = [
        {"role": "system", "content": _SQL_GENERATE_SYSTEM},
        {
            "role": "user",
            "content": (
                f"表结构：\n{schema_brief}\n\n"
                f"查询意图（JSON）：{json.dumps(intent, ensure_ascii=False)}\n\n"
                f"用户问题：{question}"
            ),
        },
    ]
    return _extract_sql(await _llm_text(messages)) or None


def _needs_implicit_dimension(sql: str, linking: Dict[str, Any], question: str = "") -> bool:
    """LLM 生成的 SQL 是否缺少隐式维度拆分。

    规则路径对"有时间过滤但无分组维度"的问句约定按产品拆分
    （见 _generate_sql_by_template 第 ④ 分支），LLM 路径需保持一致，
    否则同一问题两条路径返回的行数不同。

    [修复] 判据不再看"SQL 里有没有出现 month 字样"，改为：
        SQL 里没有 GROUP BY  **且**  问句确实给了时间范围（月 / 季 / 年）。
    原判据 `if "month" not in low: return False` 的漏洞是：
    "查询1999年的销售额" 这类被模型漏掉时间条件的 SQL 里**根本没有 month**，
    于是直接返回 False，继续采用这条错误 SQL —— 修复 #13 / #16 时发现的第二个缺口。
    问句有没有时间范围，以规则路径解析出的 where 为准（见 _match_filters）。
    """
    if not sql or _wants_total(question):
        return False
    if "group by" in sql.lower():
        return False
    if linking.get("dimension"):
        return False
    return any(_is_time_clause(w) for w in (linking.get("where") or []))


def _llm_sql_dropped_time_range(sql: str, linking: Dict[str, Any]) -> bool:
    """LLM 生成的 SQL 是否把问句里的时间范围**整个丢掉**了。

    与 `_needs_implicit_dimension` 是同一根因的两种表现：
    问句里明确有时间范围（规则路径已解析出 month 条件），
    但 LLM 生成的 SQL 里一处 month 都没有 —— 说明模型漏了过滤条件。
    此时即便该 SQL 带了 GROUP BY 也不能用：它会按**全量数据**分组，
    结果是"看起来正常的错数"，比空结果更危险。
    """
    if not sql:
        return False
    if not any(_is_time_clause(w) for w in (linking.get("where") or [])):
        return False          # 问句本身就没有时间范围，不存在"丢掉"
    return not _is_time_clause(sql)


async def _repair_sql(sql: str, error: str, schema_brief: str) -> Optional[str]:
    """把执行报错喂回模型，让它改一版。"""
    messages = [
        {"role": "system", "content": _SQL_REPAIR_SYSTEM},
        {
            "role": "user",
            "content": (
                f"表结构：\n{schema_brief}\n\n"
                f"出错的 SQL：\n{sql}\n\n报错信息：{error}"
            ),
        },
    ]
    return _extract_sql(await _llm_text(messages)) or None


def _validate_sql(sql: str) -> Tuple[bool, Optional[str]]:
    """本地校验：先走 sql_engine.guard_sql 的写操作白名单，再检查表名是否存在。

    意义是"在连数据库之前把明显错的挡掉"，同时把校验结论写进 trace 作为可解释性证据。
    """
    if not sql or not sql.strip():
        return False, "SQL 为空"
    try:
        sql_engine.guard_sql(sql)
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"

    known_tables = set(sql_engine.list_tables())
    if known_tables:
        referenced = set(
            re.findall(r"\b(?:from|join)\s+([A-Za-z_][A-Za-z0-9_]*)", sql, re.IGNORECASE)
        )
        unknown = referenced - known_tables
        if unknown:
            return False, f"引用了不存在的表：{', '.join(sorted(unknown))}"
    return True, None


# =====================================================================
# LLM 调用小工具（统一兜底：任何失败都返回空，由调用方回退，绝不外抛）
# =====================================================================

async def _llm_text(messages: List[Dict[str, str]]) -> str:
    if settings.is_mock_llm:
        return ""
    try:
        return await llm.chat(messages, temperature=0) or ""
    except Exception as exc:
        logger.warning("LLM 调用失败：%s", exc)
        return ""


async def _llm_json(messages: List[Dict[str, str]]) -> Dict[str, Any]:
    if settings.is_mock_llm:
        return {}
    try:
        return _parse_json(await llm.chat(messages, temperature=0, json_mode=True))
    except Exception as exc:
        logger.warning("LLM JSON 调用失败：%s", exc)
        return {}


def _parse_json(text: str) -> Dict[str, Any]:
    if not text:
        return {}
    raw = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", raw, re.S | re.IGNORECASE)
    if fence:
        raw = fence.group(1).strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start >= 0 and end > start:
        raw = raw[start:end + 1]
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        logger.warning("JSON 解析失败：%s", exc)
        return {}


def _extract_sql(text: str) -> str:
    """从模型回复里抠出 SQL：剥代码块、剥引导语，只留第一条语句。"""
    if not text:
        return ""
    s = text.strip()
    fence = re.search(r"```(?:sql)?\s*(.*?)```", s, re.S | re.IGNORECASE)
    if fence:
        s = fence.group(1).strip()
    m = re.search(r"\b(select|with)\b", s, re.IGNORECASE)
    if m:
        s = s[m.start():]
    if ";" in s:
        s = s.split(";")[0]
    return " ".join(s.split())


# =====================================================================
# 答案生成
# =====================================================================

def _fmt_num(value: Any) -> str:
    """数字展示美化：整数不显示 .0，金额千分位。"""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        return f"{int(value):,}" if value.is_integer() else f"{value:,.2f}"
    return str(value)


def _answer_by_template(
    sql_result: Dict[str, Any],
    metric_label: str,
    dimension_label: Optional[str] = None,
    linking: Optional[Dict[str, Any]] = None,
) -> str:
    """规则版答案（兜底）：按 linking.kind 分支组织，保证数字口径与 SQL 一致。"""
    if sql_result.get("error"):
        return f"查询未成功：{sql_result['error']}"
    rows = sql_result.get("rows") or []
    if not rows or all(all(v is None for v in row) for row in rows):
        return "查询执行成功，但在该条件下没有找到数据（可能该时间范围或筛选条件暂无记录）。"

    kind = (linking or {}).get("kind") or "agg"

    # 销售冠军：结果 = [销售员, 销售额]
    if kind == "champion":
        return f"销售冠军是 {rows[0][0]}，其已完成订单销售额为 {_fmt_num(rows[0][-1])}。"

    # 环比：结果 = [月份, 本期, 上期, 环比增长率]
    if kind == "mom":
        month, current, previous, rate = rows[0][0], rows[0][1], rows[0][2], rows[0][3]
        if rate is None:
            return f"{month} 的{metric_label}为 {_fmt_num(current)}，但没有上一期数据，无法计算环比。"
        direction = "增长" if float(rate) >= 0 else "下降"
        return (f"{month} 的{metric_label}为 {_fmt_num(current)}（上期为 {_fmt_num(previous)}），"
                f"环比{direction} {abs(float(rate)):.2f}%。")

    # 多表关联：结果 = [维度值, 关联表字段, 指标值]
    if kind == "join":
        join_label = ((linking or {}).get("join") or {}).get("label") or ""
        items = "、".join(f"{r[0]}（{r[1]}）{_fmt_num(r[-1])}" for r in rows[:6])
        scope = f"{metric_label}（按{dimension_label}，含{join_label}）" if dimension_label else metric_label
        return f"{scope}：{items}。"

    if len(rows) == 1 and len(rows[0]) == 1:
        return f"根据数据库查询，{metric_label}为 {_fmt_num(rows[0][0])}。"

    scope = f"{metric_label}（按{dimension_label}）" if dimension_label else metric_label
    if kind == "top_n":
        scope = f"{metric_label}（按{dimension_label}排名前 {(linking or {}).get('top_n')}）"
    items = "、".join(f"{r[0]} {_fmt_num(r[-1])}" for r in rows[:5])
    more = f"，共 {len(rows)} 组" if len(rows) > 5 else ""
    total = ""
    # 时间过滤下默认按产品拆分时补一个合计（与"既给明细又给合计"的口径约定一致）
    if (linking or {}).get("implicit_dimension"):
        try:
            total = f"（合计 {_fmt_num(sum(float(r[-1]) for r in rows if r[-1] is not None))}）"
        except (TypeError, ValueError):
            total = ""
    return f"{scope}：{items}{more}{total}。"


async def _answer_by_llm(question: str, sql_result: Dict[str, Any]) -> str:
    payload = {
        "columns": sql_result.get("columns"),
        "rows": (sql_result.get("rows") or [])[:20],
        "row_count": sql_result.get("row_count"),
    }
    messages = [
        {"role": "system", "content": _ANSWER_SYSTEM},
        {
            "role": "user",
            "content": f"用户问题：{question}\n\n查询结果（JSON）："
                       f"{json.dumps(payload, ensure_ascii=False)}",
        },
    ]
    return (await _llm_text(messages)).strip()


# =====================================================================
# 辅助
# =====================================================================

def _clamp01(value: Any, default: float) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(1.0, round(num, 2)))


def _history_context(history: Optional[List[dict]], turns: int = 3) -> str:
    """把多轮历史压成几行文本，让模型能理解"那客单价呢"这类追问。"""
    if not history:
        return ""
    lines: List[str] = []
    for item in history[-turns:]:
        if not isinstance(item, dict):
            continue
        q = item.get("question") or item.get("user") or ""
        a = item.get("answer") or item.get("assistant") or ""
        if q:
            lines.append(f"用户：{str(q)[:120]}")
        if a:
            lines.append(f"助手：{str(a)[:160]}")
    return "\n".join(lines)


def _default_where_for(table: str, metric_label: Optional[str]) -> List[str]:
    """取指标自带的默认过滤条件（口径一致性必须带上）。"""
    if not metric_label:
        return []
    for t in _schema_desc().get("tables", []):
        if t.get("name") != table:
            continue
        for m in t.get("metrics", []):
            names = [m.get("name")] + list(m.get("synonyms") or [])
            if metric_label in names:
                return list(m.get("default_where") or [])
    return []


def _known_columns(table: Optional[str]) -> set:
    if not table:
        return set()
    for t in _schema_desc().get("tables", []):
        if t.get("name") == table:
            return {c["name"] for c in t.get("columns", [])}
    return set()


def _used_columns(
    metric: Optional[Dict[str, Any]],
    dimension: Optional[Dict[str, Any]],
    where: List[str],
) -> List[str]:
    """推断本次查询用到哪些字段，作为 schema_used 的证据。"""
    table = (metric or {}).get("table")
    known = _known_columns(table)
    cond_text = " AND ".join(where)
    candidates: set = set()

    expr = (metric or {}).get("expr") or ""
    candidates.update(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", expr))
    if dimension:
        candidates.add(dimension["column"])
    candidates.update(re.findall(r"([A-Za-z_][A-Za-z0-9_]*)\s*=", cond_text))
    candidates.update(re.findall(r"substr\s*\(\s*([A-Za-z_][A-Za-z0-9_]*)", cond_text))
    for cond in (metric or {}).get("default_where") or []:
        candidates.update(re.findall(r"([A-Za-z_][A-Za-z0-9_]*)\s*=", cond))

    noise = {"SUM", "COUNT", "AVG", "ROUND", "MIN", "MAX", "SUBSTR", "DISTINCT"}
    return sorted(c for c in candidates if c and c.upper() not in noise and c in known)


def _schema_brief() -> str:
    """把 data/schema_description.json 压成一段紧凑文本给模型看。"""
    lines: List[str] = []
    for t in _schema_desc().get("tables", []):
        lines.append(f"表 {t.get('name')}（{t.get('alias', '')}）：{t.get('description', '')}")
        if t.get("grain"):
            lines.append(f"  粒度：{t['grain']}")
        for c in t.get("columns", []):
            parts = []
            if c.get("alias"):
                parts.append(f"中文名={c['alias']}")
            if c.get("enum"):
                parts.append("取值=" + "/".join(c["enum"]))
            if c.get("note"):
                parts.append(c["note"])
            lines.append(f"  - {c['name']} {c.get('type', '')} " + "；".join(parts))
        for m in t.get("metrics", []):
            lines.append(
                f"  指标「{m['name']}」= {m['expr']}；"
                f"同义词={m.get('synonyms', [])}；默认条件={m.get('default_where', [])}"
            )
        for caveat in t.get("caveats", []):
            lines.append(f"  注意：{caveat}")
    return "\n".join(lines)


def _rewrite(question: str, linking: Dict[str, Any]) -> str:
    """改写后的规范问句：优先用模型给的，没有就用结构化拼接。"""
    if linking.get("rewritten_question"):
        return str(linking["rewritten_question"])
    parts: List[str] = []
    if linking.get("metric"):
        parts.append(f"指标={linking['metric']['label']}")
    if linking.get("dimension"):
        parts.append(f"维度={linking['dimension']['label']}")
    if linking.get("where"):
        parts.append("筛选=" + " AND ".join(linking["where"]))
    if linking.get("metric"):
        parts.append(f"表={linking['metric']['table']}")
    return "；".join(p for p in parts if p) or question


def _schema_used(linking: Dict[str, Any]) -> List[Dict[str, Any]]:
    metric = linking.get("metric")
    if not metric:
        return []
    reason = linking.get("reason") or (
        f"问句命中指标「{metric['label']}」"
        + (f"与维度「{linking['dimension']['label']}」" if linking.get("dimension") else "")
    )
    return [{
        "table": metric["table"],
        "columns": linking.get("columns", []),
        "reason": reason,
    }]


def _available_metrics() -> List[str]:
    """语义层里登记的指标名（用于动态生成澄清话术，避免写死业务词）。"""
    names: List[str] = []
    for metric in _all_metrics():
        name = metric.get("name")
        if name and name not in names:
            names.append(name)
    return names


def _available_dimensions() -> List[str]:
    """语义层里的可拆分维度（文本列 + 月份），同样动态取。"""
    labels: List[str] = []
    for table in _schema_desc().get("tables", []):
        for col in table.get("columns", []):
            if (col.get("type") or "").upper() not in ("TEXT", ""):
                continue
            if col["name"] in ("id", "hire_date"):
                continue
            label = col.get("alias") or col["name"]
            if label and label not in labels:
                labels.append(label)
    return labels


def _clarify_payload(question: str, linking: Dict[str, Any]) -> Dict[str, Any]:
    """指标无法确定时的澄清反问。

    可选指标 / 维度全部从语义层动态生成 —— 语义层换了数据域，话术跟着变，
    不会留下写死的旧业务词（这对"换数据集不改代码"很关键）。
    """
    metrics = _available_metrics()
    dimensions = _available_dimensions()
    text = "为了给你准确的数字，需要先明确查询口径 —— 请补充：① 时间范围（例如 2024年1月，或某个月份/季度）；"
    text += f"② 指标（{' / '.join(metrics[:5])}）；" if metrics else "② 指标；"
    text += f"③ 拆分维度（{' / '.join(dimensions[:5])}）。" if dimensions else "③ 拆分维度。"
    return {
        "answer": "我需要更多信息才能查询数据库。",
        "sql": None,
        "sql_result": None,
        "schema_used": [],
        "rewritten_question": linking.get("rewritten_question") or question,
        "confidence": 0.2,
        "need_clarification": True,
        "clarification_question": linking.get("clarification_question") or text,
        "error": None,
    }


def _error_payload(question: str, error: str) -> Dict[str, Any]:
    return {
        "answer": "NL2SQL 处理失败，请稍后重试或换一种问法。",
        "sql": None,
        "sql_result": None,
        "schema_used": [],
        "rewritten_question": question,
        "confidence": 0.0,
        "need_clarification": False,
        "clarification_question": None,
        "error": error,
    }


# =====================================================================
# 对外契约入口
# =====================================================================

async def query(
    question: str,
    trace,
    *,
    session_id: str = "default",
    history: Optional[List[dict]] = None,
    top_k: int = 5,
) -> Dict[str, Any]:
    """契约见 docs/contract.md —— 字段名/类型固定，不得抛异常给上层。

    question  : 用户原始问句
    trace     : app.core.trace.Trace 实例，用于记录可解释性链路
    session_id: 会话 ID（多轮上下文）
    history   : 历史对话，形如 [{"question": ..., "answer": ...}]
    top_k     : B 不消费，仅为保持签名兼容
    """
    del top_k, session_id  # 契约占位参数，B 当前不使用
    use_llm = not settings.is_mock_llm
    schema_brief = _schema_brief()

    try:
        # ---- 1. Schema Linking：LLM 优先，失败/未命中退回规则 ----
        linking: Dict[str, Any] = {}
        if use_llm and schema_brief:
            linking = await _linking_by_llm(question, history, schema_brief, trace)
        if not linking.get("metric"):
            rule_linking = _linking_by_rules(question, trace)
            if rule_linking.get("metric") or not linking:
                # 规则版命中就用它；两边都没命中时也保留规则版的 where 供澄清话术参考
                merge = dict(rule_linking)
                merge.update({k: v for k, v in linking.items() if v})
                linking = merge
            else:
                linking.setdefault("where", rule_linking.get("where") or [])

        # ---- 2. 指标无法确定 → 澄清反问（赛题要求的澄清闭环）----
        if not linking.get("metric"):
            return _clarify_payload(question, linking)

        # ---- 3. SQL 生成：LLM 优先，失败退回模板 ----
        sql: Optional[str] = None
        rule_override: Optional[str] = None
        with trace.step(
            "nl2sql_generate",
            {"question": question, "mode": "llm" if use_llm else "rules",
             "linking": linking.get("metric")},
        ) as s:
            if use_llm and schema_brief:
                sql = await _generate_sql_by_llm(question, linking, schema_brief)
                # 两种"必须改由规则模板重写"的情况（同一根因的不同表现）
                if _needs_implicit_dimension(sql, linking, question):
                    rule_override = "LLM SQL 缺隐式维度拆分（问句有时间范围但无 GROUP BY）"
                elif _llm_sql_dropped_time_range(sql, linking):
                    rule_override = "LLM SQL 丢失了问句中的时间范围"
                if rule_override:
                    sql = None   # 交给规则模板生成，保证与规则路径口径一致
            if not sql:
                sql = _generate_sql_by_template(question, linking)
            s["output"] = {
                "sql": sql,
                "model": settings.llm_model if use_llm else "rules",
                # 可解释性：LLM 生成的 SQL 被规则路径取代时，必须写明原因
                "rule_override": rule_override,
            }

        if not sql:
            return _clarify_payload(question, linking)

        # ---- 4. SQL 校验 ----
        with trace.step("sql_validate", {"sql": sql}) as s:
            valid, reason = _validate_sql(sql)
            s["output"] = {"valid": valid, "reason": reason}

        # ---- 5. 执行；失败且还有额度时自修复一次 ----
        attempts = 0
        sql_result: Dict[str, Any] = {}
        while True:
            with trace.step("sql_execute", {"sql": sql, "attempt": attempts + 1}) as s:
                sql_result = sql_engine.execute(sql, max_rows=settings.sql_max_rows)
                s["output"] = {
                    "row_count": sql_result["row_count"],
                    "truncated": sql_result["truncated"],
                    "execution_ms": sql_result["execution_ms"],
                    "error": sql_result["error"],
                }

            if not sql_result.get("error") or not use_llm or attempts >= MAX_REPAIR_ATTEMPTS:
                break

            attempts += 1
            with trace.step(
                "sql_repair",
                {"sql": sql, "error": sql_result["error"], "attempt": attempts},
            ) as s:
                fixed = await _repair_sql(sql, sql_result["error"], schema_brief)
                s["output"] = {"sql": fixed}
            if not fixed:
                break
            sql = fixed

        # ---- 6. 自然语言答案：LLM 优先，失败退回模板 ----
        metric_label = (linking.get("metric") or {}).get("label") or "查询结果"
        dimension_label = (linking.get("dimension") or {}).get("label")
        answer = ""
        if use_llm and not sql_result.get("error"):
            answer = await _answer_by_llm(question, sql_result)
        if not answer:
            answer = _answer_by_template(sql_result, metric_label, dimension_label, linking)

        # ---- 7. 置信度 ----
        if sql_result.get("error"):
            confidence = 0.2
        elif use_llm and linking.get("confidence") is not None:
            confidence = _clamp01(linking.get("confidence"), 0.8)
        else:
            confidence = 0.85

        return {
            "answer": answer,
            "sql": sql,
            "sql_result": sql_result,
            "schema_used": _schema_used(linking),
            "rewritten_question": _rewrite(question, linking),
            "confidence": confidence,
            "need_clarification": False,
            "clarification_question": None,
            "error": sql_result.get("error"),
        }

    except Exception as exc:  # 契约要求：绝不把异常抛给 Agent
        logger.exception("nl2sql 执行异常")
        return _error_payload(question, f"{type(exc).__name__}: {exc}")


__all__ = ["query"]
