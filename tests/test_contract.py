"""契约测试（B/C 的防漂移护栏 —— 比口头约定强 10 倍）。

任何人改了 nl2sql/rag 的返回字段、把形态改坏，这里会立刻红。
B/C 每天提交前必须本地跑通：
    python -m pytest tests/test_contract.py -v
"""

import asyncio

from app.api.schemas import AskResponse, RetrievedDoc, SqlResult
from app.core.trace import Trace
from app.services import nl2sql, rag

SQL_REQUIRED_KEYS = {
    "answer", "sql", "sql_result", "schema_used", "rewritten_question",
    "confidence", "need_clarification", "clarification_question", "error",
}
RAG_REQUIRED_KEYS = {
    "answer", "retrieved_docs", "citations", "retrieval",
    "confidence", "need_clarification", "clarification_question", "error",
}


def _run(coro):
    return asyncio.run(coro)


def test_nl2sql_returns_contract_fields():
    trace = Trace()
    out = _run(nl2sql.query("查询2024年1月的销售额", trace))
    assert isinstance(out, dict)
    missing = SQL_REQUIRED_KEYS - set(out)
    assert not missing, f"nl2sql 返回值缺少契约字段: {missing}"
    assert isinstance(out["answer"], str) and out["answer"]
    assert isinstance(out["schema_used"], list)
    assert out["error"] is None


def test_rag_returns_contract_fields():
    trace = Trace()
    out = _run(rag.query("差旅费报销上限是多少", trace))
    assert isinstance(out, dict)
    missing = RAG_REQUIRED_KEYS - set(out)
    assert not missing, f"rag 返回值缺少契约字段: {missing}"
    assert isinstance(out["retrieved_docs"], list)
    for doc in out["retrieved_docs"]:
        RetrievedDoc.model_validate(doc)  # 形态必须能被契约模型接受


def test_both_modules_never_raise():
    """契约硬性要求：不许把异常抛给 Agent。"""
    for question in ["", "???", "a" * 500, "🤖🤖🤖", "'; DROP TABLE sales; --"]:
        for module in (nl2sql, rag):
            out = _run(module.query(question, Trace()))
            assert isinstance(out, dict)
            assert "error" in out


def test_sql_engine_rejects_writes():
    from app.services import sql_engine

    for bad in ["DROP TABLE sales", "DELETE FROM sales",
                "UPDATE sales SET amount=0", "PRAGMA table_info(x)"]:
        result = sql_engine.execute(bad)
        assert result["error"], f"写操作应当被拒绝: {bad}"
        assert result["rows"] == []


def test_sql_engine_accepts_select_and_caps_rows():
    from app.services import sql_engine

    result = sql_engine.execute("SELECT * FROM sales", max_rows=3)
    assert result["error"] is None
    assert result["row_count"] == 3
    assert result["truncated"] is True
    assert result["columns"]


def test_nl2sql_is_driven_by_semantic_layer():
    """NL2SQL 的指标口径必须来自语义层，而不是硬编码在代码里。"""
    from app.services.semantic import load

    semantic = load()
    labels = [m["label"] for m in semantic["metrics"]]
    assert "销售额" in labels and "销售冠军" in labels, f"语义层缺少业务指标: {labels}"

    out = _run(nl2sql.query("销售冠军是谁", Trace()))
    champion_metric = next(m for m in semantic["metrics"] if m["label"] == "销售冠军")
    for clause in champion_metric["default_where"]:
        assert clause in (out["sql"] or ""), \
            f"销售冠军的 SQL 必须带上语义层口径 {clause}"
    assert "sales" in (out["sql"] or ""), "SQL 必须查语义层里登记的表"


def test_sql_result_accepts_both_shapes():
    """P0-6：B 返回 dict 或 list[dict] 都必须能转成契约结构。"""
    as_dict = SqlResult.from_any(
        {"columns": ["a"], "rows": [[1]], "row_count": 1, "execution_ms": 3}
    )
    assert as_dict and as_dict.row_count == 1 and as_dict.error is None

    as_list = SqlResult.from_any([{"month": "1月", "amount": 100}, {"month": "2月", "amount": 200}])
    assert as_list and as_list.columns == ["month", "amount"]
    assert as_list.rows == [["1月", 100], ["2月", 200]]

    assert SqlResult.from_any(None) is None
    # 无法识别的形态也不许抛异常
    assert SqlResult.from_any(12345).error is not None


def test_dirty_doc_does_not_break_whole_response():
    """P0-6：一条脏片段只能丢它自己，不能让整个回答变成 error。"""
    from app.api.routes import _to_docs

    docs = _to_docs([
        {"doc_id": "ok", "content": "正常片段", "score": 0.9},
        {"text": "字段名写错了、还缺 content"},          # 脏数据
        {"doc_id": "ok2", "content": "另一个正常片段"},
    ])
    assert docs is not None
    assert len(docs) == 2, "坏片段应被跳过，好片段必须保留"
    assert all(isinstance(d, RetrievedDoc) for d in docs)

    # 全空/全脏 → 返回 None 而不是异常
    assert _to_docs([]) is None
    assert _to_docs([{"nonsense": 1}]) is None


def test_ask_response_accepts_module_payloads():
    """把两个模块的真实返回直接塞进响应模型，确保契约闭环。"""
    sql_out = _run(nl2sql.query("查询2024年1月的销售额", Trace()))
    rag_out = _run(rag.query("差旅费报销上限是多少？", Trace()))
    resp = AskResponse(
        trace_id="t-1",
        answer=sql_out["answer"],
        route="hybrid",
        sql=sql_out["sql"],
        sql_result=SqlResult.from_any(sql_out["sql_result"]),
        schema_used=sql_out["schema_used"],
        retrieved_docs=rag_out["retrieved_docs"],
        citations=rag_out["citations"],
        retrieval=rag_out["retrieval"],
    )
    # 2024-01 按产品拆开 → 2 行
    assert resp.sql_result and resp.sql_result.row_count == 2
    assert resp.retrieved_docs and resp.citations
