"""多模态可解释问数/问答智能体 —— 前端（C 维护）。

设计要点（对应 Day1 体检的 P0-7）：
- 会话式 UI 保存当前连接内的历史；完整刷新可能重建会话。
- 先展示答案与结果，再按需展开 SQL、来源和执行步骤。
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

import altair as alt
import pandas as pd
import requests
import streamlit as st

API_BASE = os.getenv("API_BASE", "http://127.0.0.1:8000").rstrip("/")

SAMPLE_QUESTIONS = {
    ":material/database: 单表查询": "2024年1月销售额是多少",
    ":material/bar_chart: 分组统计": "2024年各地区的销售额排名",
    ":material/menu_book: 文档问答": "差旅费报销上限是多少",
    ":material/hub: 混合查询": "按销售数据分析规范，2024年各地区的销售额排名是怎样的",
    ":material/help: 澄清反问": "业绩怎么样",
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
        number_formats = {
            col: "{:,.2f}" if pd.api.types.is_float_dtype(frame[col]) else "{:,.0f}"
            for col in frame.columns if pd.api.types.is_numeric_dtype(frame[col])
        }
        st.dataframe(frame.style.format(number_formats, na_rep="—"), hide_index=True)
        if len(frame) > 1 and frame.shape[1] == 2 and pd.api.types.is_numeric_dtype(frame.iloc[:, 1]):
            category, value = frame.columns
            chart_data = frame.copy()
            chart_data[category] = chart_data[category].astype(str)
            chart = alt.Chart(chart_data).mark_bar(color="#60a5fa", cornerRadiusEnd=4).encode(
                x=alt.X(field=str(value), type="quantitative", title=str(value),
                        axis=alt.Axis(format=",.0f"), scale=alt.Scale(zero=True)),
                y=alt.Y(field=str(category), type="nominal", title=None,
                        sort=chart_data[category].tolist()),
                tooltip=[alt.Tooltip(field=str(category), type="nominal"),
                         alt.Tooltip(field=str(value), type="quantitative", format=",.2f")],
            ).properties(height=min(480, max(180, len(frame) * 38)))
            st.altair_chart(chart, width="stretch")

    with st.expander("查看 SQL 与查询口径", icon=":material/code:"):
        if data.get("rewritten_question"):
            st.caption(f"查询口径：{data['rewritten_question']}")
        if data.get("sql"):
            st.code(data["sql"], language="sql")
        for item in data.get("schema_used") or []:
            cols = "、".join(item.get("columns") or []) or "-"
            st.markdown(f"- `{item.get('table')}` → {cols}　{item.get('reason') or ''}")


def render_rag_evidence(data: dict) -> None:
    retrieval = data.get("retrieval") or {}
    citations = data.get("citations") or []
    if citations:
        st.markdown("**答案来源**")
        for c in citations:
            loc = f"{c.get('source') or c.get('doc_id')}"
            if c.get("page"):
                loc += f" 第 {c['page']} 页"
            with st.expander(f"[{c.get('id')}] {c.get('title') or '文档来源'} · {loc}"):
                st.markdown(c.get("quote") or "（无引用原文）")

    docs = data.get("retrieved_docs") or []
    if docs:
        with st.expander(f"查看全部检索片段（{len(docs)} 条）", icon=":material/search:"):
            for i, doc in enumerate(docs, 1):
                score = doc.get("score")
                score_text = f"{score:.3f}" if isinstance(score, (int, float)) else "-"
                title = doc.get("title") or doc.get("doc_id") or "片段"
                st.markdown(f"**[{i}] {title}**")
                st.caption(f"来源：{doc.get('source') or '未提供'} · 相关度：{score_text}")
                st.markdown(doc.get("content") or "（无内容）")
                if doc.get("highlight"):
                    st.caption("命中：" + " / ".join(doc["highlight"]))
                if i < len(docs):
                    st.divider()

    if retrieval:
        with st.expander("检索详情", icon=":material/manage_search:"):
            st.json(retrieval, expanded=False)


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
    if isinstance(data.get("total_ms"), (int, float)):
        elapsed = data["total_ms"]
        duration = f"{elapsed:.0f} 毫秒" if elapsed < 1000 else f"{elapsed / 1000:.2f} 秒"
        head += f"　:gray[用时 {duration}]"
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

    if isinstance(confidence, (int, float)):
        with st.expander("分数说明", icon=":material/info:"):
            st.caption(f"系统置信度：{confidence:.2f}。该分数不是经过校准的答案正确率。")
            if route in ("rag", "hybrid"):
                st.caption("RAG 部分按检索分数估算；即使资料不足也可能得分较高，请结合来源原文判断。")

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
        st.caption(f"trace_id `{data.get('trace_id')}`")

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
    st.markdown("### eCloud Agent")
    st.caption("问数据 · 查文档 · 看依据")
    st.divider()
    st.subheader("运行状态")
    if health.get("status") == "ok":
        if health.get("mock"):
            st.warning("当前为 MOCK 模式：回答是占位文本，请在 .env 配置 LLM_API_KEY 后重启后端。",
                       icon=":material/warning:")
        else:
            st.success("服务已连接", icon=":material/check_circle:")
            st.caption(f"当前模型：{health.get('model') or '未提供'}")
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
    st.caption(f"数据库表：{'、'.join(tables) if tables else '未就绪（跑 scripts/seed_db.py）'}")
    for table in (schema.get("description") or {}).get("tables", []):
        with st.expander(f"{table.get('alias') or table.get('name')}（{table.get('name')}）"):
            st.caption(table.get("description") or "")
            frame = pd.DataFrame([
                {"字段": c.get("name"), "中文名": c.get("alias"), "类型": c.get("type")}
                for c in table.get("columns", [])
            ])
            st.dataframe(frame, hide_index=True)
            metrics = table.get("metrics") or []
            if metrics:
                st.caption("指标口径： " + "；".join(
                    f"{m.get('name')}={m.get('expr')}" for m in metrics))

    st.divider()
    st.caption("查看接口文档")
    st.markdown(f"[打开 /docs]({API_BASE}/docs)　·　[健康检查]({API_BASE}/health)")

# --------------------------------------------------------------------- 主界面
st.title("多模态可解释问数 / 问答智能体")
st.caption("直接提问，获得回答；展开数据、文档来源和执行步骤，核对每一次结果。")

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
    st.markdown("### 从一个问题开始")
    left, right = st.columns(2)
    with left:
        with st.container(border=True):
            st.markdown("#### 问数据")
            st.write("查金额、看排名，将结果展示为表格和图表。")
            st.caption("例如：2024 年各地区的销售额排名")
    with right:
        with st.container(border=True):
            st.markdown("#### 查文档")
            st.write("查制度与流程，结合原文和页码核对回答。")
            st.caption("例如：差旅费报销上限是多少？")
    st.caption("当前展示为示例数据。可检索已建索引的 PDF、Markdown 和 TXT 文档；图像与表格理解尚未接入。")
    picked = st.pills(
        "试试这些问题：", list(SAMPLE_QUESTIONS.keys()), label_visibility="collapsed"
    )
    if picked:
        prompt = SAMPLE_QUESTIONS[picked]

typed = st.chat_input("输入问题，例如：2024 年各地区的销售额排名")
prompt = prompt or typed

# --------------------------------------------------------------------- 慢操作放最后
if prompt:
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    with st.chat_message("assistant"):
        try:
            with st.spinner("正在查询并整理回答，请稍候…"):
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
