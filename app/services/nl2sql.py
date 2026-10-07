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
from typing import Any, Dict, List, Optional, Tuple

from app.core.config import settings
from app.core.logging_setup import get_logger
from app.services import llm, sql_engine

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
# 规则版兜底（A 的基线逻辑，离线/模型失败时使用）
# =====================================================================

_METRIC_RULES: List[Dict[str, Any]] = [
    {
        "keywords": ["销售额", "营收", "收入", "gmv", "营业额"],
        "table": "sales_orders",
        "expr": "SUM(amount)",
        "label": "销售额",
        "default_where": ["status = '已完成'"],
    },
    {
        "keywords": ["订单数", "订单量", "多少单", "单量", "笔数"],
        "table": "sales_orders",
        "expr": "COUNT(*)",
        "label": "订单数",
        "default_where": ["status = '已完成'"],
    },
    {
        "keywords": ["客单价", "平均订单"],
        "table": "sales_orders",
        "expr": "ROUND(AVG(amount), 2)",
        "label": "客单价",
        "default_where": ["status = '已完成'"],
    },
    {
        "keywords": ["销量", "件数"],
        "table": "sales_orders",
        "expr": "SUM(quantity)",
        "label": "销量",
        "default_where": ["status = '已完成'"],
    },
]

_DIMENSION_RULES: List[Dict[str, Any]] = [
    {"keywords": ["按地区", "各地区", "分地区", "大区", "区域", "地区"],
     "column": "region", "label": "地区"},
    {"keywords": ["按渠道", "各渠道", "分渠道", "渠道"],
     "column": "channel", "label": "渠道"},
    {"keywords": ["按品类", "各品类", "分品类", "产品线", "品类"],
     "column": "category", "label": "品类"},
    {"keywords": ["按月", "每月", "月度", "各月", "月份"],
     "column": "month", "label": "月份"},
    {"keywords": ["按客户", "各客户", "客户排名", "最高的客户", "客户"],
     "column": "customer_name", "label": "客户"},
]

_FILTER_ALIASES: Dict[str, str] = {
    "华东": "region = '华东'",
    "华南": "region = '华南'",
    "华北": "region = '华北'",
    "西南": "region = '西南'",
    "线上": "channel = '线上'",
    "线下": "channel = '线下'",
    "分销": "channel = '分销'",
    "智能硬件": "category = '智能硬件'",
    "软件服务": "category = '软件服务'",
    "耗材配件": "category = '耗材配件'",
    "解决方案": "category = '解决方案'",
}

_MONTH_PATTERN = re.compile(r"(20\d{2})\s*年\s*(\d{1,2})\s*月")
_YEAR_PATTERN = re.compile(r"(20\d{2})\s*年")


def _linking_by_rules(question: str, trace) -> Dict[str, Any]:
    """规则版 Schema Linking（兜底路径）。"""
    with trace.step("schema_linking", {"question": question, "mode": "rules"}) as s:
        metric = None
        for rule in _METRIC_RULES:
            if any(k in question for k in rule["keywords"]):
                metric = rule
                break

        dimension = None
        for rule in _DIMENSION_RULES:
            if any(k in question for k in rule["keywords"]):
                dimension = rule
                break

        # 过滤值优先于分组：说"线上渠道的订单数"是要过滤，不是要按渠道拆开；
        # 只有出现明确分组意图（按/各/分/每）时才保留分组。
        where: List[str] = []
        month_match = _MONTH_PATTERN.search(question)
        year_match = _YEAR_PATTERN.search(question)
        if month_match:
            where.append(f"month = '{month_match.group(1)}-{int(month_match.group(2)):02d}'")
        elif year_match:
            where.append(f"substr(month, 1, 4) = '{year_match.group(1)}'")
        for alias, cond in _FILTER_ALIASES.items():
            if alias in question:
                where.append(cond)

        explicit_group = any(marker in question for marker in ("按", "各", "分", "每"))
        if dimension and not explicit_group:
            col = dimension["column"]
            if any(cond.startswith(col + " ") or cond.startswith(col + "=") for cond in where):
                dimension = None

        s["output"] = {
            "mode": "rules",
            "metric": metric["label"] if metric else None,
            "dimension": dimension["label"] if dimension else None,
            "filters": where,
            "table": metric["table"] if metric else None,
        }
        return {
            "metric": metric,
            "dimension": dimension,
            "where": where,
            "columns": _used_columns(metric, dimension, where),
            "reason": (
                f"规则命中指标「{metric['label']}」" if metric else ""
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

        s["output"] = {
            "mode": "llm",
            "table": table,
            "metric": metric["label"] if metric else None,
            "dimension": dimension["label"] if dimension else None,
            "filters": where,
            "reason": parsed.get("reason"),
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
    """规则版模板 SQL（兜底）。"""
    metric = linking.get("metric")
    if not metric:
        return None
    dimension = linking.get("dimension")
    where = list(metric.get("default_where") or []) + list(linking.get("where") or [])

    select_parts: List[str] = []
    group_by = ""
    if dimension:
        select_parts.append(f"{dimension['column']} AS {dimension['label']}")
        group_by = f"\nGROUP BY {dimension['column']}\nORDER BY 2 DESC"
    select_parts.append(f"{metric['expr']} AS {metric['label']}")

    sql = f"SELECT {', '.join(select_parts)}\nFROM {metric['table']}"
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
) -> str:
    if sql_result.get("error"):
        return f"查询未成功：{sql_result['error']}"
    rows = sql_result.get("rows") or []
    if not rows or all(all(v is None for v in row) for row in rows):
        return "查询执行成功，但在该条件下没有找到数据（可能该时间范围或筛选条件暂无记录）。"
    if len(rows) == 1 and len(rows[0]) == 1:
        return f"根据数据库查询，{metric_label}为 {_fmt_num(rows[0][0])}。"
    scope = f"{metric_label}（按{dimension_label}）" if dimension_label else metric_label
    head = "、".join(f"{r[0]} {_fmt_num(r[-1])}" for r in rows[:5])
    more = f"，共 {len(rows)} 组" if len(rows) > 5 else ""
    return f"{scope}查询结果（前 5 组）：{head}{more}。"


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


def _schema_desc() -> Dict[str, Any]:
    try:
        return sql_engine.get_schema_description() or {}
    except Exception as exc:
        logger.warning("读取 schema 描述失败：%s", exc)
        return {}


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


def _clarify_payload(question: str, linking: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "answer": "我需要更多信息才能查询数据库。",
        "sql": None,
        "sql_result": None,
        "schema_used": [],
        "rewritten_question": linking.get("rewritten_question") or question,
        "confidence": 0.2,
        "need_clarification": True,
        "clarification_question": linking.get("clarification_question") or (
            "请问要查询哪个指标？（可选：销售额 / 订单数 / 客单价 / 销量），"
            "以及是否需要按地区、渠道、品类或月份拆分？"
        ),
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
        with trace.step(
            "nl2sql_generate",
            {"question": question, "mode": "llm" if use_llm else "rules",
             "linking": linking.get("metric")},
        ) as s:
            if use_llm and schema_brief:
                sql = await _generate_sql_by_llm(question, linking, schema_brief)
            if not sql:
                sql = _generate_sql_by_template(question, linking)
            s["output"] = {
                "sql": sql,
                "model": settings.llm_model if use_llm else "rules",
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
            answer = _answer_by_template(sql_result, metric_label, dimension_label)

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
