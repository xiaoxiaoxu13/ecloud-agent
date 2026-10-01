"""前端测试（Streamlit AppTest，无需浏览器）。

- 后端未启动时：页面仍必须能渲染并给出明确提示，不能崩。
- 后端已启动时：走一遍完整问答，断言表格/推理链路真的渲染出来了。
  后端没起时该用例自动跳过（不阻塞 B/C 跑测试）。

手动跑端到端：
    bash scripts/start_api.sh          # 另开一个终端
    python -m pytest tests/test_frontend.py -v
"""

import os
from pathlib import Path

import pytest
import requests
from streamlit.testing.v1 import AppTest

APP_FILE = str(Path(__file__).resolve().parents[1] / "app" / "frontend" / "streamlit_app.py")
API_BASE = os.getenv("API_BASE", "http://127.0.0.1:8000").rstrip("/")


def backend_up() -> bool:
    try:
        return requests.get(f"{API_BASE}/health", timeout=3).status_code == 200
    except Exception:
        return False


def test_app_renders_without_crashing():
    """后端即使挂了，页面也必须能开（侧边栏给出连接失败提示）。"""
    at = AppTest.from_file(APP_FILE, default_timeout=30).run()
    assert not at.exception, f"前端渲染报错: {[e.value for e in at.exception]}"
    assert at.title[0].value.startswith("多模态可解释问数")
    assert at.chat_input, "缺少问答输入框"


@pytest.mark.skipif(not backend_up(), reason=f"后端未启动（{API_BASE}），跳过端到端用例")
def test_full_qa_flow_renders_evidence():
    at = AppTest.from_file(APP_FILE, default_timeout=60).run()
    at.chat_input[0].set_value("2024年各地区的销售额排名").run()

    assert not at.exception, f"问答流程报错: {[e.value for e in at.exception]}"
    messages = at.session_state["messages"]
    assert len(messages) == 2, "应记录一轮 user + assistant"
    data = messages[1]["data"]
    assert data["route"] == "sql"
    assert data["sql_result"]["row_count"] >= 1
    # "问数"的核心证据必须在页面上真的渲染成表格
    assert at.dataframe, "SQL 结果没有渲染成表格"
    assert len(at.dataframe[0].value) >= 1
    # 会话 id 必须被后端回传并记住，后续轮次才能同会话
    assert at.session_state["session_id"]


@pytest.mark.skipif(not backend_up(), reason=f"后端未启动（{API_BASE}），跳过端到端用例")
def test_clarify_flow_renders_warning():
    at = AppTest.from_file(APP_FILE, default_timeout=60).run()
    at.chat_input[0].set_value("业绩怎么样").run()

    assert not at.exception
    data = at.session_state["messages"][1]["data"]
    assert data["route"] == "clarify"
    assert data["need_clarification"] is True
    assert at.warning, "澄清反问必须以醒目提示展示给用户"


@pytest.mark.skipif(not backend_up(), reason=f"后端未启动（{API_BASE}），跳过端到端用例")
def test_history_survives_second_question():
    """P0-7：答完第一轮后再问一轮，第一轮结果不能消失。"""
    at = AppTest.from_file(APP_FILE, default_timeout=60).run()
    at.chat_input[0].set_value("差旅费报销上限是多少").run()
    assert not at.exception
    at.chat_input[0].set_value("报销流程要走哪几步").run()

    assert not at.exception
    messages = at.session_state["messages"]
    assert len(messages) == 4, "第二问之后应保留第一轮历史（4 条消息）"
    assert messages[1]["data"]["route"] == "rag"
    assert messages[3]["data"]["route"] == "rag"
