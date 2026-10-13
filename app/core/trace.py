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


def _prune_traces(base: Path, keep: int) -> int:
    """保留最近 `keep` 条 trace 落盘文件，删除更旧的，返回删除条数。

    为什么需要：`data/traces/` 是**只增不减**的运行时目录 ——
    一次 30 题评测就写 30 个文件，长期跑下来会积累到数千个（实测曾达 2301 个 /
    10.85 MB），既拖慢目录遍历，也会让"最近一条链路"难以定位。

    为什么这样实现：
      - 按 **mtime 倒序**保留，语义就是"最近使用的"；
      - 只有在**数量超过 keep** 时才动手，目录正常时只做一次 listdir，开销可忽略；
      - 单文件删除失败（被占用/权限不足）只跳过不抛错 —— 清理是副作用，
        绝不能因为它影响回答落盘。
    """
    try:
        files = [p for p in base.glob("*.json") if p.is_file()]
    except OSError:
        return 0
    if len(files) <= keep:
        return 0
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    removed = 0
    for path in files[keep:]:
        try:
            path.unlink()
            removed += 1
        except OSError:
            continue
    if removed:
        logger.info("trace 保留策略：保留最近 %d 条，清理 %d 个历史文件", keep, removed)
    return removed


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
        """把整条链路落盘，便于复盘/评测举证。失败绝不影响主流程。

        落盘后按 `settings.trace_keep` 执行保留策略（默认保留最近 100 条）。
        **只对生产目录生效**：显式传入 `trace_dir` 的调用方（单元测试、离线工具、
        批量导出）不做清理，避免"生成一份就被删一份"的意外。
        """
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
            if trace_dir is None and settings.trace_keep > 0:
                _prune_traces(Path(base), settings.trace_keep)
            return str(path)
        except Exception as e:  # pragma: no cover - 磁盘异常不应影响回答
            logger.warning("trace 落盘失败: %s", e)
            return None


__all__ = ["Trace"]
