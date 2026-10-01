"""NL2SQL 模块 —— 当前为**契约完整的基线实现**，B 同学负责替换内部逻辑。

⚠️ B 的施工边界：
- 你可以随意重写本文件（或拆成 app/services/nl2sql/ 子包，只需保证
  `from app.services.nl2sql import query` 依然可用）。
- **返回值字段名/类型不得变**（见 docs/contract.md），否则 Agent/前端要改代码。
- 工具名只能用契约表里的：schema_linking / nl2sql_generate / sql_validate /
  sql_execute / sql_repair。

当前基线做了什么（让 Day1 的全链路能真跑，而不是返回假数据）：
1. 读 data/schema_description.json 做**规则版 Schema Linking**（问句关键词 → 表/列）
2. 用少量模板生成 SQL（B 之后换成 LLM 生成）
3. 交给 app/services/sql_engine.execute() 真执行 → sql_result 是数据库里的真数据
4. 无法映射时返回 need_clarification，让前端演示"澄清反问"闭环
"""

import re
from typing import Any, Dict, List, Optional

from app.core.config import settings
from app.core.logging_setup import get_logger
from app.services import sql_engine

logger = get_logger(__name__)

# --------------------------------------------------------------------- 规则版 Schema Linking
# 结构：中文别名关键词 -> (表, 列, 聚合方式, 展示维度)
# B 同学：这里应替换为 LLM + schema 描述驱动的 Schema Linking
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
    {"keywords": ["按地区", "各地区", "分地区", "大区", "区域", "地区"], "column": "region", "label": "地区"},
    {"keywords": ["按渠道", "各渠道", "分渠道", "渠道"], "column": "channel", "label": "渠道"},
    {"keywords": ["按品类", "各品类", "分品类", "产品线"], "column": "category", "label": "品类"},
    {"keywords": ["按月", "每月", "月度", "各月"], "column": "month", "label": "月份"},
    {"keywords": ["按客户", "各客户", "客户排名", "最高的客户", "客户"], "column": "customer_name", "label": "客户"},
]

_FILTER_ALIASES = {
    # 大区
    "华东": "region = '华东'",
    "华南": "region = '华南'",
    "华北": "region = '华北'",
    "西南": "region = '西南'",
    # 渠道
    "线上": "channel = '线上'",
    "线下": "channel = '线下'",
    "分销": "channel = '分销'",
    # 品类（注意：具体取值应与「按/各品类」的分组意图区分开）
    "智能硬件": "category = '智能硬件'",
    "软件服务": "category = '软件服务'",
    "耗材配件": "category = '耗材配件'",
    "解决方案": "category = '解决方案'",
}

_MONTH_PATTERN = re.compile(r"(20\d{2})\s*年\s*(\d{1,2})\s*月")
_YEAR_PATTERN = re.compile(r"(20\d{2})\s*年")


def _schema_linking(question: str, trace) -> Dict[str, Any]:
    """规则版 Schema Linking：产出 sql 片段 + schema_used 证据。"""
    with trace.step("schema_linking", {"question": question}) as s:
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

        # 过滤值（如"线上渠道"/"华东地区"）优先于分组：说了"线上渠道的订单数"是要过滤，
        # 不是要按渠道拆开。只有出现明确的分组意图（按/各/分/每）时才保留分组。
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

        used_columns = set()
        if metric:
            used_columns.update(["amount", "month", "status"])
        if dimension:
            used_columns.add(dimension["column"])
        used_columns.update(re.findall(r"(\w+)\s*=", " AND ".join(where)))

        evidence = {
            "metric": metric,
            "dimension": dimension,
            "where": where,
            "matched": [k for r in _METRIC_RULES + _DIMENSION_RULES
                        for k in r["keywords"] if k in question],
        }
        s["output"] = {
            "metric": metric["label"] if metric else None,
            "dimension": dimension["label"] if dimension else None,
            "filters": where,
            "table": metric["table"] if metric else None,
        }
        evidence["columns"] = sorted(c for c in used_columns if c)
        return evidence


def _generate_sql(question: str, linking: Dict[str, Any], trace) -> Optional[str]:
    """模板版 SQL 生成（B 之后换成 LLM + 校验 + 自修复）。"""
    metric = linking.get("metric")
    if not metric:
        return None
    dimension = linking.get("dimension")
    # 指标自带的默认过滤条件必须带上（如 status='已完成'），否则数字与制度口径不一致
    where = list(metric.get("default_where") or []) + list(linking.get("where") or [])

    with trace.step("nl2sql_generate", {"question": question, "linking": linking}) as s:
        select_parts: List[str] = []
        group_by = ""
        if dimension:
            select_parts.append(f"{dimension['column']} AS {dimension['label']}")
            group_by = f"\nGROUP BY {dimension['column']}\nORDER BY 2 DESC"
        select_parts.append(f"{metric['expr']} AS {metric['label']}")

        sql = f"SELECT {', '.join(select_parts)}\nFROM {metric['table']}"
        if where:
            sql += "\nWHERE " + "\n  AND ".join(where)
        sql += group_by
        s["output"] = sql
        return sql


def _fmt_num(value: Any) -> str:
    """数字展示美化：整数不显示 .0，金额千分位。"""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        return f"{int(value):,}" if value.is_integer() else f"{value:,.2f}"
    return str(value)


def _answer_from_rows(question: str, sql_result: Dict[str, Any], metric_label: str,
                      dimension_label: Optional[str] = None) -> str:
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


# --------------------------------------------------------------------- 对外契约入口
async def query(question: str, trace, **kwargs) -> Dict[str, Any]:
    """契约见 docs/contract.md —— 字段名/类型固定，不得抛异常给上层。"""
    try:
        linking = _schema_linking(question, trace)

        if not linking.get("metric"):
            # 无法映射 → 走澄清反问（演示赛题要求的"澄清"闭环）
            return {
                "answer": "我需要更多信息才能查询数据库。",
                "sql": None,
                "sql_result": None,
                "schema_used": [],
                "rewritten_question": question,
                "confidence": 0.2,
                "need_clarification": True,
                "clarification_question": (
                    "请问要查询哪个指标？（可选：销售额 / 订单数 / 客单价），"
                    "以及是否需要按地区、渠道、品类或月份拆分？"
                ),
                "error": None,
            }

        sql = _generate_sql(question, linking, trace)
        metric_label = linking["metric"]["label"]

        with trace.step("sql_execute", {"sql": sql}) as s:
            sql_result = sql_engine.execute(sql, max_rows=settings.sql_max_rows)
            s["output"] = {
                "row_count": sql_result["row_count"],
                "truncated": sql_result["truncated"],
                "error": sql_result["error"],
            }

        answer = _answer_from_rows(
            question, sql_result, metric_label,
            linking["dimension"]["label"] if linking.get("dimension") else None,
        )
        confidence = 0.85 if not sql_result.get("error") else 0.3

        return {
            "answer": answer,
            "sql": sql,
            "sql_result": sql_result,
            "schema_used": [{
                "table": linking["metric"]["table"],
                "columns": linking.get("columns", []),
                "reason": f"问句命中指标「{metric_label}」"
                          + (f"与维度「{linking['dimension']['label']}」" if linking.get("dimension") else ""),
            }],
            "rewritten_question": _rewrite(question, linking),
            "confidence": confidence,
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


def _rewrite(question: str, linking: Dict[str, Any]) -> str:
    parts = []
    if linking.get("metric"):
        parts.append(f"指标={linking['metric']['label']}")
    if linking.get("dimension"):
        parts.append(f"维度={linking['dimension']['label']}")
    if linking.get("where"):
        parts.append("筛选=" + " AND ".join(linking["where"]))
    parts.append(f"表={linking['metric']['table']}" if linking.get("metric") else "")
    return "；".join(p for p in parts if p) or question
