import asyncio
from app.services.llm import chat
from app.services.nl2sql import query as nl2sql_query
from app.services.rag import query as rag_query

# ---- 关键词定义 ----
SQL_KEYWORDS = [
    "数据库", "销售", "金额", "订单", "员工", "客户", "业绩", "营收", "利润",
    "多少", "统计", "排名", "最高", "最低", "平均", "同比", "环比", "占比",
    "趋势", "几个", "销售量", "销售额", "销冠", "冠军", "工资", "薪资", "月份"
]
RAG_KEYWORDS = [
    "文档", "知识", "制度", "报告", "pdf", "方法论", "流程", "规定", "方案",
    "解释", "说明", "总结", "介绍", "内容", "怎么", "如何", "为什么", "经验"
]
CLARIFY_KEYWORDS = [
    "增长", "变化", "情况", "怎么样", "好不好", "表现", "业绩怎么样"
]

def detect_route(question: str) -> tuple[str, dict]:
    """识别用户意图，返回 (路由, 识别依据)"""
    q = question.lower()
    matched_sql = [k for k in SQL_KEYWORDS if k in q]
    matched_rag = [k for k in RAG_KEYWORDS if k in q]
    matched_clarify = [k for k in CLARIFY_KEYWORDS if k in q]

    # 1. 检查是否需要澄清（模糊问题优先）
    if matched_clarify:
        # 如果问题没有指明具体时间、指标，先追问
        has_time = any(t in q for t in ["2024", "2025", "去年", "今年", "上月", "本月", "季度"])
        has_metric = any(m in q for m in ["销售额", "利润", "营收", "数量", "工资"])
        if not has_time or not has_metric:
            return "clarify", {"matched": matched_clarify, "rule": "缺少时间或指标维度"}

    # 2. 混合问题
    if matched_sql and matched_rag:
        return "hybrid", {"matched_sql": matched_sql, "matched_rag": matched_rag, "rule": "同时命中SQL和RAG关键词"}

    # 3. 纯 SQL
    if matched_sql:
        return "sql", {"matched": matched_sql, "rule": "命中SQL关键词"}

    # 4. 纯 RAG（兜底走RAG）
    return "rag", {"matched": matched_rag, "rule": "命中RAG关键词或兜底"}


async def run_agent(question: str, session_id: str, trace):
    """主控 Agent：理解问题 -> 规划任务 -> 调用工具 -> 输出结果"""
    
    # 1. 意图路由
    with trace.step("intent", {"question": question}) as step:
        route, evidence = detect_route(question)
        step["output"] = {"route": route, "evidence": evidence}
    
    # 2. 澄清分支
    if route == "clarify":
        with trace.step("clarify", {"question": question}) as step:
            clarify_msg = "您的提问缺少关键信息，请问您想查询哪个时间段、哪项指标的业绩呢？（例如：2024年1月的销售额）"
            step["output"] = clarify_msg
        return {
            "answer": clarify_msg,
            "route": "clarify",
            "need_clarification": True,
            "clarification_question": clarify_msg
        }

    # 3. 纯 SQL 分支
    if route == "sql":
        result = await nl2sql_query(question, trace)
        return {**result, "route": "sql"}

    # 4. 纯 RAG 分支
    if route == "rag":
        result = await rag_query(question, trace)
        return {**result, "route": "rag"}

    # 5. 混合分支（并行调用 SQL 和 RAG，降低耗时）
    if route == "hybrid":
        with trace.step("hybrid_parallel", {"question": question}) as step:
            # 使用 asyncio.gather 并行执行两个工具调用
            sql_task = nl2sql_query(question, trace)
            rag_task = rag_query(question, trace)
            sql_result, rag_result = await asyncio.gather(sql_task, rag_task)
            step["output"] = {"sql_ok": True, "rag_ok": True}

        # 融合结果（这里让LLM做最终总结）
        with trace.step("fusion", {"question": question}) as step:
            prompt = f"""请根据以下两份信息，回答用户问题。

用户问题：{question}

数据库查询结果（结构化）：
- 答案：{sql_result.get('answer', '无')}
- SQL：{sql_result.get('sql', '无')}

文档检索结果（非结构化）：
- 答案：{rag_result.get('answer', '无')}
- 引用文档：{rag_result.get('retrieved_docs', [])}

请融合以上信息，给出一个准确、完整、可解释的最终答案。要求：
1. 优先使用数据库的数字结果
2. 如果涉及方法论、规定等，引用文档内容
3. 答案要简洁明了"""
            final_answer = await chat([
                {"role": "system", "content": "你是一个严谨的数据智能体，负责融合结构化数据和非结构化知识回答用户问题。"},
                {"role": "user", "content": prompt}
            ])
            step["output"] = final_answer[:200]  # trace 里只存前200字，避免过长

        return {
            "answer": final_answer,
            "route": "hybrid",
            "sql": sql_result.get("sql"),
            "sql_result": sql_result.get("sql_result"),
            "schema_used": sql_result.get("schema_used"),
            "retrieved_docs": rag_result.get("retrieved_docs"),
            "citations": rag_result.get("citations"),
            "confidence": 0.85
        }

    # 兜底
    return {
        "answer": "抱歉，我无法理解您的问题。",
        "route": "unknown",
        "error": "Unknown route"
    }