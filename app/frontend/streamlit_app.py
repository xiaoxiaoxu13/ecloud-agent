"""多模态可解释问数/问答智能体 —— 前端（A 维护）。

功能清单（对应用户本轮要求）：
1. SQL 结果表格：`st.dataframe(pd.DataFrame(rows, columns=cols))` + row_count / execution_ms
2. 引用来源：`[id] 文档名 第X页：引用原文`
3. 置信度：`st.metric`
4. 澄清交互：`st.warning` + 补充信息输入框 + "提交补充"按钮（原问题 + 补充 一起重问）
5. 多轮历史：`st.session_state` 保存最近 5 轮，页面底部展示"历史问答"
6. 多模态占位：`st.file_uploader`（png/jpg/pdf）→ base64 → 请求 JSON 的 `image_base64`
7. 示例问题按钮：4 个

同时保留原有能力：推理链路时间轴（st.status type="step"）、SQL / 检索依据分页、Schema Linking、
引用溯源、trace 下载、侧边栏数据资产与 MOCK 模式告警。

启动：bash scripts/start_ui.sh    （后端需先起：bash scripts/start_api.sh）
"""

import base64
import json
import os
from typing import Any

import pandas as pd
import requests
import streamlit as st

API_BASE = os.getenv("API_BASE", "http://127.0.0.1:8000").rstrip("/")

# --------------------------------------------------------------------- 示例问题（需求 7）
SAMPLE_QUESTIONS = [
    "查询2024年1月销售额",
    "差旅费报销上限是多少",
    "查询张伟的销售额，并总结他的成功方法论",
    "业绩增长怎么样",
]

ROUTE_LABEL = {
    "sql": ":blue-badge[SQL 问数]",
    "rag": ":green-badge[文档问答]",
    "hybrid": ":violet-badge[混合查询]",
    "clarify": ":orange-badge[需要澄清]",
    "abstain": ":gray-badge[未覆盖]",
    "error": ":red-badge[异常]",
    "unknown": ":gray-badge[未知]",
}

MAX_HISTORY_ROUNDS = 5          # 需求 5：只保留最近 5 轮
MAX_QUESTION_CHARS = 500        # 与后端 AskRequest.question 的 max_length 保持一致
LARGE_UPLOAD_KB = 2048          # 超过这个体积只提醒，不阻止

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


def ask_backend(question: str, session_id: str | None, image_base64: str | None = None) -> dict:
    """调用后端（API 调用逻辑保持不变，仅按需求 6 追加 image_base64 字段）。"""
    payload: dict[str, Any] = {"question": question[:MAX_QUESTION_CHARS]}
    if session_id:
        payload["session_id"] = session_id
    if image_base64:                       # 需求 6：多模态占位字段
        payload["image_base64"] = image_base64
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
    """需求 1：SQL 结果表格 + row_count / execution_ms。"""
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

    cols = sql_result.get("columns") or []
    rows = sql_result.get("rows") or []
    if cols or rows:
        st.markdown("**查询结果**")
        metric_cols = st.columns(3)
        metric_cols[0].metric("结果行数", sql_result.get("row_count", len(rows)),
                              help="本次 SQL 返回的行数")
        metric_cols[1].metric("执行耗时", f"{sql_result.get('execution_ms', 0)} ms")
        metric_cols[2].metric("是否截断", "是" if sql_result.get("truncated") else "否")
        frame = pd.DataFrame(rows, columns=cols or None)
        st.dataframe(frame, hide_index=True)
        # 两列（维度 + 数值）且多行时顺手给个柱状图，演示更直观
        if len(frame) > 1 and frame.shape[1] == 2 and pd.api.types.is_numeric_dtype(frame.iloc[:, 1]):
            st.bar_chart(frame, x=frame.columns[0], y=frame.columns[1], height=280)


def render_rag_evidence(data: dict) -> None:
    """需求 2：引用来源逐条显示 `[id] 文档名 第X页：引用原文`。"""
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
        st.markdown("**引用来源**")
        for c in citations:
            doc_name = c.get("title") or c.get("doc_id") or c.get("source") or "未命名文档"
            page = c.get("page")
            loc = f" 第{page}页" if page else ""
            st.markdown(f"- **[{c.get('id')}] {doc_name}**{loc}：{c.get('quote') or ''}")

    docs = data.get("retrieved_docs") or []
    if docs:
        st.markdown(f"**检索片段**（{len(docs)} 条）")
        for i, doc in enumerate(docs, 1):
            score = doc.get("score")
            score_text = f"{score:.3f}" if isinstance(score, (int, float)) else "-"
            title = doc.get("title") or doc.get("doc_id") or "片段"
            page_text = f"　·　第{doc['page']}页" if doc.get("page") else ""
            with st.expander(f"[{i}] {title}{page_text}　·　相关度 {score_text}"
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
                st.caption("输入")
                st.json(step.get("input"), expanded=False)
                if step.get("output") is not None:
                    st.caption("输出")
                    st.json(step.get("output"), expanded=False)
                meta = step.get("meta")
                if meta:
                    st.caption("模型元信息（可解释性：用了哪个模型 / 多少 token）")
                    st.json(meta, expanded=False)
        status.update(label=label, state="complete")


def render_assistant_message(data: dict) -> None:
    route = data.get("route", "unknown")
    st.markdown(ROUTE_LABEL.get(route, route))

    if data.get("error"):
        st.error(f"部分环节失败：{data['error']}")

    # 需求 4：澄清反问用 st.warning 显示
    if data.get("need_clarification") and data.get("clarification_question"):
        st.warning(data["clarification_question"])

    st.markdown(data.get("answer") or "（无回答）")

    # 需求 3：置信度用 st.metric 展示
    metric_cols = st.columns(3)
    confidence = data.get("confidence")
    metric_cols[0].metric(
        "置信度",
        f"{confidence:.2f}" if isinstance(confidence, (int, float)) else "-",
        help="模型/规则对本次回答的把握（0~1）",
    )
    metric_cols[1].metric("总耗时", f"{data.get('total_ms', '-')} ms")
    metric_cols[2].metric("推理步数", len(data.get("steps") or []))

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
            file_name=f"trace-{str(data.get('trace_id', 'unknown'))[:8]}.json",
            mime="application/json",
            key=f"dl-{data.get('trace_id')}",
            icon=":material/download:",
        )
    with c2:
        st.caption(f"trace_id `{data.get('trace_id')}`"
                   f"{'　·　已落盘 ' + str(data.get('trace_path')) if data.get('trace_path') else ''}")


# --------------------------------------------------------------------- 会话状态（集中初始化）
if "messages" not in st.session_state:
    st.session_state.messages = []          # 完整对话（含证据），用于主区渲染
if "session_id" not in st.session_state:
    st.session_state.session_id = None      # 后端回传的会话 id，多轮共用
if "history" not in st.session_state:
    st.session_state.history = []           # 需求 5：最近 5 轮摘要
if "pending_clarify" not in st.session_state:
    st.session_state.pending_clarify = None  # 需求 4：最近一次需要澄清的原始问题
if "mm_base64" not in st.session_state:
    st.session_state.mm_base64 = None       # 需求 6：附件 base64
if "mm_name" not in st.session_state:
    st.session_state.mm_name = None


def record_round(question: str, data: dict) -> None:
    """把一轮问答写进历史（只留最近 MAX_HISTORY_ROUNDS 轮）。"""
    st.session_state.history.append({
        "question": question,
        "route": data.get("route", "unknown"),
        "answer": (data.get("answer") or "").strip(),
        "confidence": data.get("confidence"),
        "need_clarification": bool(data.get("need_clarification")),
    })
    st.session_state.history = st.session_state.history[-MAX_HISTORY_ROUNDS:]


def ask_and_render(prompt: str) -> None:
    """统一入口：发请求 → 渲染 → 记历史 → 维护澄清状态。（慢操作，放在最后调用）"""
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    with st.chat_message("assistant"):
        try:
            with st.spinner("正在规划查询路径、执行 SQL / 检索知识库…"):
                data = ask_backend(
                    prompt, st.session_state.session_id, st.session_state.mm_base64
                )
            st.session_state.session_id = data.get("session_id") or st.session_state.session_id
            render_assistant_message(data)
            st.session_state.messages.append({"role": "assistant", "data": data})

            record_round(prompt, data)
            # 需求 4：记录需要澄清的原始问题，供下方"提交补充"使用
            if data.get("need_clarification"):
                st.session_state.pending_clarify = {
                    "question": prompt,
                    "clarification": data.get("clarification_question") or "请补充查询口径。",
                }
            else:
                st.session_state.pending_clarify = None
        except Exception as e:
            message = f"调用后端失败：{e}"
            st.error(message)
            st.caption(f"排查：① 后端是否已启动（{API_BASE}/health）② 端口是否被占用 ③ 网络/超时")
            failed = {"route": "error", "answer": message, "steps": [], "error": str(e)}
            st.session_state.messages.append({"role": "assistant", "data": failed})
            record_round(prompt, failed)
            st.session_state.pending_clarify = None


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
    if st.button("清空对话与历史", icon=":material/delete:"):
        st.session_state.messages = []
        st.session_state.history = []
        st.session_state.session_id = None
        st.session_state.pending_clarify = None
        st.rerun()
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

# ---- 需求 7：示例问题按钮（4 个）
st.markdown("**示例问题**")
sample_container = st.container(horizontal=True)
prompt: str | None = None
for i, sample in enumerate(SAMPLE_QUESTIONS):
    if sample_container.button(sample, key=f"sample-{i}", icon=":material/lightbulb:"):
        prompt = sample

# ---- 需求 6：多模态占位（上传图片 / PDF → base64 → image_base64）
with st.expander("多模态输入（上传图片或 PDF，占位功能）", expanded=False):
    uploaded = st.file_uploader("上传图片或PDF", type=["png", "jpg", "pdf"], key="mm_file")
    if uploaded is not None:
        raw = uploaded.getvalue()
        st.session_state.mm_base64 = base64.b64encode(raw).decode("ascii")
        st.session_state.mm_name = getattr(uploaded, "name", "upload")
    if st.session_state.mm_base64:
        size_kb = len(st.session_state.mm_base64) * 3 / 4 / 1024
        st.caption(f"已附加：`{st.session_state.mm_name}`（约 {size_kb:.0f} KB），"
                   f"将随下一次提问以 `image_base64` 字段发送。")
        if size_kb > LARGE_UPLOAD_KB:
            st.warning("附件较大，请求体随之变大；演示时建议用小图。", icon=":material/warning:")
        if st.button("移除附件", icon=":material/close:"):
            st.session_state.mm_base64 = None
            st.session_state.mm_name = None
            st.rerun()

typed = st.chat_input("例如：2024年各地区的销售额排名是怎样的？")
prompt = prompt or typed

# --------------------------------------------------------------------- 慢操作统一放最后
if prompt:
    ask_and_render(prompt)

# ---- 需求 4：澄清追问（仅在"最新一轮需要澄清"时出现，避免历史里的旧澄清重复干扰）
pending = st.session_state.pending_clarify
if pending:
    with st.container(border=True):
        st.warning(pending["clarification"])
        st.caption(f"原问题：{pending['question']}")
        supplement = st.text_input(
            "补充信息",
            key="clarify_extra",
            placeholder="例如：2024年1月，按地区拆分",
        )
        if st.button("提交补充", key="clarify_submit", icon=":material/send:"):
            combined = (f"{pending['question']}（补充说明：{supplement.strip()}）"
                        if supplement and supplement.strip() else pending["question"])
            if len(combined) > MAX_QUESTION_CHARS:
                st.caption(f"提示：拼接后超过 {MAX_QUESTION_CHARS} 字，已按上限截断。")
            st.session_state.pending_clarify = None
            ask_and_render(combined)
            st.rerun()

# ---- 需求 5：页面底部的"历史问答"（最近 5 轮）
st.divider()
st.subheader("历史问答")
history = st.session_state.history
if not history:
    st.caption("还没有问答记录 —— 点上面的示例问题试试。")
else:
    st.caption(f"仅保留最近 {MAX_HISTORY_ROUNDS} 轮，共 {len(history)} 轮")
    for i, item in enumerate(reversed(history), 1):
        route = item.get("route", "unknown")
        conf = item.get("confidence")
        conf_text = f"{conf:.2f}" if isinstance(conf, (int, float)) else "-"
        tail = "　（本轮为澄清反问）" if item.get("need_clarification") else ""
        with st.container(border=True):
            st.markdown(f"**Q{len(history) - i + 1}：{item['question']}**")
            st.caption(f"路由 {route}　·　置信度 {conf_text}{tail}")
            answer = (item.get("answer") or "").replace("\n", " ")
            st.markdown(answer[:200] + ("…" if len(answer) > 200 else ""))
