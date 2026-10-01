"""Agent 编排层（A 维护）。

职责边界：
- router：决定走 sql / rag / hybrid / clarify（纯规则，可单测，外加 schema 驱动的关键词）
- orchestrator：调用 B/C 的模块、并行融合、结果归一化
- **分支级兜底**：任一模块炸掉 → 保留已完成的部分 + error 说明，而不是整包变成错误页
  （这是 P0-6 要求的"错误也要可解释"）

B/C 不需要改这个文件。
"""

import asyncio
import json
import time
from functools import lru_cache
from typing import Any, Dict, List, Tuple

from app.core.config import settings
from app.core.logging_setup import get_logger
from app.services.llm import LLMError, chat_ex
from app.services.nl2sql import query as nl2sql_query
from app.services.rag import query as rag_query
from app.services.sql_engine import get_schema_description

logger = get_logger(__name__)

# --------------------------------------------------------------------- 意图路由
# 设计：**结构性关键词**写在代码里，**业务名词**一律从 data/schema_description.json 派生
# （表名/列别名/指标名+同义词/枚举值）。这样 B 改数据库结构时不用动路由代码。
_SQL_KEYWORDS = [
    "查询", "统计", "排名", "排行", "最高", "最低", "最大", "最小", "平均",
    "合计", "总计", "占比", "趋势", "同比", "环比", "top",
]
_RAG_KEYWORDS = [
    "文档", "知识", "制度", "规定", "规范", "流程", "政策", "报告", "方案",
    "方法论", "手册", "指南", "报销", "标准", "条例", "口径", "pdf", "怎么规定",
]
_VAGUE_KEYWORDS = ["业绩", "情况", "表现", "怎么样", "好不好", "如何", "怎样",
                   "查一下", "帮我查", "看一下", "分析一下"]
_AMBIGUOUS_TIME_HINT = ["年", "月", "季", "周", "日", "按", "各", "分"]


@lru_cache(maxsize=1)
def _schema_keywords() -> Tuple[str, ...]:
    """从 data/schema_description.json 抽业务名词：表/列别名 + 指标名与同义词 + 枚举取值。"""
    words: List[str] = []
    try:
        desc = get_schema_description()
        for table in desc.get("tables", []):
            words.append(table.get("name", ""))
            words.append(table.get("alias", ""))
            for col in table.get("columns", []):
                words.append(col.get("name", ""))
                words.append(col.get("alias", ""))
                for value in col.get("enum", []) or []:
                    words.append(str(value))
            for metric in table.get("metrics", []):
                words.append(metric.get("name", ""))
                for syn in metric.get("synonyms", []) or []:
                    words.append(str(syn))
    except Exception as e:  # pragma: no cover
        logger.warning("读取 schema 关键词失败: %s", e)
    return tuple(sorted({w for w in words if w and len(w) >= 2}))


def route_intent(question: str, trace) -> Tuple[str, Dict[str, Any]]:
    """纯函数式路由（可在 tests 里直接单测）。"""
    q = question.lower()
    matched_sql = [k for k in _SQL_KEYWORDS if k in q]
    matched_rag = [k for k in _RAG_KEYWORDS if k in q]
    matched_schema = [k for k in _schema_keywords() if k in q]

    has_sql = bool(matched_sql or matched_schema)
    has_rag = bool(matched_rag)
    vague = [k for k in _VAGUE_KEYWORDS if k in q]
    has_time_or_dim = any(h in q for h in _AMBIGUOUS_TIME_HINT)

    if has_sql and has_rag:
        route, confidence = "hybrid", 0.75
    elif has_sql and vague and not has_time_or_dim:
        # "业绩怎么样" 这类：指标与口径都不明确 → 先澄清（赛题要求的澄清反问）
        route, confidence = "clarify", 0.5
    elif has_sql:
        route, confidence = "sql", 0.85
    elif has_rag:
        route, confidence = "rag", 0.8
    elif vague or len(question.strip()) <= 4:
        route, confidence = "clarify", 0.4
    else:
        route, confidence = "rag", 0.5  # 默认兜底到知识库

    meta = {
        "matched_sql": matched_sql[:8],
        "matched_rag": matched_rag[:8],
        "matched_schema": matched_schema[:8],
        "vague": vague,
        "confidence": confidence,
    }
    with trace.step("intent", {"question": question}) as s:
        s["output"] = {"route": route, **meta}
    return route, meta


def _clarify_question(question: str, meta: Dict[str, Any]) -> str:
    if meta.get("matched_sql"):
        return (
            "为了给你准确的结果，请补充两点：① 要看的指标（如销售额/订单数/客单价）；"
            "② 时间范围或拆分维度（如 2024 年 1 月、按地区、按月）。"
        )
    return "我没太理解你的问题。可以换个说法吗？例如「2024 年 1 月各地区的销售额是多少？」"


# --------------------------------------------------------------------- 结果归一化
_EMPTY: Dict[str, Any] = {
    "answer": "",
    "sql": None,
    "sql_result": None,
    "schema_used": None,
    "rewritten_question": None,
    "retrieved_docs": None,
    "citations": None,
    "retrieval": None,
    "confidence": None,
    "need_clarification": False,
    "clarification_question": None,
    "error": None,
}


def _normalize(route: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """把 B/C 的返回合并进统一契约；缺字段不报错，多字段不丢弃。"""
    merged = dict(_EMPTY)
    for key, value in (payload or {}).items():
        if key == "route":
            continue
        merged[key] = value
    effective_route = route
    if merged.get("need_clarification"):
        effective_route = "clarify"
    merged["route"] = effective_route
    if merged.get("answer") is None:
        merged["answer"] = ""
    return merged


def _failed(route: str, tool: str, exc: Exception) -> Dict[str, Any]:
    logger.exception("%s 分支失败", route)
    payload = dict(_EMPTY)
    payload.update({
        "answer": f"{route} 环节未成功（{type(exc).__name__}）。已完成的其他环节结果仍然可用，详见推理链路。",
        "confidence": 0.0,
        "error": f"{tool}: {type(exc).__name__}: {exc}",
    })
    return payload


# --------------------------------------------------------------------- 主编排
async def run_agent(question: str, session_id: str, trace, top_k: int | None = None,
                    debug: bool = False) -> Dict[str, Any]:
    route, meta = route_intent(question, trace)
    kwargs: Dict[str, Any] = {"session_id": session_id}
    if top_k:
        kwargs["top_k"] = top_k

    if route == "clarify":
        with trace.step("clarify", {"question": question}) as s:
            payload = dict(_EMPTY)
            payload.update({
                "answer": "需要你先补充一下查询口径。",
                "need_clarification": True,
                "clarification_question": _clarify_question(question, meta),
                "confidence": meta.get("confidence", 0.4),
            })
            s["output"] = payload["clarification_question"]
            return _normalize("clarify", payload)

    if route == "sql":
        try:
            return _normalize("sql", await nl2sql_query(question, trace, **kwargs))
        except Exception as e:
            return _normalize("sql", _failed("sql", "nl2sql", e))

    if route == "rag":
        try:
            return _normalize("rag", await rag_query(question, trace, **kwargs))
        except Exception as e:
            return _normalize("rag", _failed("rag", "rag", e))

    # ---------------------------------------------------------- hybrid：并行执行 + 融合
    gather_started = time.time()
    gathered = await asyncio.gather(
        nl2sql_query(question, trace, **kwargs),
        rag_query(question, trace, **kwargs),
        return_exceptions=True,
    )
    parallel_wall_ms = int((time.time() - gather_started) * 1000)
    branch_status = [type(g).__name__ for g in gathered]

    sql_payload: Dict[str, Any] = {}
    rag_payload: Dict[str, Any] = {}
    errors: List[str] = []
    if isinstance(gathered[0], Exception):
        errors.append(f"nl2sql: {gathered[0]}")
    else:
        sql_payload = gathered[0] or {}
    if isinstance(gathered[1], Exception):
        errors.append(f"rag: {gathered[1]}")
    else:
        rag_payload = gathered[1] or {}

    merged = dict(_EMPTY)
    merged["sql"] = sql_payload.get("sql")
    merged["sql_result"] = sql_payload.get("sql_result")
    merged["schema_used"] = sql_payload.get("schema_used")
    merged["retrieved_docs"] = rag_payload.get("retrieved_docs")
    merged["citations"] = rag_payload.get("citations")
    merged["retrieval"] = rag_payload.get("retrieval")
    merged["rewritten_question"] = sql_payload.get("rewritten_question") or question

    with trace.step("fusion", {
        "question": question,
        "parallel": ["nl2sql", "rag"],
        "parallel_wall_ms": parallel_wall_ms,
        "branch_status": branch_status,
    }) as s:
        answer, conf, fusion_error = await _fuse(question, sql_payload, rag_payload, trace, debug)
        s["output"] = answer[:200]

    merged["answer"] = answer
    merged["confidence"] = conf
    merged["error"] = "; ".join(errors) or fusion_error
    return _normalize("hybrid", merged)


def _compact_sql(sql_payload: Dict[str, Any], max_rows: int = 10) -> str:
    """只给模型结构化摘要，不把整个 dict 塞进 prompt（省 token、mock 也不回吐整段）。"""
    result = sql_payload.get("sql_result") or {}
    rows = (result.get("rows") or [])[:max_rows]
    return json.dumps({
        "sql": sql_payload.get("sql"),
        "columns": result.get("columns"),
        "row_count": result.get("row_count"),
        "rows": rows,
        "error": result.get("error"),
    }, ensure_ascii=False)


def _compact_docs(rag_payload: Dict[str, Any], max_docs: int = 3) -> str:
    docs = (rag_payload.get("retrieved_docs") or [])[:max_docs]
    return json.dumps([
        {"id": i + 1, "title": d.get("title"), "page": d.get("page"),
         "score": d.get("score"), "content": (d.get("content") or "")[:200]}
        for i, d in enumerate(docs)
    ], ensure_ascii=False)


async def _fuse(question: str, sql_payload: Dict[str, Any], rag_payload: Dict[str, Any],
                trace, debug: bool) -> Tuple[str, float, str | None]:
    """把 SQL 数字与文档依据合成一段回答。LLM 不可用时降级为模板拼接。"""
    sql_text = _compact_sql(sql_payload)
    docs_text = _compact_docs(rag_payload)

    # MOCK 模式下直接走模板拼接：占位文本里没有数字，会让"混合查询"演示变成空话
    if settings.is_mock_llm:
        _annotate_last(trace, "fusion", {"mock": True, "reason": "未配置 LLM_API_KEY，使用模板拼接"})
        return _template_merge(sql_payload, rag_payload), 0.5, None

    messages = [
        {"role": "system", "content": (
            "你是企业数据智能体。请融合【数据查询结果】和【知识库片段】回答问题。"
            "要求：先给结论（含具体数字），再给依据；引用知识库时标注 [编号]；"
            "两部分有冲突时明确指出冲突，不要编造。"
        )},
        {"role": "user", "content": f"问题：{question}\n\n【数据查询结果】\n{sql_text}\n\n【知识库片段】\n{docs_text}"},
    ]
    record: Dict[str, Any] = {"prompt_version": "fusion-v1"}
    if debug:
        record["messages"] = messages
    try:
        result = await chat_ex(messages, temperature=0.2)
        record.update({"model": result.model, "usage": result.usage,
                       "latency_ms": result.latency_ms, "mock": result.mock})
        _annotate_last(trace, "fusion", record)
        base = sql_payload.get("confidence") or 0.6
        return result.text, round(min(0.95, base + 0.05), 2), None
    except LLMError as e:
        _annotate_last(trace, "fusion", {**record, "error": str(e)})
        logger.warning("融合阶段 LLM 不可用，降级为模板拼接: %s", e)
        return _template_merge(sql_payload, rag_payload), 0.4, f"fusion: {e}"


def _template_merge(sql_payload: Dict[str, Any], rag_payload: Dict[str, Any]) -> str:
    parts = []
    if sql_payload.get("answer"):
        parts.append(f"【数据查询结果】{sql_payload['answer']}")
    if rag_payload.get("answer"):
        parts.append(f"【知识库依据】{rag_payload['answer']}")
    return "\n\n".join(parts) or "没有获得可用于回答的结果。"


def _annotate_last(trace, tool: str, extra: Dict[str, Any]) -> None:
    for step in reversed(trace.steps):
        if step.get("tool") == tool:
            step["meta"] = {**(step.get("meta") or {}), **extra}
            return


__all__ = ["run_agent", "route_intent"]
