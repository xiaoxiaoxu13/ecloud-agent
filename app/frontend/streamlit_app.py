"""多模态可解释问数/问答智能体 —— 前端（A 维护）。

设计要点（对应 Day1 体检的 P0-7）：
- 会话式 UI（st.chat_message + st.chat_input）：天然支持"澄清反问"的多轮闭环，
  用 st.session_state 保存整段对话，刷新/交互不会丢答案。
- 推理链路用 st.status(type="step") 画成**时间轴**，每步带状态/耗时，可展开看 input/output。
- SQL 结果用 st.dataframe 真表格渲染（+ 少量数据自动配柱状图），这是"问数"的核心证据。
- 检索片段带 score/page/source，并展示引用溯源 citations。
- 顶部/侧边栏显示后端是否处于 MOCK 模式，避免"演了个假的"。
- 页面顶部先渲染快速 UI，把慢的网络请求放在最后。

启动：bash scripts/start_ui.sh    （后端需先起：bash scripts/start_api.sh）
"""

import json
import os
from typing import Any

import pandas as pd
import requests
import streamlit as st

API_BASE = os.getenv("API_BASE", "http://127.0.0.1:8000").rstrip("/")

SAMPLE_QUESTIONS = {
    ":material/database: 问数（带明细）": "查询2024年1月的销售额",
    ":material/emoji_events: 口径过滤": "销售冠军是谁",
    ":material/bar_chart: 分组统计": "统计各地区的销售额",
    ":material/menu_book: 文档问答": "差旅费报销上限是多少？",
    ":material/hub: 混合查询": "查询张伟的销售额，并总结他的成功方法论",
    ":material/help: 澄清反问": "销售额是多少",
}

ROUTE_LABEL = {
    "sql": ":blue-badge[SQL 问数]",
    "rag": ":green-badge[文档问答]",
    "hybrid": ":violet-badge[混合查询]",
    "clarify": ":orange-badge[需要澄清]",
    "error": ":red-badge[异常]",
    "unknown": ":gray-badge[未知]",
}

st.set_page_config(
    page_title="多模态可解释问数/问答智能体",
    page_icon=":material/query_stats:",
    layout="wide",
)


# --------------------------------------------------------------------- 后端交互（带缓存/容错）
@st.cache_data(ttl=10, show_spinner=False)
def fetch_health() -> dict:
    try:
        resp = requests.get(f"{API_BASE}/health", timeout=5)
        resp.raise_for_status()
        return resp.json()
    except Exception as e:
        return {"status": "down", "error": f"{type(e).__name__}: {e}"}


@st.cache_data(ttl=60, show_spinner=False)
def fetch_schema() -> dict:
    try:
        resp = requests.get(f"{API_BASE}/api/schema", timeout=10)
        resp.raise_for_status()
        return resp.json()
    except Exception:
        return {}


def ask_backend(question: str, session_id: str | None) -> dict:
    """调用后端。错误信息要具体（把 FastAPI 的 detail 带出来），不要吞掉。"""
    payload: dict[str, Any] = {"question": question}
    if session_id:
        payload["session_id"] = session_id
    resp = requests.post(f"{API_BASE}/api/ask", json=payload, timeout=180)
    if resp.status_code >= 400:
        detail = resp.text[:400]
        try:
            detail = json.dumps(resp.json(), ensure_ascii=False)[:400]
        except Exception:
            pass
        raise RuntimeError(f"后端返回 {resp.status_code}：{detail}")
    return resp.json()


# --------------------------------------------------------------------- 渲染：证据链
def render_sql_evidence(data: dict) -> None:
    sql_result = data.get("sql_result") or {}
    if data.get("rewritten_question"):
        st.caption(f"问句改写：{data['rewritten_question']}")

    if data.get("sql"):
        st.markdown("**生成的 SQL**")
        st.code(data["sql"], language="sql")

    schema_used = data.get("schema_used") or []
    if schema_used:
        st.markdown("**Schema Linking（用到的表与字段）**")
        for item in schema_used:
            cols = "、".join(item.get("columns") or []) or "-"
            reason = item.get("reason") or ""
            st.markdown(f"- `{item.get('table')}` → {cols}　{reason}")

    if sql_result.get("error"):
        st.error(f"SQL 执行失败：{sql_result['error']}")
        return

    columns = sql_result.get("columns") or []
    rows = sql_result.get("rows") or []
    if columns or rows:
        st.markdown(f"**查询结果**（{sql_result.get('row_count', len(rows))} 行"
                    f"{'，已截断' if sql_result.get('truncated') else ''}"
                    f" / {sql_result.get('execution_ms', 0)} ms）")
        frame = pd.DataFrame(rows, columns=columns or None)
        st.dataframe(frame, hide_index=True)
        if len(frame) > 1 and frame.shape[1] == 2 and pd.api.types.is_numeric_dtype(frame.iloc[:, 1]):
            st.bar_chart(frame, x=frame.columns[0], y=frame.columns[1], height=280)


def render_rag_evidence(data: dict) -> None:
    retrieval = data.get("retrieval") or {}
    if retrieval:
        bits = [
            f"模式 {retrieval.get('mode') or '-'}",
            f"top_k {retrieval.get('top_k') or '-'}",
            f"耗时 {retrieval.get('took_ms') or '-'} ms",
        ]
        if retrieval.get("rerank_model"):
            bits.append(f"重排 {retrieval['rerank_model']}")
        st.caption("检索： " + " ｜ ".join(bits))

    citations = data.get("citations") or []
    if citations:
        st.markdown("**引用溯源**")
        for c in citations:
            loc = f"{c.get('source') or c.get('doc_id')}"
            if c.get("page"):
                loc += f" 第 {c['page']} 段"
            st.markdown(f"- [{c.get('id')}] {loc}：{c.get('quote') or ''}")

    docs = data.get("retrieved_docs") or []
    if docs:
        st.markdown(f"**检索片段**（{len(docs)} 条）")
        for i, doc in enumerate(docs, 1):
            score = doc.get("score")
            score_text = f"{score:.3f}" if isinstance(score, (int, float)) else "-"
            title = doc.get("title") or doc.get("doc_id") or "片段"
            with st.expander(f"[{i}] {title}　·　相关度 {score_text}"
                             f"{'　·　' + str(doc.get('source')) if doc.get('source') else ''}"):
                st.markdown(doc.get("content") or "（无内容）")
                if doc.get("highlight"):
                    st.caption("命中：" + " / ".join(doc["highlight"]))


def render_trace(data: dict) -> None:
    steps = data.get("steps") or []
    total_ms = data.get("total_ms")
    errors = [s for s in steps if s.get("status") == "error"]
    label = f"推理链路　{len(steps)} 步　{total_ms if total_ms is not None else '-'} ms"
    if errors:
        label += f"　（{len(errors)} 步失败）"

    if not steps:
        st.caption("本次没有采集到推理步骤。")
        return

    with st.status(label, type="compact", expanded=bool(errors)) as status:
        for step in steps:
            state = "error" if step.get("status") == "error" else "complete"
            head = f"`{step.get('tool')}`　{step.get('elapsed_ms', 0)} ms"
            if step.get("status") == "error":
                head += f"　—　{step.get('error')}"
            with st.status(head, type="step", state=state):
                with st.container(horizontal=True):
                    st.caption(f"输入")
                st.json(step.get("input"), expanded=False)
                if step.get("output") is not None:
                    st.caption("输出")
                    st.json(step.get("output"), expanded=False)
                meta = step.get("meta")
                if meta:
                    st.caption("模型元信息（可解释性：用了哪个模型/多少 token）")
                    st.json(meta, expanded=False)
        status.update(label=label, state="complete")


def render_assistant_message(data: dict) -> None:
    route = data.get("route", "unknown")
    confidence = data.get("confidence")
    head = ROUTE_LABEL.get(route, route)
    if isinstance(confidence, (int, float)):
        head += f"　:gray[置信度 {confidence:.2f}]"
    st.markdown(head)

    if data.get("error"):
        st.error(f"部分环节失败：{data['error']}")
    if data.get("need_clarification") and data.get("clarification_question"):
        st.warning(data["clarification_question"])

    st.markdown(data.get("answer") or "（无回答）")

    has_sql = bool(data.get("sql") or data.get("sql_result"))
    has_rag = bool(data.get("retrieved_docs") or data.get("citations"))
    if has_sql or has_rag:
        labels = []
        if has_sql:
            labels.append(":material/database: 数据依据")
        if has_rag:
            labels.append(":material/menu_book: 知识依据")
        labels.append(":material/account_tree: 推理链路")
        tabs = st.tabs(labels)
        idx = 0
        if has_sql:
            with tabs[idx]:
                render_sql_evidence(data)
            idx += 1
        if has_rag:
            with tabs[idx]:
                render_rag_evidence(data)
            idx += 1
        with tabs[idx]:
            render_trace(data)
    else:
        render_trace(data)

    c1, c2 = st.columns([1, 4])
    with c1:
        st.download_button(
            "下载推理链路",
            data=json.dumps(data, ensure_ascii=False, indent=2),
            file_name=f"trace-{data.get('trace_id', 'unknown')[:8]}.json",
            mime="application/json",
            key=f"dl-{data.get('trace_id')}",
            icon=":material/download:",
        )
    with c2:
        st.caption(f"trace_id `{data.get('trace_id')}`"
                   f"{'　·　已落盘 ' + str(data.get('trace_path')) if data.get('trace_path') else ''}")


# --------------------------------------------------------------------- 会话状态（集中初始化）
if "messages" not in st.session_state:
    st.session_state.messages = []
if "session_id" not in st.session_state:
    st.session_state.session_id = None
if "pending" not in st.session_state:
    st.session_state.pending = None

health = fetch_health()

# --------------------------------------------------------------------- 侧边栏
with st.sidebar:
    st.subheader("运行状态")
    if health.get("status") == "ok":
        if health.get("mock"):
            st.warning("当前为 MOCK 模式：回答是占位文本，请在 .env 配置 LLM_API_KEY 后重启后端。",
                       icon=":material/warning:")
        else:
            st.success(f"后端在线　模型 `{health.get('model')}`", icon=":material/check_circle:")
    else:
        st.error("后端未连接", icon=":material/error:")
        st.caption(health.get("error", ""))
        st.caption(f"请先执行：`bash scripts/start_api.sh`（后端地址 {API_BASE}）")
        if st.button("重试连接", icon=":material/refresh:"):
            fetch_health.clear()
            st.rerun()

    st.divider()
    st.subheader("数据资产")
    schema = fetch_schema()
    tables = schema.get("tables_in_db") or []
    st.caption(f"数据库表：{'、'.join(tables) if tables else '未就绪（跑 python scripts/init_data.py）'}")
    description = schema.get("description") or {}
    for table in description.get("tables", []):
        table_name = table.get("table_name") or table.get("name") or "?"
        chinese = table.get("chinese_name") or table_name
        with st.expander(f"{chinese}（{table_name}）"):
            st.caption(table.get("description") or "")
            frame = pd.DataFrame([
                {
                    "字段": c.get("name"),
                    "中文名": c.get("chinese_name") or "",
                    "类型": c.get("type") or "",
                    "同义词": "、".join(c.get("aliases") or []),
                    "枚举值": "、".join(c.get("enum") or []),
                }
                for c in table.get("columns", [])
            ])
            st.dataframe(frame, hide_index=True)

    metrics = description.get("business_metrics") or []
    if metrics:
        st.markdown("**业务指标口径**")
        for metric in metrics:
            with st.expander(metric.get("metric") or "指标"):
                st.caption(metric.get("description") or "")
                st.code(metric.get("formula") or "", language="sql")
                if metric.get("default_where"):
                    st.caption("默认过滤：" + " AND ".join(metric["default_where"]))
                if metric.get("aliases"):
                    st.caption("同义词：" + "、".join(metric["aliases"]))

    st.divider()
    st.caption("查看接口文档")
    st.markdown(f"[打开 /docs]({API_BASE}/docs)　·　[健康检查]({API_BASE}/health)")

# --------------------------------------------------------------------- 主界面
st.title("多模态可解释问数/问答智能体")
st.caption("用自然语言问数据与文档：每一步 SQL、每一段检索、每一次工具调用都可追溯。")

# 历史消息（快速渲染，先于任何慢操作）
for message in st.session_state.messages:
    with st.chat_message(message["role"]):
        if message["role"] == "assistant":
            render_assistant_message(message["data"])
        else:
            st.markdown(message["content"])

# 首个问题之前的示例引导
prompt: str | None = None
if not st.session_state.messages:
    picked = st.pills(
        "试试这些问题：", list(SAMPLE_QUESTIONS.keys()), label_visibility="collapsed"
    )
    if picked:
        prompt = SAMPLE_QUESTIONS[picked]

typed = st.chat_input("例如：2024年各地区的销售额排名是怎样的？")
prompt = prompt or typed

# --------------------------------------------------------------------- 慢操作放最后
if prompt:
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    with st.chat_message("assistant"):
        try:
            with st.spinner("正在规划查询路径、执行 SQL / 检索知识库…"):
                data = ask_backend(prompt, st.session_state.session_id)
            st.session_state.session_id = data.get("session_id") or st.session_state.session_id
            render_assistant_message(data)
            st.session_state.messages.append({"role": "assistant", "data": data})
        except Exception as e:
            message = f"调用后端失败：{e}"
            st.error(message)
            st.caption(f"排查：① 后端是否已启动（{API_BASE}/health）② 端口是否被占用 ③ 网络/超时")
            st.session_state.messages.append({
                "role": "assistant",
                "data": {"route": "error", "answer": message, "steps": [], "error": str(e)},
            })

# 清除对话
if st.session_state.messages:
    with st.sidebar:
        st.divider()
        if st.button("清空对话", icon=":material/delete:"):
            st.session_state.messages = []
            st.session_state.session_id = None
            st.rerun()
