"""冒烟测试：服务能起来、四个路由都能走通、入参校验生效。

这些用例不依赖真实 LLM（.env 没 Key 时自动走 mock），所以 CI/本地随时可跑。
"""

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health_reports_mock_state():
    """P0-4：/health 必须能自证是否处于 MOCK，避免"演了个假的"。"""
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert "llm_configured" in body and "mock" in body
    assert isinstance(body["mock"], bool)


def test_ready_reports_dependencies():
    """P0-11：/ready 暴露数据库/文档/索引/Key 的就绪情况。"""
    body = client.get("/ready").json()
    assert "db_exists" in body and "docs" in body and "llm_configured" in body
    assert body["status"] in {"ready", "degraded"}


def test_ask_sql_route_returns_real_rows():
    r = client.post("/api/ask", json={"question": "2024年1月销售额是多少"})
    assert r.status_code == 200
    data = r.json()
    assert data["route"] == "sql"
    assert data["sql"] and "sales_orders" in data["sql"]
    # 指标默认口径必须带上 status='已完成'
    assert "已完成" in data["sql"]
    assert data["sql_result"]["row_count"] >= 1
    assert data["schema_used"], "可解释性要求：必须给出 Schema Linking 证据"
    assert data["trace_id"]


def test_ask_rag_route_returns_docs_and_citations():
    r = client.post("/api/ask", json={"question": "差旅费报销上限是多少"})
    data = r.json()
    assert data["route"] == "rag"
    assert data["retrieved_docs"], "RAG 必须返回检索片段"
    doc = data["retrieved_docs"][0]
    for key in ("doc_id", "content", "score"):
        assert key in doc, f"检索片段缺少契约字段 {key}"
    assert data["citations"], "可解释性要求：必须给出引用溯源"


def test_ask_clarify_route():
    data = client.post("/api/ask", json={"question": "业绩怎么样"}).json()
    assert data["route"] == "clarify"
    assert data["need_clarification"] is True
    assert data["clarification_question"]


def test_ask_hybrid_route_merges_both_sources():
    data = client.post(
        "/api/ask",
        json={"question": "按销售数据分析规范，2024年各地区的销售额排名是怎样的"},
    ).json()
    assert data["route"] == "hybrid"
    assert data["sql_result"] is not None
    assert data["retrieved_docs"]
    tools = [s["tool"] for s in data["steps"]]
    assert "fusion" in tools, "混合查询必须留下融合步骤痕迹"


def test_steps_are_typed_and_have_status():
    """P0-6：每一步都要有 status，前端才能画出带状态的调用链。"""
    data = client.post("/api/ask", json={"question": "2024年1月销售额是多少"}).json()
    assert data["steps"], "必须返回工具调用链"
    for step in data["steps"]:
        assert set(step) >= {"step", "tool", "status", "elapsed_ms"}
        assert step["status"] in {"ok", "error"}
    assert data["total_ms"] is not None


def test_question_validation():
    assert client.post("/api/ask", json={"question": ""}).status_code == 422
    assert client.post("/api/ask", json={"question": "测" * 501}).status_code == 422
    assert client.post("/api/ask", json={}).status_code == 422


def test_trace_can_be_replayed():
    data = client.post("/api/ask", json={"question": "2024年1月销售额是多少"}).json()
    replay = client.get(f"/api/trace/{data['trace_id']}")
    assert replay.status_code == 200
    assert replay.json()["trace_id"] == data["trace_id"]
    assert replay.json()["steps"]


def test_schema_endpoint():
    body = client.get("/api/schema").json()
    assert "sales_orders" in body["tables_in_db"]
    names = [t["name"] for t in body["description"]["tables"]]
    assert "sales_orders" in names
