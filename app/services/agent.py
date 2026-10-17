"""Agent 编排层（A 维护）。

本轮修复（对照 data/eval/questions.jsonl 的 15 题验收）：
1. `trace.step(...)` 必须用 `with`：原先 `if debug: trace.step("debug_mode", {...})`
   只是**创建了一个从未进入的上下文管理器**，这一步永远不落痕（静默失效）。
2. 路由关键词纠偏：原列表里 "多少 / 员工" 这类通用词会把制度类问题误判成问数
   （"差旅费报销上限是多少""员工迟到怎么处理"），已改为"政策/制度词优先"策略。
3. 指标缺口径 → 澄清：只说"销售额是多少"这种没有任何时间/维度的提问，先反问口径，
   而不是给一个口径不明的数字。
4. 混合分支：`asyncio.gather` 加 `return_exceptions=True`，一个分支炸掉不再拖垮另一个；
   MOCK 模式下不再把整段 prompt 当答案回吐，改为模板拼接（含真实数字）。
5. 子模块要求澄清时，路由同步切到 clarify，前端才会显示澄清提示。

B/C 不需要改这个文件。
"""

import asyncio
import json
import re
import time
from functools import lru_cache
from typing import Any, Dict, List, Tuple

from app.core.config import settings
from app.core.logging_setup import get_logger
from app.services.llm import LLMError, chat_ex
from app.services.nl2sql import query as nl2sql_query
from app.services.rag import query as rag_query
from app.services.semantic import has_data_scope, load as load_semantics
from app.services.semantic_layer import resolve as resolve_semantics

logger = get_logger(__name__)

# ---- 关键词定义 ----
# 注意：不要放 "多少 / 几个 / 员工" 这类通用词，它们会把"制度里规定多少"误判成问数。
SQL_KEYWORDS = [
    "销售额", "销售数量", "销量", "销售员", "销售人", "业绩", "营收", "利润", "金额",
    "数量", "工资", "薪资", "冠军", "销冠", "统计", "排名", "排行", "最高", "最低",
    "平均", "合计", "总计", "占比", "同比", "环比", "各", "按",
    # 排序/极值类问法："最多/最少/前几"是明确的取数意图
    "最多", "最少", "前几", "最大", "最小",
    # 疑问代词：单独出现不足以判定问数（"报销负责人是谁"应走文档），
    # 只有与其他 SQL 关键词同时出现时才生效 —— 见 _WEAK_SQL_KEYWORDS。
    "是谁",
]
# 弱关键词：命中它们本身不构成"取数意图"，必须搭配其他 SQL 关键词才算。
_WEAK_SQL_KEYWORDS = {"是谁"}
RAG_KEYWORDS = [
    "文档", "知识", "制度", "规定", "规范", "手册", "流程", "标准", "政策", "要求",
    "报告", "方案", "内容", "说明", "解释", "总结", "介绍", "方法论", "经验",
    "怎么", "如何", "为什么", "pdf",
]
# 政策/制度类词：命中且没有具体数据范围时，优先走文档问答
POLICY_TERMS = [
    "制度", "规定", "规范", "手册", "流程", "标准", "政策", "要求", "报销", "差旅",
    "住宿", "年终奖", "奖金", "福利", "迟到", "考勤", "请假", "加班", "上限", "方法论", "经验",
]
CLARIFY_KEYWORDS = ["增长", "变化", "情况", "怎么样", "好不好", "表现", "趋势", "如何看"]
# 自带完整口径的指标（不需要额外的时间/维度就能算）
SELF_CONTAINED_METRICS = ["冠军", "销冠", "第一"]
# 指标词：用于判断"提了指标但没说范围"
METRIC_TERMS = [
    "销售额", "销售数量", "销量", "金额", "营收", "利润", "数量", "业绩", "工资", "薪资",
    "冠军", "销冠",          # 冠军/销冠是自带口径的指标，见 SELF_CONTAINED_METRICS
]
# 时间表达：正则 + 宽松提示词取**并集**。
# 只留正则会丢掉"全年/按月/月度"这类不含具体数字的表达（它们只有"年/月"两个字），
# 所以这里保留宽松提示词，再用正则补上 Q1~Q4、明年、下个月等写法。
_TIME_PATTERN = re.compile(
    r"\d{4}|\d{1,2}\s*月份?|去年|今年|明年|上年|上个月|本月|下个月|季度|[Qq][1-4]"
)
_TIME_HINTS = ("2024", "2025", "去年", "今年", "月", "季度", "年")

# ---- [P1 补充] 指标词表改为「内置词 + 语义层动态登记」 ----
# 背景（鲁棒性专项测试 #8）：只在 schema_description.json 里给「销售冠军」加一个口语别名
# "老大"，NL2SQL 能解析、**路由却解析不了** —— 因为路由用的是下面这两份写死的列表。
# 结果是"语义层认识、路由不认"，问题被当成文档问答丢给 RAG，回答"知识库里未找到"。
# 语义层既然是唯一事实来源，路由就必须读它，否则每加一个别名都得回来改代码。
@lru_cache(maxsize=1)
def _metric_terms() -> Tuple[str, ...]:
    """路由用的指标词表 = 内置 METRIC_TERMS + 语义层登记的指标名与别名。"""
    terms: List[str] = list(METRIC_TERMS)
    try:
        for metric in load_semantics().get("metrics") or []:
            for word in [metric.get("label"), *(metric.get("aliases") or [])]:
                if word and len(str(word)) >= 2:
                    terms.append(str(word))
    except Exception as exc:  # 语义层读不到就退回内置词表，绝不影响主流程
        logger.warning("读取语义层指标词失败，退回内置词表：%s", exc)

    seen, ordered = set(), []
    for term in terms:
        if term not in seen:
            seen.add(term)
            ordered.append(term)
    return tuple(ordered)


@lru_cache(maxsize=1)
def _self_contained_terms() -> Tuple[str, ...]:
    """自带完整口径的指标词（不需要额外的时间/维度就能算）。

    判据取自语义层本身，而不是再维护一份写死的 SELF_CONTAINED_METRICS：
    公式是一整条 SELECT 语句、或带 default_where 的指标，就说明它自带口径
    （例如「销售冠军」= `... WHERE status='已完成' ORDER BY SUM(amount) DESC LIMIT 1`）。
    """
    terms: List[str] = list(SELF_CONTAINED_METRICS)
    try:
        for metric in load_semantics().get("metrics") or []:
            formula = str(metric.get("formula") or "").strip().upper()
            if not (formula.startswith("SELECT") or metric.get("default_where")):
                continue
            for word in [metric.get("label"), *(metric.get("aliases") or [])]:
                if word and len(str(word)) >= 1:
                    terms.append(str(word))
    except Exception as exc:
        logger.warning("读取语义层自带口径指标失败：%s", exc)

    seen, ordered = set(), []
    for term in terms:
        if term not in seen:
            seen.add(term)
            ordered.append(term)
    return tuple(ordered)


def detect_route(question: str) -> Tuple[str, Dict[str, Any]]:
    """识别用户意图，返回 (路由, 识别依据)。纯规则，可单测。"""
    q = question.lower()
    # 前端拼接的“补充说明”是界面标签，不是用户要求说明文档。
    # 保留原问题和补充条件，只在路由判定中去掉这一包装。
    supplement = re.fullmatch(r"(.+)（补充说明：(.+)）", q, flags=re.DOTALL)
    if supplement:
        q = f"{supplement.group(1)} {supplement.group(2)}"
    matched_sql = [k for k in SQL_KEYWORDS if k in q]
    # 强 SQL 信号：排除"是谁"这类只有搭配别人才算数的疑问代词
    strong_sql = [k for k in matched_sql if k not in _WEAK_SQL_KEYWORDS]
    # “业绩怎么样”中的模糊口语不能单独构成文档问答意图。
    # 真正的“怎么处理”和用户明确提出的“说明/总结”仍保留。
    rag_signal_text = q.replace("怎么样", "")
    matched_rag = [k for k in RAG_KEYWORDS if k in rag_signal_text]
    matched_policy = [k for k in POLICY_TERMS if k in q]
    matched_clarify = [k for k in CLARIFY_KEYWORDS if k in q]
    matched_metric = [k for k in _metric_terms() if k in q]

    # 时间表达：正则 + 宽松提示词取并集（保留"年/月"是为了不丢"全年/按月/月度"这类写法）
    has_time = bool(_TIME_PATTERN.search(q)) or any(t in q for t in _TIME_HINTS)
    scope = has_data_scope(q)   # 有人名/地区/产品/枚举值/年份 → 说明给了具体数据范围

    # 1. 政策制度类问题优先：除非同时点名了具体数据范围（人名/地区/年份…）
    if matched_policy and not scope:
        return "rag", {"matched": matched_policy, "rule": "命中政策制度类词且无具体数据范围"}

    # 2. 模糊问题（业绩增长怎么样…）先澄清。
    #    例外：问题本身已带**明确取数信号**（命中 SQL 关键词，且时间/指标至少有一个）时，
    #    不要再拦成澄清 —— 这类问题路由到 sql/hybrid 后，下游（NL2SQL 的周期对比分支）
    #    还能给出更准确的追问，而不是在入口就被模糊化。
    strong_sql_signal = bool(strong_sql) and (has_time or bool(matched_metric))
    if matched_clarify and not (has_time and matched_metric) and not strong_sql_signal:
        return "clarify", {"matched": matched_clarify, "rule": "缺少时间或指标维度"}

    # 3. 提了指标却没有范围 → 澄清（例如"销售额是多少"没有口径）
    if matched_metric and not scope and not any(k in q for k in _self_contained_terms()):
        return "clarify", {"matched": matched_metric, "rule": "有指标但缺时间/维度口径"}

    # 4. 混合问题
    if strong_sql and matched_rag:
        return "hybrid", {"matched_sql": matched_sql, "matched_rag": matched_rag,
                          "rule": "同时命中 SQL 与 RAG 关键词"}

    # 5. 纯 SQL
    #    语义层动态登记出来的指标别名（如"老大"）**不在**内置 SQL_KEYWORDS 里，
    #    但既然命中了指标，就说明是取数意图 —— 所以 matched_metric 也算强信号。
    if strong_sql or matched_metric:
        return "sql", {
            "matched": matched_sql or matched_metric,
            "rule": "命中 SQL 关键词" if strong_sql else "命中语义层登记的指标",
        }

    # 6. 兜底走 RAG（文档问答）
    return "rag", {"matched": matched_rag, "rule": "命中 RAG 关键词或兜底"}


def _clarify_message(route_evidence: Dict[str, Any]) -> str:
    return (
        "为了给你准确的数字，需要先明确查询口径 —— 请补充："
        "① 时间范围（例如 2024年1月，或某个月份/季度）；"
        "② 指标（销售额 / 销售数量 / 销售冠军）；"
        "③ 拆分维度（按地区 / 按产品 / 按销售员）。"
    )


def _failed_branch(name: str, exc: Exception) -> Dict[str, Any]:
    logger.warning("%s 分支失败: %s", name, exc)
    return {
        "answer": f"{name} 环节未成功（{type(exc).__name__}），其余环节结果仍可参考，详见推理链路。",
        "error": f"{name}: {type(exc).__name__}: {exc}",
        "confidence": 0.0,
    }


def _as_clarify_if_needed(route: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """子模块要求澄清时，路由同步切到 clarify（前端据此显示澄清提示）。"""
    if payload.get("need_clarification"):
        return {**payload, "route": "clarify"}
    return {**payload, "route": route}


# =====================================================================
# 证据校验（程序化，不依赖 LLM）
#   目的：回答给出之后，用代码再问一遍"这句话有证据吗"。
#   - SQL：有没有生成 SQL、结果是不是空的、答案里的数字有没有数据支撑
#   - RAG：有没有召回片段/引用、引用编号是否越界、答案里的数字有没有出处
#   结论写进 trace 的 evidence_check 步骤（status 为 ok/warning），
#   严重缺失时给回答加一句降级提示并压低置信度 —— **不改路由、不改原文**。
# =====================================================================
_NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
# 回答本身已经承认"查不到/失败"时，不再二次叠加提示（否则同一件事被说两遍）
_HONEST_PATTERNS = ("未找到", "没有找到", "没有覆盖", "无数据", "未成功", "失败", "无法")
_SQL_HIGH_ISSUES = ("nl2sql_error", "sql_execution_error", "empty_result", "zero_rows")
_RAG_HIGH_ISSUES = ("no_retrieved_docs",)


def _numbers_in(text: Any, min_digits: int = 2) -> set:
    """抽出文本里的数字（去掉千分位）。位数下限用于过滤"1 个""3 类"这类噪音。"""
    found = set()
    for raw in _NUMBER_RE.findall(str(text or "")):
        clean = raw.replace(",", "")
        if len(clean.replace(".", "")) >= min_digits:
            found.add(clean)
    return found


def _cell_text(value: Any) -> str:
    """单元格转数字文本（避免 float 3680000.0 被当成 '36800000' 这种坑）。"""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else str(value)
    return str(value)


def _sql_issues(payload: Dict[str, Any]) -> List[str]:
    issues: List[str] = []
    result = payload.get("sql_result") or {}
    rows = result.get("rows") or []
    if payload.get("error"):
        issues.append(f"nl2sql_error: {str(payload['error'])[:120]}")
    if not payload.get("sql"):
        issues.append("no_sql_generated")
    if result.get("error"):
        issues.append(f"sql_execution_error: {str(result['error'])[:120]}")
    if not rows:
        issues.append("empty_result")
    elif (result.get("row_count") or 0) == 0:
        issues.append("zero_rows")

    # 答案里的数字要有数据支撑。只要求"至少有一个对得上"：
    # 合计、环比增长率这类派生值不会出现在原始单元格里，逐个核对会大面积误报。
    answer_numbers = _numbers_in(payload.get("answer"))
    if answer_numbers and rows:
        evidence_numbers = _numbers_in(
            " ".join(_cell_text(cell) for row in rows for cell in row)
        )
        if not (answer_numbers & evidence_numbers):
            issues.append("answer_numbers_not_in_result")
    return issues


def _rag_issues(payload: Dict[str, Any]) -> List[str]:
    issues: List[str] = []
    docs = payload.get("retrieved_docs") or []
    citations = payload.get("citations") or []
    answer = str(payload.get("answer") or "")

    if not docs:
        issues.append("no_retrieved_docs")
    if not citations:
        issues.append("no_citations")

    # 答案里的引用编号必须能在 citations 里找到
    used_ids = {int(n) for n in re.findall(r"\[(\d+)\]", answer)}
    if used_ids and citations and max(used_ids) > len(citations):
        issues.append(f"citation_index_out_of_range({max(used_ids)}>{len(citations)})")

    # 答案里的数字要能在引用原文/召回片段里找到出处
    answer_numbers = _numbers_in(answer)
    if answer_numbers and (citations or docs):
        evidence = " ".join(str(c.get("quote") or "") for c in citations)
        evidence += " " + " ".join(str(d.get("content") or "") for d in docs)
        if not (answer_numbers & _numbers_in(evidence)):
            issues.append("answer_numbers_not_in_evidence")
    return issues


def _severity(issues: List[str], high_issues: tuple) -> str:
    """按问题前缀判断严重度：high = 根本没拿到证据；low = 拿到证据但有瑕疵。"""
    for issue in issues:
        head = issue.split(":")[0].split("(")[0]
        if head in high_issues:
            return "high"
    return "low" if issues else "none"


def _evidence_check(trace, scope: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """对一路结果做程序化证据校验，并把结论写进 trace（tool="evidence_check"）。

    返回：{ok, severity, issues, evidence_status, applicable, scope}
    其中 `evidence_status` 会一并出现在返回 JSON 的 steps[].output 里。
    """
    applicable = not payload.get("need_clarification")
    if not applicable:
        # 澄清反问本来就不是"给证据"的场景，标成 not_applicable 而不是报 warning
        issues: List[str] = []
        severity = "none"
    elif scope == "sql":
        issues = _sql_issues(payload)
        severity = _severity(issues, _SQL_HIGH_ISSUES)
    elif scope == "rag":
        issues = _rag_issues(payload)
        severity = _severity(issues, _RAG_HIGH_ISSUES)
    else:  # hybrid：两路合并看
        issues = [f"sql:{i}" for i in _sql_issues(payload)]
        issues += [f"rag:{i}" for i in _rag_issues(payload)]
        severity = _severity(issues, _SQL_HIGH_ISSUES + _RAG_HIGH_ISSUES)

    check = {
        "scope": scope,
        "applicable": applicable,
        "ok": not issues,
        "severity": severity,
        "issues": issues,
        "evidence_status": (
            "not_applicable" if not applicable
            else "ok" if not issues
            else "insufficient" if severity == "high" else "warning"
        ),
    }
    with trace.step("evidence_check", {"scope": scope}) as step:
        if issues:
            step["status"] = "warning"        # ok / error 之外的第三种状态
        step["output"] = check
    return check


def _apply_evidence_downgrade(payload: Dict[str, Any], check: Dict[str, Any]) -> Dict[str, Any]:
    """证据严重缺失时降级：给回答补一句提示 + 压低置信度（不删原文、不改路由）。"""
    if check.get("severity") != "high":
        return payload
    answer = str(payload.get("answer") or "")
    if any(word in answer for word in _HONEST_PATTERNS):
        return payload                        # 回答已经承认查不到，不必再叠一句
    reason = "；".join(check.get("issues") or [])[:160]
    note = (f"\n\n（⚠️ 证据校验未通过：本次回答缺少{'数据' if check.get('scope') == 'sql' else '文档'}支撑，"
            f"请核实后再使用。原因：{reason}）")
    return {
        **payload,
        "answer": answer + note,
        "confidence": min(float(payload.get("confidence") or 0.0), 0.3),
    }


def _combine_checks(*checks: Dict[str, Any]) -> Dict[str, Any]:
    """多路校验结论合并（mixed 场景：只有所有路都缺证据才算 high）。"""
    issues = [f"{c.get('scope')}:{i}" for c in checks for i in c.get("issues") or []]
    all_high = all(c.get("severity") == "high" for c in checks) if checks else False
    severity = "high" if all_high else ("low" if issues else "none")
    return {
        "ok": not issues,
        "severity": severity,
        "issues": issues,
        "evidence_status": "ok" if not issues else "insufficient" if severity == "high" else "warning",
    }


async def run_agent(
    question: str,
    session_id: str,
    trace,
    top_k: int = 5,
    debug: bool = False,
    image_base64: str | None = None,
):
    """主控 Agent：理解问题 -> 规划任务 -> 调用工具 -> 输出结果"""
    kwargs: Dict[str, Any] = {}
    if top_k:
        kwargs["top_k"] = top_k

    if debug:
        # 注意：必须用 with，否则这一步永远不会被记录
        with trace.step("debug_mode", {"session_id": session_id}) as step:
            step["output"] = "debug 模式已开启（trace 中保留更详细的信息）"

        # 多模态占位：收到图片时插入 mm_parse 步骤（后续可替换为真实 OCR/视觉模型）
    if image_base64:
        with trace.step("mm_parse", {"has_image": True, "size_kb": len(image_base64) * 3 // 4 // 1024}) as step:
            # 这里只是占位，真实实现应调用 OCR 或视觉模型
            step["output"] = "已接收图片，当前为占位解析：未提取文字。后续可接入 PaddleOCR 或视觉大模型。"

    # 1. 意图路由
    with trace.step("intent", {"question": question}) as step:
        route, evidence = detect_route(question)
        step["output"] = {"route": route, "evidence": evidence}

    # 1.5 语义解析：口语词 -> 标准指标 / 字段 / 时间范围
    # 只做"记录与解释"，不改变路由结果；**解析失败也不中断主流程**，只记空值。
    with trace.step("semantic_resolve", {"question": question}) as step:
        try:
            step["output"] = resolve_semantics(question)
        except Exception as e:  # pragma: no cover - 语义层异常不该影响问答
            logger.warning("语义解析失败（不影响主流程）: %s", e)
            step["output"] = {
                "matched_metric": None,
                "matched_alias": None,
                "time_range": None,
                "error": f"{type(e).__name__}: {e}",
            }

    # 2. 澄清分支
    if route == "clarify":
        with trace.step("clarify", {"question": question}) as step:
            clarify_msg = _clarify_message(evidence)
            step["output"] = clarify_msg
        return {
            "answer": clarify_msg,
            "route": "clarify",
            "need_clarification": True,
            "clarification_question": clarify_msg,
            "confidence": 0.3,
        }

    # 3. 纯 SQL 分支（单分支兜底：B 的模块炸掉不影响链路与前端渲染）
    if route == "sql":
        try:
            result = await nl2sql_query(question, trace, **kwargs)
        except Exception as e:  # pragma: no cover - 契约要求子模块不抛，这里再兜一层
            result = _failed_branch("NL2SQL", e)
        # 证据校验：结果为空 / 执行出错 / 答案数字没有数据支撑 → warning + 降级提示
        result = _apply_evidence_downgrade(result, _evidence_check(trace, "sql", result))
        return _as_clarify_if_needed("sql", result)

    # 4. 纯 RAG 分支
    if route == "rag":
        try:
            result = await rag_query(question, trace, **kwargs)
        except Exception as e:  # pragma: no cover
            result = _failed_branch("RAG", e)
        # 证据校验：没有召回片段 / 引用编号越界 / 答案数字没有出处 → warning + 降级提示
        result = _apply_evidence_downgrade(result, _evidence_check(trace, "rag", result))
        return _as_clarify_if_needed("rag", result)

    # 5. 混合分支（并行调用 SQL 与 RAG，降低耗时）
    started = time.time()
    sql_result, rag_result = await asyncio.gather(
        nl2sql_query(question, trace, **kwargs),
        rag_query(question, trace, **kwargs),
        return_exceptions=True,   # 关键：一个分支失败不影响另一个
    )
    parallel_wall_ms = int((time.time() - started) * 1000)

    sql_payload: Dict[str, Any] = {}
    rag_payload: Dict[str, Any] = {}
    errors: List[str] = []
    if isinstance(sql_result, Exception):
        errors.append(f"nl2sql: {type(sql_result).__name__}: {sql_result}")
    else:
        sql_payload = sql_result or {}
    if isinstance(rag_result, Exception):
        errors.append(f"rag: {type(rag_result).__name__}: {rag_result}")
    else:
        rag_payload = rag_result or {}

    # 任一方要求澄清 → 整体走澄清，避免拿半个口径硬答
    if sql_payload.get("need_clarification"):
        return await run_agent_clarify(sql_payload, trace)

    # 融合之前：对两路结果**各自**做证据校验（各留一条 evidence_check 步骤）
    sql_check = _evidence_check(trace, "sql", sql_payload)
    rag_check = _evidence_check(trace, "rag", rag_payload)
    combined_check = _combine_checks(sql_check, rag_check)

    merged: Dict[str, Any] = {
        "sql": sql_payload.get("sql"),
        "sql_result": sql_payload.get("sql_result"),
        "schema_used": sql_payload.get("schema_used"),
        "rewritten_question": sql_payload.get("rewritten_question") or question,
        "retrieved_docs": rag_payload.get("retrieved_docs"),
        "citations": rag_payload.get("citations"),
        "retrieval": rag_payload.get("retrieval"),
        "need_clarification": False,
        "clarification_question": None,
    }

    # 融合（LLM 做最终总结）
    with trace.step("fusion", {
        "question": question,
        "parallel": ["nl2sql", "rag"],
        "parallel_wall_ms": parallel_wall_ms,
        "branch_errors": errors,
        # 把两路证据校验的合并结论摆在这里：一眼看出"融合时手里到底有没有证据"
        "evidence_status": combined_check["evidence_status"],
        "evidence_issues": combined_check["issues"],
    }) as step:
        answer, confidence, fusion_error = await _fuse(question, sql_payload, rag_payload, debug)
        step["output"] = answer[:200]

    merged["answer"] = answer
    merged["confidence"] = confidence
    merged["error"] = "; ".join(errors) or fusion_error
    # 两路都缺证据时降级提示（只有一路缺，另一路还能撑住，不打扰用户）
    merged = _apply_evidence_downgrade(merged, combined_check)
    return {**merged, "route": "hybrid"}


async def run_agent_clarify(payload: Dict[str, Any], trace) -> Dict[str, Any]:
    msg = payload.get("clarification_question") or _clarify_message({})
    with trace.step("clarify", {"source": "nl2sql"}) as step:
        step["output"] = msg
    return {
        "answer": "需要先明确查询口径。",
        "route": "clarify",
        "sql": None,
        "sql_result": None,
        "need_clarification": True,
        "clarification_question": msg,
        "confidence": 0.3,
    }


def _compact_sql(sql_payload: Dict[str, Any], max_rows: int = 10) -> str:
    """只把结构化摘要给模型，不把整个 dict 塞进 prompt（省 token，也避免 mock 回吐整段）。"""
    result = sql_payload.get("sql_result") or {}
    return json.dumps({
        "sql": sql_payload.get("sql"),
        "columns": result.get("columns"),
        "row_count": result.get("row_count"),
        "rows": (result.get("rows") or [])[:max_rows],
        "error": result.get("error"),
    }, ensure_ascii=False)


def _compact_docs(rag_payload: Dict[str, Any], max_docs: int = 3) -> str:
    docs = (rag_payload.get("retrieved_docs") or [])[:max_docs]
    return json.dumps([
        {"id": i + 1, "title": d.get("title"), "page": d.get("page"),
         "score": d.get("score"), "content": (d.get("content") or "")[:200]}
        for i, d in enumerate(docs)
    ], ensure_ascii=False)


def _template_merge(sql_payload: Dict[str, Any], rag_payload: Dict[str, Any]) -> str:
    parts = []
    if sql_payload.get("answer"):
        parts.append(f"【数据查询结果】{sql_payload['answer']}")
    if rag_payload.get("answer"):
        parts.append(f"【知识库依据】{rag_payload['answer']}")
    return "\n\n".join(parts) or "没有获得可用于回答的结果。"


async def _fuse(question: str, sql_payload: Dict[str, Any], rag_payload: Dict[str, Any],
                debug: bool) -> Tuple[str, float, str | None]:
    """融合两个来源。LLM 不可用（含 MOCK）时降级为模板拼接，保证演示里仍有真实数字。"""
    if settings.is_mock_llm:
        return _template_merge(sql_payload, rag_payload), 0.5, None

    prompt = f"""请根据以下两份信息，回答用户问题。

用户问题：{question}

数据库查询结果（结构化）：
- 答案：{sql_payload.get('answer', '无')}
- SQL：{sql_payload.get('sql', '无')}
- 明细：{_compact_sql(sql_payload)}

文档检索结果（非结构化）：
- 答案：{rag_payload.get('answer', '无')}
- 引用文档：{_compact_docs(rag_payload)}

请融合以上信息，给出一个准确、完整、可解释的最终答案。要求：
1. 优先使用数据库的数字结果，不要改动数字
2. 涉及方法论、规定时引用文档内容并标注 [编号]
3. 两部分冲突时明确指出冲突
4. 答案简洁明了"""
    messages = [
        {"role": "system", "content": "你是一个严谨的数据智能体，负责融合结构化数据和非结构化知识回答用户问题。"},
        {"role": "user", "content": prompt},
    ]
    try:
        result = await chat_ex(messages, temperature=0.2)
        confidence = round(min(0.95, (sql_payload.get("confidence") or 0.6) + 0.05), 2)
        return result.text, confidence, None
    except LLMError as e:
        logger.warning("融合阶段 LLM 不可用，降级为模板拼接: %s", e)
        return _template_merge(sql_payload, rag_payload), 0.4, f"fusion: {e}"
