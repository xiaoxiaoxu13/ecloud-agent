"""路由回归测试：直接拿官方评测集 data/eval/questions.jsonl 逐题校验意图路由。

为什么单独一个文件：路由是"改 A 功能弄坏 B 功能"的高发区，而它又是评测的第一道关。
任何人改了 agent.py 的规则或语义层，这里会立刻红。

    python -m pytest tests/test_routing.py -v
"""

import json
from pathlib import Path

import pytest

from app.services.agent import detect_route

EVAL_FILE = Path(__file__).resolve().parents[1] / "data" / "eval" / "questions.jsonl"


def load_cases():
    if not EVAL_FILE.exists():
        return []
    cases = []
    for line in EVAL_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        raw = json.loads(line)
        if raw.get("expected_route"):
            cases.append((raw.get("id"), raw["question"], raw["expected_route"]))
    return cases


CASES = load_cases()


def test_eval_set_is_available():
    assert CASES, f"评测集为空或缺少 expected_route 字段: {EVAL_FILE}"


@pytest.mark.parametrize("case_id,question,expected", CASES or [(0, "查询2024年1月的销售额", "sql")])
def test_route_matches_eval_expectation(case_id, question, expected):
    got, evidence = detect_route(question)
    assert got == expected, f"#{case_id} 「{question}」路由={got}，期望={expected}，依据={evidence}"


def test_policy_questions_do_not_route_to_sql():
    """制度类问题不能被 '多少' 这类通用词带偏成问数（Day1 踩过）。"""
    for question in ["差旅费报销上限是多少？", "员工迟到超过30分钟怎么处理？", "年终奖一般是多少个月工资？"]:
        route, _ = detect_route(question)
        assert route == "rag", f"「{question}」应走文档问答，实际 {route}"


def test_metric_without_scope_asks_for_clarification():
    """只给指标不给口径 → 必须先反问，不能凭猜给数字。"""
    for question in ["销售额是多少", "销售数量是多少"]:
        route, _ = detect_route(question)
        assert route == "clarify", f"「{question}」应澄清，实际 {route}"


def test_metric_with_scope_routes_to_sql():
    for question in ["查询2024年1月的销售额", "查询张伟的总销售额", "统计各地区的销售额", "销售冠军是谁"]:
        route, _ = detect_route(question)
        assert route == "sql", f"「{question}」应走问数，实际 {route}"
