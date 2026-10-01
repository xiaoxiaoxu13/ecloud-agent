"""推理链路追踪（可解释性核心模块）。

设计不变量（重要，勿改）：
- **每个请求一个 Trace 实例**（在 routes.py 里 `Trace()`），不要改成模块级全局单例，
  否则并发请求的 trace_id 会串。tests/test_trace.py 守住这条。
- B/C 统一用 `with trace.step("tool_name", input_dict) as s: s["output"] = ...`，
  工具名表见 docs/contract.md。
- 失败也要留痕：step 内抛异常会记录 status="error" + error 消息后再向上抛，
  由 routes.py 兜底成结构化响应（而不是 500 黑屏）。
"""

import json
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.core.logging_setup import get_logger

logger = get_logger(__name__)


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="milliseconds")


class Trace:
    def __init__(self, trace_id: Optional[str] = None, question: str = ""):
        self.trace_id = trace_id or str(uuid.uuid4())
        self.question = question
        self.steps: List[Dict[str, Any]] = []
        self.start_time = time.time()
        self.start_iso = _iso(self.start_time)
        self.finished: Optional[float] = None

    # ------------------------------------------------------------------ 写入
    @contextmanager
    def step(self, tool: str, input_data: Any = None):
        start = time.time()
        record: Dict[str, Any] = {
            "step": -1,          # 真正序号在 append 时分配（见 finally）
            "tool": tool,
            "input": input_data,
            "start": start,
            "start_iso": _iso(start),
            "status": "ok",
            "error": None,
        }
        try:
            yield record
        except Exception as e:
            record["status"] = "error"
            record["error"] = f"{type(e).__name__}: {e}"
            raise  # 继续向上抛，让 agent/routes 兜底，但痕迹必须留下
        finally:
            end = time.time()
            record["elapsed_ms"] = int((end - start) * 1000)
            record["end"] = end
            record["end_iso"] = _iso(end)
            # 序号在追加时分配：并发分支（asyncio.gather）里若在进入时就编号，
            # 内层步骤会与外层撞号，导致链路出现两个 "step: 3"
            record["step"] = len(self.steps) + 1
            self.steps.append(record)

    def add(self, tool: str, input_data: Any, output_data: Any, elapsed_ms: int = 0) -> None:
        """非上下文场景（不推荐，优先用 step），字段与 step() 保持一致。"""
        now = time.time()
        self.steps.append({
            "step": len(self.steps) + 1,
            "tool": tool,
            "input": input_data,
            "output": output_data,
            "start": now,
            "start_iso": _iso(now),
            "end": now,
            "end_iso": _iso(now),
            "elapsed_ms": elapsed_ms,
            "status": "ok",
            "error": None,
        })

    # ------------------------------------------------------------------ 读取
    @property
    def elapsed_ms(self) -> int:
        end = self.finished or time.time()
        return int((end - self.start_time) * 1000)

    def get_total_ms(self) -> int:
        return self.elapsed_ms

    def mark_finished(self) -> None:
        self.finished = time.time()

    def tool_names(self) -> List[str]:
        return [s["tool"] for s in self.steps]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "question": self.question,
            "start_iso": self.start_iso,
            "total_ms": self.elapsed_ms,
            "steps": self.steps,
        }

    # ------------------------------------------------------------------ 落盘
    def save(self, trace_dir: Optional[str] = None) -> Optional[str]:
        """把整条链路落盘，便于复盘/评测举证。失败绝不影响主流程。"""
        try:
            from app.core.config import settings

            if not settings.save_traces:
                return None
            base = trace_dir or settings.trace_dir
            path = Path(base) / f"{self.trace_id}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(self.to_dict(), ensure_ascii=False, indent=2, default=str),
                encoding="utf-8",
            )
            return str(path)
        except Exception as e:  # pragma: no cover - 磁盘异常不应影响回答
            logger.warning("trace 落盘失败: %s", e)
            return None


__all__ = ["Trace"]
