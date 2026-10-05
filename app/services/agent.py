"""Agent 编排层（A 维护）。

本轮修复（对照 data/eval/questions.jsonl 的 15 题验收）：
1. `trace.step(...)` 必须用 `with`：原先 `if debug: trace.step("debug_mode", {...})`
   只是**创建了一个从未进入的上下文管理器**，这一步永远不落痕（静默失效）。
2. 路由关键词纠偏：原列表里 "多少 / 员工" 这类通用词会把制度类问题误判成问数
   （"差旅费报销上限是多少""员工迟到怎么处理"），已改为"政策/制度词优先"策略。
3. 指标缺口径 → 澄清：只说"销售额是多少"这种没有任何时间/维度的提问，先反问口径，
   而不是给一个口径不明的数字。
4. 混合分支：`asyncio.gather` 加 `return_exceptions=True`，一个分支炸掉不再拖垮另一个；
   MOCK 模式下不再把整段 prompt 当答案回吐，改为模板拼接（含真实数字）。
5. 子模块要求澄清时，路由同步切到 clarify，前端才会显示澄清提示。

B/C 不需要改这个文件。
"""

import asyncio
import json
import time
from typing import Any, Dict, List, Tuple

from app.core.config import settings
from app.core.logging_setup import get_logger
from app.services.llm import LLMError, chat_ex
from app.services.nl2sql import query as nl2sql_query
from app.services.rag import query as rag_query
from app.services.semantic import has_data_scope

logger = get_logger(__name__)

# ---- 关键词定义 ----
# 注意：不要放 "多少 / 几个 / 员工" 这类通用词，它们会把"制度里规定多少"误判成问数。
SQL_KEYWORDS = [
    "销售额", "销售数量", "销量", "销售员", "销售人", "业绩", "营收", "利润", "金额",
    "数量", "工资", "薪资", "冠军", "销冠", "统计", "排名", "排行", "最高", "最低",
    "平均", "合计", "总计", "占比", "同比", "环比", "各", "按",
]
RAG_KEYWORDS = [
    "文档", "知识", "制度", "规定", "规范", "手册", "流程", "标准", "政策", "要求",
    "报告", "方案", "内容", "说明", "解释", "总结", "介绍", "方法论", "经验",
    "怎么", "如何", "为什么", "pdf",
]
# 政策/制度类词：命中且没有具体数据范围时，优先走文档问答
POLICY_TERMS = [
    "制度", "规定", "规范", "手册", "流程", "标准", "政策", "要求", "报销", "差旅",
    "住宿", "年终奖", "奖金", "福利", "迟到", "考勤", "请假", "加班", "上限", "方法论", "经验",
]
CLARIFY_KEYWORDS = ["增长", "变化", "情况", "怎么样", "好不好", "表现", "趋势", "如何看"]
# 自带完整口径的指标（不需要额外的时间/维度就能算）
SELF_CONTAINED_METRICS = ["冠军", "销冠", "第一"]
# 指标词：用于判断"提了指标但没说范围"
METRIC_TERMS = ["销售额", "销售数量", "销量", "金额", "营收", "利润", "数量", "业绩", "工资", "薪资"]


def detect_route(question: str) -> Tuple[str, Dict[str, Any]]:
    """识别用户意图，返回 (路由, 识别依据)。纯规则，可单测。"""
    q = question.lower()
    matched_sql = [k for k in SQL_KEYWORDS if k in q]
    matched_rag = [k for k in RAG_KEYWORDS if k in q]
    matched_policy = [k for k in POLICY_TERMS if k in q]
    matched_clarify = [k for k in CLARIFY_KEYWORDS if k in q]
    matched_metric = [k for k in METRIC_TERMS if k in q]

    has_time = any(t in q for t in ["2024", "2025", "去年", "今年", "上月", "本月", "季度", "年", "月"])
    scope = has_data_scope(q)   # 有人名/地区/产品/枚举值/年份 → 说明给了具体数据范围

    # 1. 政策制度类问题优先：除非同时点名了具体数据范围（人名/地区/年份…）
    if matched_policy and not scope:
        return "rag", {"matched": matched_policy, "rule": "命中政策制度类词且无具体数据范围"}

    # 2. 模糊问题（业绩增长怎么样…）先澄清
    if matched_clarify and not (has_time and matched_metric):
        return "clarify", {"matched": matched_clarify, "rule": "缺少时间或指标维度"}

    # 3. 提了指标却没有范围 → 澄清（例如"销售额是多少"没有口径）
    if matched_metric and not scope and not any(k in q for k in SELF_CONTAINED_METRICS):
        return "clarify", {"matched": matched_metric, "rule": "有指标但缺时间/维度口径"}

    # 4. 混合问题
    if matched_sql and matched_rag:
        return "hybrid", {"matched_sql": matched_sql, "matched_rag": matched_rag, "rule": "同时命中 SQL 与 RAG 关键词"}

    # 5. 纯 SQL
    if matched_sql:
        return "sql", {"matched": matched_sql, "rule": "命中 SQL 关键词"}

    # 6. 兜底走 RAG（文档问答）
    return "rag", {"matched": matched_rag, "rule": "命中 RAG 关键词或兜底"}


def _clarify_message(route_evidence: Dict[str, Any]) -> str:
    return (
        "为了给你准确的数字，需要先明确查询口径 —— 请补充："
        "① 时间范围（例如 2024年1月，或某个月份/季度）；"
        "② 指标（销售额 / 销售数量 / 销售冠军）；"
        "③ 拆分维度（按地区 / 按产品 / 按销售员）。"
    )


def _failed_branch(name: str, exc: Exception) -> Dict[str, Any]:
    logger.warning("%s 分支失败: %s", name, exc)
    return {
        "answer": f"{name} 环节未成功（{type(exc).__name__}），其余环节结果仍可参考，详见推理链路。",
        "error": f"{name}: {type(exc).__name__}: {exc}",
        "confidence": 0.0,
    }


def _as_clarify_if_needed(route: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """子模块要求澄清时，路由同步切到 clarify（前端据此显示澄清提示）。"""
    if payload.get("need_clarification"):
        return {**payload, "route": "clarify"}
    return {**payload, "route": route}


async def run_agent(
    question: str,
    session_id: str,
    trace,
    top_k: int = 5,
    debug: bool = False,
    image_base64: str | None = None,
):
    """主控 Agent：理解问题 -> 规划任务 -> 调用工具 -> 输出结果"""
    kwargs: Dict[str, Any] = {}
    if top_k:
        kwargs["top_k"] = top_k

    if debug:
        # 注意：必须用 with，否则这一步永远不会被记录
        with trace.step("debug_mode", {"session_id": session_id}) as step:
            step["output"] = "debug 模式已开启（trace 中保留更详细的信息）"

        # 多模态占位：收到图片时插入 mm_parse 步骤（后续可替换为真实 OCR/视觉模型）
    if image_base64:
        with trace.step("mm_parse", {"has_image": True, "size_kb": len(image_base64) * 3 // 4 // 1024}) as step:
            # 这里只是占位，真实实现应调用 OCR 或视觉模型
            step["output"] = "已接收图片，当前为占位解析：未提取文字。后续可接入 PaddleOCR 或视觉大模型。"

    # 1. 意图路由
    with trace.step("intent", {"question": question}) as step:
        route, evidence = detect_route(question)
        step["output"] = {"route": route, "evidence": evidence}

    # 2. 澄清分支
    if route == "clarify":
        with trace.step("clarify", {"question": question}) as step:
            clarify_msg = _clarify_message(evidence)
            step["output"] = clarify_msg
        return {
            "answer": clarify_msg,
            "route": "clarify",
            "need_clarification": True,
            "clarification_question": clarify_msg,
            "confidence": 0.3,
        }

    # 3. 纯 SQL 分支（单分支兜底：B 的模块炸掉不影响链路与前端渲染）
    if route == "sql":
        try:
            result = await nl2sql_query(question, trace, **kwargs)
        except Exception as e:  # pragma: no cover - 契约要求子模块不抛，这里再兜一层
            result = _failed_branch("NL2SQL", e)
        return _as_clarify_if_needed("sql", result)

    # 4. 纯 RAG 分支
    if route == "rag":
        try:
            result = await rag_query(question, trace, **kwargs)
        except Exception as e:  # pragma: no cover
            result = _failed_branch("RAG", e)
        return _as_clarify_if_needed("rag", result)

    # 5. 混合分支（并行调用 SQL 与 RAG，降低耗时）
    started = time.time()
    sql_result, rag_result = await asyncio.gather(
        nl2sql_query(question, trace, **kwargs),
        rag_query(question, trace, **kwargs),
        return_exceptions=True,   # 关键：一个分支失败不影响另一个
    )
    parallel_wall_ms = int((time.time() - started) * 1000)

    sql_payload: Dict[str, Any] = {}
    rag_payload: Dict[str, Any] = {}
    errors: List[str] = []
    if isinstance(sql_result, Exception):
        errors.append(f"nl2sql: {type(sql_result).__name__}: {sql_result}")
    else:
        sql_payload = sql_result or {}
    if isinstance(rag_result, Exception):
        errors.append(f"rag: {type(rag_result).__name__}: {rag_result}")
    else:
        rag_payload = rag_result or {}

    # 任一方要求澄清 → 整体走澄清，避免拿半个口径硬答
    if sql_payload.get("need_clarification"):
        return await run_agent_clarify(sql_payload, trace)

    merged: Dict[str, Any] = {
        "sql": sql_payload.get("sql"),
        "sql_result": sql_payload.get("sql_result"),
        "schema_used": sql_payload.get("schema_used"),
        "rewritten_question": sql_payload.get("rewritten_question") or question,
        "retrieved_docs": rag_payload.get("retrieved_docs"),
        "citations": rag_payload.get("citations"),
        "retrieval": rag_payload.get("retrieval"),
        "need_clarification": False,
        "clarification_question": None,
    }

    # 融合（LLM 做最终总结）
    with trace.step("fusion", {
        "question": question,
        "parallel": ["nl2sql", "rag"],
        "parallel_wall_ms": parallel_wall_ms,
        "branch_errors": errors,
    }) as step:
        answer, confidence, fusion_error = await _fuse(question, sql_payload, rag_payload, debug)
        step["output"] = answer[:200]

    merged["answer"] = answer
    merged["confidence"] = confidence
    merged["error"] = "; ".join(errors) or fusion_error
    return {**merged, "route": "hybrid"}


async def run_agent_clarify(payload: Dict[str, Any], trace) -> Dict[str, Any]:
    msg = payload.get("clarification_question") or _clarify_message({})
    with trace.step("clarify", {"source": "nl2sql"}) as step:
        step["output"] = msg
    return {
        "answer": "需要先明确查询口径。",
        "route": "clarify",
        "sql": None,
        "sql_result": None,
        "need_clarification": True,
        "clarification_question": msg,
        "confidence": 0.3,
    }


def _compact_sql(sql_payload: Dict[str, Any], max_rows: int = 10) -> str:
    """只把结构化摘要给模型，不把整个 dict 塞进 prompt（省 token，也避免 mock 回吐整段）。"""
    result = sql_payload.get("sql_result") or {}
    return json.dumps({
        "sql": sql_payload.get("sql"),
        "columns": result.get("columns"),
        "row_count": result.get("row_count"),
        "rows": (result.get("rows") or [])[:max_rows],
        "error": result.get("error"),
    }, ensure_ascii=False)


def _compact_docs(rag_payload: Dict[str, Any], max_docs: int = 3) -> str:
    docs = (rag_payload.get("retrieved_docs") or [])[:max_docs]
    return json.dumps([
        {"id": i + 1, "title": d.get("title"), "page": d.get("page"),
         "score": d.get("score"), "content": (d.get("content") or "")[:200]}
        for i, d in enumerate(docs)
    ], ensure_ascii=False)


def _template_merge(sql_payload: Dict[str, Any], rag_payload: Dict[str, Any]) -> str:
    parts = []
    if sql_payload.get("answer"):
        parts.append(f"【数据查询结果】{sql_payload['answer']}")
    if rag_payload.get("answer"):
        parts.append(f"【知识库依据】{rag_payload['answer']}")
    return "\n\n".join(parts) or "没有获得可用于回答的结果。"


async def _fuse(question: str, sql_payload: Dict[str, Any], rag_payload: Dict[str, Any],
                debug: bool) -> Tuple[str, float, str | None]:
    """融合两个来源。LLM 不可用（含 MOCK）时降级为模板拼接，保证演示里仍有真实数字。"""
    if settings.is_mock_llm:
        return _template_merge(sql_payload, rag_payload), 0.5, None

    prompt = f"""请根据以下两份信息，回答用户问题。

用户问题：{question}

数据库查询结果（结构化）：
- 答案：{sql_payload.get('answer', '无')}
- SQL：{sql_payload.get('sql', '无')}
- 明细：{_compact_sql(sql_payload)}

文档检索结果（非结构化）：
- 答案：{rag_payload.get('answer', '无')}
- 引用文档：{_compact_docs(rag_payload)}

请融合以上信息，给出一个准确、完整、可解释的最终答案。要求：
1. 优先使用数据库的数字结果，不要改动数字
2. 涉及方法论、规定时引用文档内容并标注 [编号]
3. 两部分冲突时明确指出冲突
4. 答案简洁明了"""
    messages = [
        {"role": "system", "content": "你是一个严谨的数据智能体，负责融合结构化数据和非结构化知识回答用户问题。"},
        {"role": "user", "content": prompt},
    ]
    try:
        result = await chat_ex(messages, temperature=0.2)
        confidence = round(min(0.95, (sql_payload.get("confidence") or 0.6) + 0.05), 2)
        return result.text, confidence, None
    except LLMError as e:
        logger.warning("融合阶段 LLM 不可用，降级为模板拼接: %s", e)
        return _template_merge(sql_payload, rag_payload), 0.4, f"fusion: {e}"
