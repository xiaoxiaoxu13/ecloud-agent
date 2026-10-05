"""NL2SQL 模块 —— 契约完整的基线实现，B 同学负责替换内部逻辑。

⚠️ B 的施工边界（见 docs/contract.md）
- 可随意重写本文件（或拆成 app/services/nl2sql/ 子包，只需保证
  `from app.services.nl2sql import query` 仍可用）。
- **返回值字段名/类型不得变**；工具名只能用 schema_linking / nl2sql_generate /
  sql_validate / sql_execute / sql_repair。
- 绝不抛异常给 Agent（失败写进 `error` 字段）。

本轮适配（数据层换成 sales + employees 之后）：
规则**不再硬编码列名**，而是读 data/schema_description.json 的语义层 ——
表名、列中文名与同义词、枚举取值、业务指标及其口径（default_where）全部来自语义层。
以后改数据库结构只需要改 scripts/init_data.py 里的语义层，这里的规则自动跟着变。
"""

import re
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

from app.core.config import settings
from app.core.logging_setup import get_logger
from app.services import sql_engine
from app.services.semantic import GROUP_MARKERS as _GROUP_MARKERS
from app.services.semantic import load as _semantic
from app.services.semantic import values as _value_index

logger = get_logger(__name__)

# 维度中文触发词与语义层读取统一放在 app/services/semantic.py（Agent 也用同一份）
from app.services.semantic import dimension_labels as _dimension_labels  # noqa: E402

# 需要两个期间才能算的指标：缺期间时走澄清，而不是瞎算
_TWO_PERIOD_WORDS = ("增长", "增速", "增幅", "同比", "环比", "变化")
_SPECIAL_CHAMPION = ("销售冠军", "销冠", "业绩冠军", "销售第一", "冠军")

_MONTH_PATTERN = re.compile(r"(20\d{2})\s*年\s*(\d{1,2})\s*月")
_YEAR_PATTERN = re.compile(r"(20\d{2})\s*年")
# 季度：2024年第一季度 / 2024Q1 / 2024 年 1 季度
_QUARTER_PATTERN = re.compile(r"(20\d{2})\s*年?\s*(?:第\s*)?([一二三四1234])\s*季度|(20\d{2})\s*[Qq]([1-4])")
_QUARTER_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "1": 1, "2": 2, "3": 3, "4": 4}
# Top-N：前 3 名 / 排名前 2 / top 3
_TOP_N_PATTERN = re.compile(r"(?:前|top)\s*([0-9一二三四五]+)\s*(?:名|位|个)?", re.IGNORECASE)
_TOP_N_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5}
# 环比：与上一期比（同比需要去年数据，本数据集只有 2024 年，故不实现）
_MOM_WORDS = ("环比",)
_YOY_WORDS = ("同比",)
_AVG_WORDS = ("平均", "人均", "均值")
_AGG_PATTERN = re.compile(r"^(sum|count|avg|max|min)\s*\(", re.IGNORECASE)

# 跨表关联规则：(指标所在表, 需要带上的表) -> 关联条件
# 规则版基线只覆盖这一条；B 换成 LLM 后应改成由语义层/外键自动推导。
_JOIN_RULES: Dict[Tuple[str, str], str] = {
    ("sales", "employees"): "{sales}.salesperson = {employees}.name",
}


def _parse_quarter(question: str) -> Optional[Tuple[str, str]]:
    """把"2024年第一季度"解析成月份区间 ('2024-01', '2024-03')。"""
    match = _QUARTER_PATTERN.search(question)
    if not match:
        return None
    if match.group(1):
        year, quarter = match.group(1), _QUARTER_NUM.get(match.group(2), 0)
    else:
        year, quarter = match.group(3), int(match.group(4))
    if not quarter:
        return None
    start = (quarter - 1) * 3 + 1
    end = quarter * 3
    return f"{year}-{start:02d}", f"{year}-{end:02d}"


def _parse_top_n(question: str) -> Optional[int]:
    """解析"前 3 名 / 排名前 2 / top3"里的 N。"""
    match = _TOP_N_PATTERN.search(question)
    if not match:
        return None
    raw = match.group(1)
    value = _TOP_N_NUM.get(raw) if raw in _TOP_N_NUM else int(raw) if raw.isdigit() else None
    return value if value and value > 0 else None


def _month_minus_one(month: str) -> str:
    """'2024-02' → '2024-01'（跨年也能算）。"""
    year, mon = (int(part) for part in month.split("-"))
    mon -= 1
    if mon == 0:
        year, mon = year - 1, 12
    return f"{year}-{mon:02d}"


def _metric_agg(formula: str) -> Optional[str]:
    match = _AGG_PATTERN.match(formula.strip())
    return match.group(1).upper() if match else None


# --------------------------------------------------------------------- 语义层
# 表名/列中文名/同义词/枚举/指标口径 全部由 app/services/semantic.py 统一读取
# （数据源是 scripts/init_data.py 生成的 data/schema_description.json）


# --------------------------------------------------------------------- Schema Linking
def _match_metric(question: str) -> Optional[Dict[str, Any]]:
    """最长匹配优先，避免"销售额"被短词抢先。"""
    semantic = _semantic()
    best: Optional[Dict[str, Any]] = None
    best_len = 0
    for metric in semantic["metrics"]:
        for word in [metric["label"], *metric["aliases"]]:
            if word and word in question and len(word) > best_len:
                best, best_len = dict(metric), len(word)
    if best:
        best["kind"] = "metric"
        best["agg"] = _metric_agg(best.get("formula") or "")
        return best

    # 语义层没登记的指标 → 退回"数值列的中文名/同义词"
    for label, (table, column) in semantic["column_alias"].items():
        col = semantic["tables"][table]["columns"][column]
        if (col.get("type") or "").upper() not in ("REAL", "INTEGER"):
            continue
        if label in question and len(label) > best_len:
            best, best_len = {
                "kind": "column", "label": label, "table": table, "column": column,
                "agg": "SUM", "aliases": [], "default_where": [],
                "description": col.get("chinese_name") or label,
            }, len(label)
    return best


def _match_filters(question: str, table: Optional[str]) -> List[str]:
    """只使用**目标表自身**的取值做过滤，避免把 employees.name 拼到 sales 查询上。"""
    where: List[str] = []
    quarter = _parse_quarter(question)
    month_match = _MONTH_PATTERN.search(question)
    if quarter:
        # 季度优先于"年"（"2024年第一季度"不能被当成年粒度）
        where.append(f"month BETWEEN '{quarter[0]}' AND '{quarter[1]}'")
    elif month_match:
        where.append(f"month = '{month_match.group(1)}-{int(month_match.group(2)):02d}'")
    else:
        year_match = _YEAR_PATTERN.search(question)
        if year_match:
            where.append(f"substr(month, 1, 4) = '{year_match.group(1)}'")

    if not table:
        return where

    prefix = f"{table}."
    for key, values in _value_index().items():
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


def _match_dimension(question: str) -> Optional[Tuple[str, str]]:
    """返回 (列名, 中文标签)；没有明确分组意图时返回 None。"""
    if not any(marker in question for marker in _GROUP_MARKERS):
        return None
    for table in _semantic()["tables"].values():
        for column, col in table["columns"].items():
            for label in _dimension_labels(column):
                if label and len(str(label)) >= 2 and str(label) in question:
                    return column, (col.get("chinese_name") or column)
    return None


def _match_join(question: str, base_table: Optional[str]) -> Optional[Dict[str, Any]]:
    """问句里点名了**另一张表**的列 → 需要跨表关联。

    例："销售部各销售员的职位与销售额"：指标在 sales，而"职位/销售部"在 employees，
    不 JOIN 就答不出来（只能返回销售员+金额，缺职位）。关联规则见 `_JOIN_RULES`。
    """
    if not base_table:
        return None
    semantic = _semantic()
    for (base, other), condition in _JOIN_RULES.items():
        if base != base_table or other not in semantic["tables"]:
            continue
        other_columns = semantic["tables"][other]["columns"]

        # ① 另一张表的取值过滤（如 部门='销售部'）
        extra_where: List[str] = []
        for column, _col in other_columns.items():
            if column == "id":
                continue
            for value in _value_index().get(f"{other}.{column}", []):
                if value and value in question:
                    extra_where.append(f"e.{column} = '{value}'")
                    break

        # ② 另一张表被点名的列（如 职位 / 入职日期）
        for column, col in other_columns.items():
            if column == "id":
                continue
            for label in [col.get("chinese_name") or "", *(col.get("aliases") or [])]:
                if label and len(str(label)) >= 2 and str(label) in question:
                    return {
                        "table": other,
                        "column": column,
                        "label": col.get("chinese_name") or column,
                        "on": condition,
                        "extra_where": extra_where,
                    }
    return None


def _schema_linking(question: str, trace) -> Dict[str, Any]:
    with trace.step("schema_linking", {"question": question}) as s:
        metric = _match_metric(question)
        where = _match_filters(question, (metric or {}).get("table"))
        dimension = _match_dimension(question)
        time_filtered = any(w.startswith(("month", "substr(month")) for w in where)

        # 具体过滤值优先于分组："华东地区的销售额"是过滤，不是按地区拆开
        if dimension and not any(m in question for m in ("按", "各", "分", "每")):
            column = dimension[0]
            if any(w.startswith(f"{column} ") for w in where):
                dimension = None

        used = {"status"} if metric and metric.get("default_where") else set()
        if metric and metric.get("column"):
            used.add(metric["column"])
        if dimension:
            used.add(dimension[0])
        used.update(re.findall(r"(\w+)\s*=", " AND ".join(where)))

        linking = {
            "metric": metric,
            "dimension": dimension,
            "where": where,
            "time_filtered": time_filtered,
            "table": (metric or {}).get("table"),
            "columns": sorted(c for c in used if c and c != "id"),
        }
        s["output"] = {
            "metric": (metric or {}).get("label"),
            "dimension": dimension[1] if dimension else None,
            "filters": where,
            "table": linking["table"],
        }
        return linking


# --------------------------------------------------------------------- SQL 生成
def _generate_sql(question: str, linking: Dict[str, Any], trace) -> Tuple[Optional[str], str]:
    """返回 (sql, kind)；sql 为 None 表示需要澄清。"""
    metric = linking.get("metric")
    with trace.step("nl2sql_generate", {"metric": (metric or {}).get("label")}) as s:
        if not metric:
            s["output"] = "无法映射到语义层指标 → 需澄清"
            return None, "no_metric"

        label = metric["label"]
        if any(w in question for w in _TWO_PERIOD_WORDS) and metric.get("agg") is None:
            s["output"] = "周期对比类指标缺少对比期间 → 需澄清"
            return None, "need_periods"

        table = metric["table"]
        column = metric.get("column") or "id"
        agg = metric.get("agg") or "SUM"
        if any(w in question for w in _AVG_WORDS):
            agg = "AVG"
        where = list(metric.get("default_where") or []) + list(linking.get("where") or [])
        dimension = linking.get("dimension")

        # 同比：需要去年同期数据（本数据集只有 2024 年）→ 诚实澄清而不是硬算
        if any(w in question for w in _YOY_WORDS):
            s["output"] = "同比需要去年同期数据，当前数据集不覆盖 → 需澄清"
            return None, "need_yoy_data"

        # 环比：与上一期比（用窗口函数 LAG；必须先在 CTE 里物化再过滤，
        # 否则同层 WHERE 会把上一行裁掉、LAG 返回 NULL）
        if any(w in question for w in _MOM_WORDS):
            target_match = _MONTH_PATTERN.search(question)
            if not target_match:
                s["output"] = "环比需要指明目标月份（如 2024年2月）→ 需澄清"
                return None, "need_periods"
            target = f"{target_match.group(1)}-{int(target_match.group(2)):02d}"
            base_filters = [
                w for w in where
                if not w.startswith(("month", "substr(month"))
            ]
            sql = (
                "WITH monthly AS (\n"
                f"  SELECT month, {agg}({column}) AS 月{label}\n"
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
            s["output"] = sql
            return sql, "mom"

        # 销售冠军：专门的 SQL 形态（口径由语义层的 default_where 提供）
        if label in _SPECIAL_CHAMPION or any(w in question for w in _SPECIAL_CHAMPION):
            where = [w for w in where if not w.startswith("salesperson")]
            sql = (
                f"SELECT salesperson AS 销售员, SUM(amount) AS 销售额\n"
                f"FROM {table}"
                + (f"\nWHERE {' AND '.join(where)}" if where else "")
                + "\nGROUP BY salesperson\nORDER BY 销售额 DESC\nLIMIT 1"
            )
            s["output"] = sql
            return sql, "champion"

        # 跨表关联：问句点名了另一张表的列（如 employees.职位 / 部门）
        join = _match_join(question, table)
        if join:
            dim = dimension or ("salesperson", "销售员")
            where_parts = list(metric.get("default_where") or []) + list(linking.get("where") or [])
            where_parts += join["extra_where"]
            # 只给"没有表别名"的条件补 s. 前缀（关联表自带的条件已经是 e.xxx，别再叠加）
            aliased = [w if w.startswith(("s.", "e.")) else f"s.{w}" for w in where_parts]
            on_clause = join["on"].format(sales="s", employees="e")
            sql = (
                f"SELECT s.{dim[0]} AS {dim[1]}, e.{join['column']} AS {join['label']}, "
                f"{agg}(s.{column}) AS {label}\n"
                f"FROM {table} s\n"
                f"JOIN {join['table']} e ON {on_clause}"
                + (f"\nWHERE {' AND '.join(aliased)}" if aliased else "")
                + f"\nGROUP BY s.{dim[0]}, e.{join['column']}\nORDER BY 3 DESC"
            )
            linking["dimension"] = dim
            linking["join"] = join
            linking["columns"] = sorted(set(linking.get("columns") or []) | {dim[0], column})
            s["output"] = sql
            return sql, "join"

        # 有周期过滤但没说拆分维度 → 默认按产品拆开（既给明细又给合计）
        if dimension is None and linking.get("time_filtered") and metric.get("table") == "sales":
            dimension = ("product_name", "产品")
            linking["dimension"] = dimension   # 回写：让答案/问句改写/Schema证据都体现"按产品"

        select_parts: List[str] = []
        group_by = ""
        if dimension:
            select_parts.append(f"{dimension[0]} AS {dimension[1]}")
            group_by = f"\nGROUP BY {dimension[0]}\nORDER BY 2 DESC"
        select_parts.append(f"{agg}({column}) AS {label}")

        # Top-N："前 3 名 / 排名前 2" → LIMIT N
        top_n = _parse_top_n(question) if dimension else None
        if top_n:
            group_by += f"\nLIMIT {top_n}"
            linking["top_n"] = top_n

        sql = f"SELECT {', '.join(select_parts)}\nFROM {table}"
        if where:
            sql += "\nWHERE " + "\n  AND ".join(where)
        sql += group_by
        s["output"] = sql
        return sql, ("top_n" if top_n else "aggregate")


# --------------------------------------------------------------------- 答案组织
def _fmt_num(value: Any) -> str:
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        return f"{int(value):,}" if value.is_integer() else f"{value:,.2f}"
    return str(value)


def _answer_from_rows(linking: Dict[str, Any], sql_result: Dict[str, Any], kind: str) -> str:
    if sql_result.get("error"):
        return f"查询未成功：{sql_result['error']}"
    rows = sql_result.get("rows") or []
    label = (linking.get("metric") or {}).get("label") or "结果"

    if not rows or all(all(v is None for v in row) for row in rows):
        return "查询执行成功，但在该条件下没有找到数据（可能该时间范围或筛选条件暂无记录）。"

    if kind == "champion":
        return f"销售冠军是 {rows[0][0]}，其已完成订单销售额为 {_fmt_num(rows[0][-1])}。"

    # 环比：行 = [月份, 本期, 上期, 环比增长率]
    if kind == "mom":
        month, current, previous, rate = rows[0][0], rows[0][1], rows[0][2], rows[0][3]
        if rate is None:
            return (f"{month} 的{label}为 {_fmt_num(current)}，但没有上一期数据，无法计算环比。")
        direction = "增长" if float(rate) >= 0 else "下降"
        return (f"{month} 的{label}为 {_fmt_num(current)}（上期为 {_fmt_num(previous)}），"
                f"环比{direction} {abs(float(rate)):.2f}%。")

    # 跨表关联：行 = [维度值, 关联表字段, 指标值]
    if kind == "join":
        dimension_label = linking["dimension"][1] if linking.get("dimension") else "明细"
        extra = (linking.get("join") or {}).get("label") or ""
        items = "、".join(f"{r[0]}（{r[1]}）{_fmt_num(r[-1])}" for r in rows[:6])
        return f"{label}（按{dimension_label}，含{extra}）：{items}。"

    if len(rows[0]) == 1:
        return f"{label}为 {_fmt_num(rows[0][0])}。"

    dimension_label = linking["dimension"][1] if linking.get("dimension") else "明细"
    prefix = f"排名前 {linking['top_n']} 的" if linking.get("top_n") else ""
    items = "、".join(f"{r[0]} {_fmt_num(r[-1])}" for r in rows[:6])
    suffix = "" if len(rows) <= 6 else f"，共 {len(rows)} 组"
    total = ""
    if (linking.get("metric") or {}).get("agg", "SUM") == "SUM" and not linking.get("top_n"):
        try:
            total = f"（合计 {_fmt_num(sum(float(r[-1]) for r in rows if r[-1] is not None))}）"
        except (TypeError, ValueError):
            total = ""
    return f"{label}（按{dimension_label}{prefix}）：{items}{suffix}{total}。"


def _rewrite(linking: Dict[str, Any], question: str) -> str:
    parts: List[str] = []
    if linking.get("metric"):
        parts.append(f"指标={linking['metric']['label']}")
    if linking.get("dimension"):
        parts.append(f"维度={linking['dimension'][1]}")
    if linking.get("where"):
        parts.append("筛选=" + " AND ".join(linking["where"]))
    if linking.get("table"):
        parts.append(f"表={linking['table']}")
    return "；".join(parts) or question


def _clarify_payload(question: str, reason: str) -> Dict[str, Any]:
    if reason == "need_periods":
        msg = "计算增长/对比类指标需要两个期间，请补充时间范围（例如：2024年2月 与 2024年1月 的销售额环比）。"
    elif reason == "need_yoy_data":
        msg = ("同比需要去年同期的数据，当前数据集只覆盖 2024 年，无法计算同比；"
               "可以先看环比，或补充 2023 年数据后再问。")
    else:
        msg = (
            "请补充查询口径：① 指标（销售额 / 销售数量 / 销售冠军）；"
            "② 时间范围或拆分维度（例如 2024年1月、按地区、按销售员）。"
        )
    return {
        "answer": "我需要更明确的口径才能查询数据库。",
        "sql": None,
        "sql_result": None,
        "schema_used": [],
        "rewritten_question": question,
        "confidence": 0.2,
        "need_clarification": True,
        "clarification_question": msg,
        "error": None,
    }


# --------------------------------------------------------------------- 对外契约入口
async def query(question: str, trace, **kwargs) -> Dict[str, Any]:
    """契约见 docs/contract.md —— 字段名/类型固定，不得抛异常给上层。"""
    try:
        linking = _schema_linking(question, trace)
        sql, kind = _generate_sql(question, linking, trace)

        if sql is None:
            return _clarify_payload(question, kind)

        with trace.step("sql_execute", {"sql": sql}) as s:
            sql_result = sql_engine.execute(sql, max_rows=settings.sql_max_rows)
            s["output"] = {
                "row_count": sql_result["row_count"],
                "truncated": sql_result["truncated"],
                "error": sql_result["error"],
            }

        answer = _answer_from_rows(linking, sql_result, kind)
        metric = linking.get("metric") or {}
        table = linking.get("table") or "sales"
        return {
            "answer": answer,
            "sql": sql,
            "sql_result": sql_result,
            "schema_used": [{
                "table": table,
                "columns": linking.get("columns") or [],
                "reason": f"问句命中指标「{metric.get('label')}」"
                          + (f"，按「{linking['dimension'][1]}」拆分" if linking.get("dimension") else "")
                          + (f"，过滤条件 {' AND '.join(linking['where'])}" if linking.get("where") else ""),
            }],
            "rewritten_question": _rewrite(linking, question),
            "confidence": 0.85 if not sql_result.get("error") else 0.3,
            "need_clarification": False,
            "clarification_question": None,
            "error": sql_result.get("error"),
        }
    except Exception as e:  # 契约要求：绝不把异常抛给 Agent
        logger.exception("nl2sql 执行异常")
        return {
            "answer": f"NL2SQL 处理失败：{e}",
            "sql": None,
            "sql_result": None,
            "schema_used": [],
            "rewritten_question": question,
            "confidence": 0.0,
            "need_clarification": False,
            "clarification_question": None,
            "error": f"{type(e).__name__}: {e}",
        }
