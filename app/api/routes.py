"""HTTP 路由层（A 维护）。

关键设计：
1. **容错转换**（P0-6）：B/C 返回的 sql_result / retrieved_docs 用 normalize 转换，
   单条脏数据只丢它自己，绝不把整个回答降级成错误页。
2. **永不 500**：任何异常都兜成结构化 AskResponse（HTTP 200 + error 字段），
   保证前端总能渲染出"答案 + 完整推理链路"。
3. trace 落盘 + GET /api/trace/{trace_id} 可回放（可解释性举证 / 评测用）。
"""

import json
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException

from app.api.schemas import (
    AskRequest,
    AskResponse,
    Citation,
    RetrievedDoc,
    RetrievalMeta,
    SqlResult,
    TableRef,
    TraceStep,
)
from app.core.config import settings
from app.core.logging_setup import get_logger
from app.core.trace import Trace
from app.services.agent import run_agent

logger = get_logger(__name__)
router = APIRouter()


# --------------------------------------------------------------------- 容错转换helper
def _to_docs(raw) -> list[RetrievedDoc] | None:
    """把 B/C 的检索片段转成契约模型。

    容错策略：单条不合规 → 只跳过它自己（留 warning），其它片段照常返回；
    内容是空的片段也丢弃（多半是字段名写错，留在 UI 里只会显示空白，不如不要）。
    """
    if not raw:
        return None
    if not isinstance(raw, list):
        raw = [raw]
    docs: list[RetrievedDoc] = []
    for i, item in enumerate(raw):
        try:
            if isinstance(item, RetrievedDoc):
                doc = item
            elif isinstance(item, dict):
                doc = RetrievedDoc.model_validate(item)
            else:
                doc = RetrievedDoc(doc_id=f"unknown-{i}", content=str(item))
            if not (doc.content or "").strip():
                logger.warning("跳过无正文的检索片段 #%d: %s", i, str(item)[:120])
                continue
            docs.append(doc)
        except Exception as e:
            logger.warning("跳过不合规的检索片段 #%d: %s | %s", i, e, str(item)[:120])
    return docs or None


def _to_citations(raw) -> list[Citation] | None:
    if not raw:
        return None
    out: list[Citation] = []
    for i, item in enumerate(raw if isinstance(raw, list) else [raw]):
        try:
            if isinstance(item, dict):
                item = {"id": item.get("id", i + 1), **item}
                out.append(Citation.model_validate(item))
        except Exception as e:
            logger.warning("跳过不合规引用 #%d: %s", i, e)
    return out or None


def _to_schema_used(raw) -> list[TableRef] | None:
    if not raw:
        return None
    out: list[TableRef] = []
    for item in raw if isinstance(raw, list) else [raw]:
        try:
            if isinstance(item, dict):
                out.append(TableRef.model_validate(item))
            elif isinstance(item, str):
                out.append(TableRef(table=item))
        except Exception as e:
            logger.warning("跳过不合规 schema_used: %s", e)
    return out or None


def _to_retrieval(raw) -> RetrievalMeta | None:
    if not isinstance(raw, dict):
        return None
    try:
        return RetrievalMeta.model_validate(raw)
    except Exception:
        return None


def _steps(trace) -> list[TraceStep]:
    """显式校验成 TraceStep，避免把裸 dict 塞进类型化字段导致序列化告警。"""
    steps: list[TraceStep] = []
    for raw in trace.steps:
        try:
            steps.append(TraceStep.model_validate(raw))
        except Exception as e:  # pragma: no cover
            logger.warning("trace step 校验失败: %s", e)
    return steps


# --------------------------------------------------------------------- 接口
@router.post("/ask", response_model=AskResponse)
async def ask(req: AskRequest) -> AskResponse:
    session_id = req.session_id or f"sess-{uuid.uuid4().hex[:8]}"
    trace = Trace(question=req.question)

    with trace.step("receive", {"question": req.question, "session_id": session_id}) as step:
        step["output"] = "received"

    try:
        result = await run_agent(
            req.question,
            session_id,
            trace,
            debug=req.debug,
            image_base64=req.image_base64,
            )
        response = AskResponse(
            trace_id=trace.trace_id,
            session_id=session_id,
            answer=result.get("answer") or "",
            route=result.get("route") or "unknown",
            sql=result.get("sql"),
            sql_result=SqlResult.from_any(result.get("sql_result")),
            schema_used=_to_schema_used(result.get("schema_used")),
            rewritten_question=result.get("rewritten_question"),
            retrieved_docs=_to_docs(result.get("retrieved_docs")),
            citations=_to_citations(result.get("citations")),
            retrieval=_to_retrieval(result.get("retrieval")),
            steps=_steps(trace),
            confidence=result.get("confidence"),
            need_clarification=bool(result.get("need_clarification")),
            clarification_question=result.get("clarification_question"),
            error=result.get("error"),
            mock=settings.is_mock_llm,
        )
    except Exception as e:  # 最后一道兜底
        logger.exception("run_agent 未捕获异常")
        response = AskResponse(
            trace_id=trace.trace_id,
            session_id=session_id,
            answer=f"系统在回答时发生异常，请稍后重试。错误详情：{type(e).__name__}: {e}",
            route="error",
            steps=_steps(trace),
            error=f"{type(e).__name__}: {e}",
            mock=settings.is_mock_llm,
        )

    trace.mark_finished()
    response.total_ms = trace.get_total_ms()
    response.trace_path = trace.save()
    return response


@router.get("/trace/{trace_id}")
async def get_trace(trace_id: str):
    """按 trace_id 回放整条推理链路（评测与答辩举证用）。"""
    if not trace_id.replace("-", "").isalnum():
        raise HTTPException(status_code=400, detail="trace_id 非法")
    path = Path(settings.trace_dir) / f"{trace_id}.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"未找到 trace: {trace_id}")
    return json.loads(path.read_text(encoding="utf-8"))


@router.get("/schema")
async def get_schema():
    """给前端/B 同学看的数据库结构（含中文别名）。"""
    from app.services.sql_engine import get_schema_description, list_tables

    return {"tables_in_db": list_tables(), "description": get_schema_description()}
