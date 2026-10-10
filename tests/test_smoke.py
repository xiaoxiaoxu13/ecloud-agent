"""冒烟测试：服务能起来、各条路径都能走通、入参校验生效。

问题集取自 data/eval/questions.jsonl 的官方评测题（全量路由回归见 tests/test_routing.py），
这里挑几条覆盖四条路径：sql / rag / hybrid / clarify。
不依赖真实 LLM（未配 Key 时自动走 MOCK），本地与 CI 随时可跑。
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
    assert {"db_exists", "docs", "llm_configured"} <= set(body)
    assert body["status"] in {"ready", "degraded"}


def test_ask_sql_route_returns_real_rows():
    r = client.post("/api/ask", json={"question": "查询2024年1月的销售额"})
    assert r.status_code == 200
    data = r.json()
    assert data["route"] == "sql"
    assert data["sql"] and "sales" in data["sql"]
    assert data["sql_result"]["row_count"] >= 1
    assert data["schema_used"], "可解释性要求：必须给出 Schema Linking 证据"
    assert data["trace_id"]


def test_ask_sql_uses_semantic_layer_metric():
    """指标口径必须来自语义层：销售冠军只统计已完成订单（否则会算成李娜）。"""
    data = client.post("/api/ask", json={"question": "销售冠军是谁"}).json()
    assert data["route"] == "sql"
    assert "已完成" in data["sql"], "销售冠军口径必须过滤 status='已完成'"
    assert "张伟" in data["answer"]


def test_ask_rag_route_returns_docs_and_citations():
    data = client.post("/api/ask", json={"question": "差旅费报销上限是多少？"}).json()
    assert data["route"] == "rag"
    assert data["retrieved_docs"], "RAG 必须返回检索片段"
    for key in ("doc_id", "content", "score"):
        assert key in data["retrieved_docs"][0], f"检索片段缺少契约字段 {key}"
    assert data["citations"], "可解释性要求：必须给出引用溯源"


def test_ask_clarify_route():
    data = client.post("/api/ask", json={"question": "销售额是多少"}).json()
    assert data["route"] == "clarify"
    assert data["need_clarification"] is True
    assert data["clarification_question"]


def test_ask_hybrid_route_merges_both_sources():
    data = client.post(
        "/api/ask", json={"question": "查询张伟的销售额，并总结他的成功方法论"}
    ).json()
    assert data["route"] == "hybrid"
    assert data["sql_result"] is not None, "混合查询必须带数据来源"
    assert data["retrieved_docs"], "混合查询必须带知识来源"
    tools = [s["tool"] for s in data["steps"]]
    assert "fusion" in tools, "混合查询必须留下融合步骤痕迹"


def test_steps_are_typed_and_have_status():
    """P0-6：每一步都要有 status，前端才能画出带状态的调用链。"""
    data = client.post("/api/ask", json={"question": "查询2024年1月的销售额"}).json()
    assert data["steps"], "必须返回工具调用链"
    for step in data["steps"]:
        assert {"step", "tool", "status", "elapsed_ms"} <= set(step)
        assert step["status"] in {"ok", "error"}
    assert [s["step"] for s in data["steps"]] == list(range(1, len(data["steps"]) + 1))
    assert data["total_ms"] is not None


def test_debug_mode_records_step():
    """debug=true 必须真的在链路里留下 debug_mode 步骤（曾因漏写 with 而静默失效）。"""
    normal = client.post("/api/ask", json={"question": "查询2024年1月的销售额"}).json()
    debug = client.post("/api/ask",
                        json={"question": "查询2024年1月的销售额", "debug": True}).json()
    assert "debug_mode" not in [s["tool"] for s in normal["steps"]]
    assert "debug_mode" in [s["tool"] for s in debug["steps"]]


def test_question_validation():
    assert client.post("/api/ask", json={"question": ""}).status_code == 422
    assert client.post("/api/ask", json={"question": "测" * 501}).status_code == 422
    assert client.post("/api/ask", json={}).status_code == 422


def test_trace_can_be_replayed():
    data = client.post("/api/ask", json={"question": "查询2024年1月的销售额"}).json()
    replay = client.get(f"/api/trace/{data['trace_id']}")
    assert replay.status_code == 200
    assert replay.json()["trace_id"] == data["trace_id"]
    assert replay.json()["steps"]


def test_schema_endpoint_uses_semantic_layer():
    body = client.get("/api/schema").json()
    assert "sales" in body["tables_in_db"]
    assert "employees" in body["tables_in_db"]
    tables = body["description"]["tables"]
    assert {t.get("table_name") for t in tables} >= {"sales", "employees"}
    assert body["description"].get("business_metrics"), "语义层必须包含业务指标"
