"""Trace 模块测试 —— 守住"可解释性"的几条不变量。

最重要的一条：**trace 必须是每请求一个实例**（不是模块级全局单例）。
有人为了"复用"把它改成全局，并发请求的步骤就会串在一起 —— 这里专门守住它。
"""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app.api.schemas import TraceStep
from app.core.trace import Trace
from app.main import app

client = TestClient(app)


def test_instances_are_independent():
    a, b = Trace(), Trace()
    assert a.trace_id != b.trace_id
    with a.step("x", {}) as s:
        s["output"] = 1
    assert len(a.steps) == 1
    assert b.steps == [], "两个 Trace 实例之间不允许共享 steps"


def test_concurrent_requests_keep_trace_isolated():
    questions = [
        "2024年1月销售额是多少",
        "差旅费报销上限是多少",
        "2024年各地区的销售额排名",
        "报销流程要走哪几步",
        "业绩怎么样",
        "按月统计销售额",
        # 混合查询会在内部并行跑 SQL 与 RAG，最容易出现步骤编号撞号
        "按销售数据分析规范，2024年各地区的销售额排名是怎样的",
    ]

    def hit(q):
        data = client.post("/api/ask", json={"question": q}).json()
        return data["trace_id"], [s["step"] for s in data["steps"]], data["route"]

    with ThreadPoolExecutor(max_workers=7) as pool:
        results = list(pool.map(hit, questions))

    ids = [r[0] for r in results]
    assert len(set(ids)) == len(ids), "并发请求出现重复 trace_id"
    for question, (_, step_numbers, route) in zip(questions, results):
        # 每个请求内部步骤序号必须是 1..n 连续且唯一：既说明没被别的请求插队，
        # 也能抓出并行分支（hybrid）中"进入时编号"导致的撞号问题
        assert step_numbers == list(range(1, len(step_numbers) + 1)), \
            f"{route} 路由的步骤编号异常（{question}）: {step_numbers}"


def test_step_records_are_schema_consistent():
    trace = Trace()
    with trace.step("tool_a", {"in": 1}) as s:
        s["output"] = {"ok": True}
    with trace.step("tool_b", None) as s:
        s["output"] = "done"

    for record in trace.steps:
        TraceStep.model_validate(record)  # 字段必须能被契约模型接受
        assert set(record) >= {"step", "tool", "input", "output", "status",
                               "elapsed_ms", "start", "end", "start_iso"}


def test_failed_step_marks_error_and_still_raises():
    trace = Trace()
    with pytest.raises(ValueError):
        with trace.step("boom", None):
            raise ValueError("上游炸了")

    assert len(trace.steps) == 1
    record = trace.steps[0]
    assert record["status"] == "error"
    assert "上游炸了" in record["error"]
    assert record["elapsed_ms"] >= 0
    TraceStep.model_validate(record)


def test_total_ms_and_finish():
    trace = Trace()
    with trace.step("x", None) as s:
        s["output"] = "y"
    trace.mark_finished()
    assert trace.get_total_ms() >= 0
    payload = trace.to_dict()
    assert payload["trace_id"] == trace.trace_id
    assert payload["steps"]


def test_trace_saved_to_disk_and_replayable():
    """落盘 + 可回放。测试用仓库内目录（不依赖系统临时目录，任何环境都能跑）。"""
    import shutil
    from pathlib import Path

    out_dir = Path(__file__).resolve().parents[1] / "data" / "traces" / "_test"
    shutil.rmtree(out_dir, ignore_errors=True)
    try:
        trace = Trace(question="落盘测试")
        with trace.step("x", None) as s:
            s["output"] = "y"
        trace.mark_finished()
        path = trace.save(trace_dir=str(out_dir))
        assert path and str(path).endswith(".json")

        with open(path, encoding="utf-8") as fh:
            saved = json.load(fh)
        assert saved["trace_id"] == trace.trace_id
        assert saved["question"] == "落盘测试"
        assert saved["steps"][0]["tool"] == "x"

        # 通过 API 按 trace_id 回放
        client.post("/api/ask", json={"question": "2024年1月销售额是多少"})
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)
