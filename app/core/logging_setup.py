"""统一日志（P0-9 修复）。

Windows 控制台默认是 gbk，LLM 回答里的 emoji 会让 print/日志直接 UnicodeEncodeError。
这里统一：stdout handler 用 errors="replace" 容错 + 文件 handler 强制 utf-8，
并在进程入口设置 PYTHONUTF8（由启动脚本负责，见 scripts/start_api.sh）。
"""

import logging
import sys
from pathlib import Path

from app.core.config import BASE_DIR

_configured = False


def setup_logging(level: str = "INFO") -> None:
    global _configured
    if _configured:
        return

    # 兜底：让 stdout 遇到不可编码字符时不崩
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # pragma: no cover - 某些终端不支持 reconfigure
        pass

    log_dir = BASE_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(fmt)

    file_handler = logging.FileHandler(log_dir / "app.log", encoding="utf-8")
    file_handler.setFormatter(fmt)

    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    root.handlers = [stream, file_handler]

    # 压掉 httpx 每个请求一条 INFO 的噪音
    logging.getLogger("httpx").setLevel(logging.WARNING)

    _configured = True


def get_logger(name: str) -> logging.Logger:
    setup_logging()
    return logging.getLogger(name)


__all__ = ["setup_logging", "get_logger"]
