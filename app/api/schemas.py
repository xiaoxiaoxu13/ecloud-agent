"""接口契约（A 维护，B/C 不得直接修改，需要新字段先找 A）。

设计原则（P0-5 / P0-6）：
1. **不做 List[Any]**：所有对外结构都是显式模型，`/docs` 页面才能展示出可解释性结构。
2. **容错优于报错**：B/C 的返回值只要"主干字段对"，形态略有差异（如 sql_result 传 list[dict]）
   也能被 normalize 掉；单条脏片段只丢弃它自己，不让整个回答降级成 error。
3. `route` 用 Literal，前端可穷举分支，/docs 自解释。
"""

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

RouteType = Literal["sql", "rag", "hybrid", "clarify", "error", "unknown"]


# --------------------------------------------------------------------------- 结构化子模型
class SqlResult(BaseModel):
    """SQL 执行结果。B 若返回 list[dict]，用 from_any() 自动转成 columns/rows。"""

    columns: List[str] = Field(default_factory=list)
    rows: List[List[Any]] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    execution_ms: int = 0
    error: Optional[str] = None

    @classmethod
    def from_any(cls, data: Any) -> Optional["SqlResult"]:
        if not data:
            return None
        try:
            if isinstance(data, SqlResult):
                return data
            # 形态1：B 直接返回 list[dict]（NL2SQL 同学最自然的写法）
            if isinstance(data, list):
                cols: List[str] = []
                for item in data:
                    if isinstance(item, dict):
                        for k in item.keys():
                            if k not in cols:
                                cols.append(k)
                rows = [
                    [item.get(c) if isinstance(item, dict) else None for c in cols]
                    for item in data
                ]
                return cls(columns=cols, rows=rows, row_count=len(rows))
            # 形态2：dict（推荐形态）
            if isinstance(data, dict):
                payload = dict(data)
                rows = payload.get("rows") or []
                payload.setdefault("columns", [])
                payload.setdefault("row_count", len(rows))
                return cls.model_validate(payload)
            # 形态3：其它可迭代
            rows = [list(r) for r in data]
            return cls(columns=[], rows=rows, row_count=len(rows))
        except Exception as e:  # 转换失败不抛，降级为带 error 的空结果
            return cls(error=f"sql_result 形态无法识别: {type(e).__name__}: {e}")


class RetrievedDoc(BaseModel):
    """单条检索片段。字段名固定，前端按这些 key 渲染。"""

    doc_id: str = "unknown"
    chunk_id: Optional[str] = None
    title: Optional[str] = None
    source: Optional[str] = None
    page: Optional[int] = None
    score: Optional[float] = None
    rerank_score: Optional[float] = None
    content: str = ""
    highlight: Optional[List[str]] = None

    @field_validator("page", mode="before")
    @classmethod
    def _coerce_page(cls, v: Any) -> Any:
        if v is None or isinstance(v, int):
            return v
        try:
            return int(str(v).strip())
        except Exception:
            return None


class RetrievalMeta(BaseModel):
    query_rewritten: Optional[str] = None
    mode: Optional[str] = None            # vector / keyword / hybrid ...
    top_k: Optional[int] = None
    rerank_model: Optional[str] = None
    took_ms: Optional[int] = None


class TableRef(BaseModel):
    """Schema Linking 的证据：用了哪张表、哪些列、为什么。"""

    table: str
    columns: List[str] = Field(default_factory=list)
    reason: Optional[str] = None


class Citation(BaseModel):
    id: int
    doc_id: Optional[str] = None
    title: Optional[str] = None
    source: Optional[str] = None
    page: Optional[int] = None
    quote: Optional[str] = None


class TraceStep(BaseModel):
    step: int
    tool: str
    input: Any = None
    output: Any = None
    start: Optional[float] = None
    start_iso: Optional[str] = None
    end: Optional[float] = None
    end_iso: Optional[str] = None
    elapsed_ms: int = 0
    status: str = "ok"
    error: Optional[str] = None


# --------------------------------------------------------------------------- 请求 / 响应
class AskRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=500, description="用户提问")
    session_id: Optional[str] = Field(
        default=None, max_length=64, description="会话 ID；留空则由后端生成并回传"
    )
    top_k: Optional[int] = Field(default=None, ge=1, le=20, description="覆盖默认检索条数")
    debug: bool = Field(default=False, description="True 时在 trace 中保留模型 prompt 等调试信息")
    image_base64: Optional[str] = Field(
    default=None,
    description="用户上传的图片或 PDF 的 base64 编码（多模态占位，后续接 OCR/视觉模型）"
)


class AskResponse(BaseModel):
    trace_id: str
    session_id: str = "default"
    answer: str = ""
    route: RouteType = "unknown"          # sql / rag / hybrid / clarify / error

    # --- NL2SQL 证据链 ---
    sql: Optional[str] = None
    sql_result: Optional[SqlResult] = None
    schema_used: Optional[List[TableRef]] = None
    rewritten_question: Optional[str] = None

    # --- RAG 证据链 ---
    retrieved_docs: Optional[List[RetrievedDoc]] = None
    citations: Optional[List[Citation]] = None
    retrieval: Optional[RetrievalMeta] = None

    # --- 可解释性 / 兜底 ---
    steps: List[TraceStep] = Field(default_factory=list)
    confidence: Optional[float] = None
    need_clarification: bool = False
    clarification_question: Optional[str] = None
    error: Optional[str] = None
    total_ms: Optional[int] = None
    trace_path: Optional[str] = None
    mock: bool = False
