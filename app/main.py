"""FastAPI 入口（A 维护）。

启动时做三件"演示日保命"的事：
1. 初始化日志（UTF-8 文件日志，避免 Windows gbk 控制台把 emoji 搞崩）
2. 检查数据/依赖就绪情况，并在**启动日志里明确写出是否处于 MOCK 模式**
3. 暴露 /health（进程）与 /ready（依赖：库/文档/索引/Key），避免"演了个假的"
"""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.routes import router
from app.core.config import settings
from app.core.logging_setup import get_logger, setup_logging

setup_logging(settings.log_level)
logger = get_logger(__name__)


def _check_ready() -> dict:
    db = Path(settings.db_path)
    docs_dir = Path(settings.docs_dir)
    doc_files = (
        [p for p in docs_dir.rglob("*") if p.suffix.lower() in {".md", ".txt", ".markdown"}]
        if docs_dir.exists() else []
    )
    vector_dir = Path(settings.vector_store_dir)
    vector_indexed = vector_dir.exists() and any(vector_dir.iterdir())
    return {
        "db_exists": db.exists(),
        "db_path": str(db),
        "docs": len(doc_files),
        "vector_store_indexed": vector_indexed,
        "llm_configured": not settings.is_mock_llm,
    }


@asynccontextmanager
async def lifespan(app: FastAPI):
    ready = _check_ready()
    for d in (settings.trace_dir, settings.vector_store_dir, str(Path(settings.db_path).parent)):
        Path(d).mkdir(parents=True, exist_ok=True)

    logger.info("=" * 68)
    logger.info("多模态可解释问数/问答智能体 启动中")
    logger.info("  LLM 模式   : %s (model=%s)", "MOCK ⚠️" if settings.is_mock_llm else "真实调用",
                settings.llm_model if not settings.is_mock_llm else "mock")
    logger.info("  数据库     : %s (%s)", ready["db_path"], "存在" if ready["db_exists"] else "缺失 ⚠️ 初始化入口 scripts/init_data.py（会重建样例数据，执行前请备份）")
    logger.info("  知识库文档 : %d 篇", ready["docs"])
    logger.info("  向量索引   : %s", "已建" if ready["vector_store_indexed"] else "未建（C 同学负责）")
    logger.info("  接口文档   : http://127.0.0.1:%s/docs", settings.api_port)
    logger.info("=" * 68)
    if settings.is_mock_llm:
        logger.warning("当前为 MOCK 模式：回答是占位文本。演示前请确认 .env 里的 LLM_API_KEY 已配置！")
    if not ready["db_exists"]:
        logger.warning("演示数据库不存在：%s（初始化入口为 python scripts/init_data.py；会重建样例库并写入配置、文档和评测集，执行前请备份，不用于单独更新索引）", ready["db_path"])
    yield
    logger.info("服务关闭")


app = FastAPI(
    title="多模态可解释问数/问答智能体",
    version="0.2.0",
    description=(
        "多模态数据驱动的可解释精准问数/问答智能体。\n\n"
        "- `POST /api/ask`：主入口，返回答案 + SQL + 检索片段 + 工具调用链 + 澄清反问\n"
        "- `GET /api/trace/{trace_id}`：回放整条推理链路\n"
        "- `GET /api/schema`：数据库结构与中文别名\n"
        "- `GET /health` / `GET /ready`：存活 / 依赖就绪（含是否处于 MOCK）\n"
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router, prefix="/api")


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """兜底：任何未捕获异常都返回 JSON（而不是 HTML 500），前端才解析得动。"""
    logger.exception("未处理异常: %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"detail": f"{type(exc).__name__}: {exc}", "path": request.url.path},
    )


@app.get("/health", tags=["ops"])
def health():
    return {
        "status": "ok",
        "version": app.version,
        "llm_configured": not settings.is_mock_llm,
        "mock": settings.is_mock_llm,
        "model": settings.llm_model if not settings.is_mock_llm else "mock",
        "env": settings.app_env,
    }


@app.get("/ready", tags=["ops"])
def ready():
    info = _check_ready()
    info["status"] = "ready" if (info["db_exists"] and info["llm_configured"]) else "degraded"
    return info
