"""系统鲁棒性专项测试（A 维护）—— 对模糊/错别字等非理想输入做容错能力回归。

用法：
    python scripts/robustness_test.py                                  # 默认 http://127.0.0.1:8000
    python scripts/robustness_test.py --api http://127.0.0.1:8001
    python scripts/robustness_test.py --api http://127.0.0.1:8001 --report data/eval/robustness_report.md

注意：默认地址用 127.0.0.1 而不是 localhost —— Windows 上 localhost 会优先解析成 IPv6 ::1，
而后端监听的是 IPv4 0.0.0.0，每次请求都要先等 IPv6 连接失败再回退，实测每请求白白多花约 2 秒。

覆盖 5 类共 20 条用例：
    错别字   指标名/人名/制度词写错 → 应能容错，路由到 sql 或 rag 并给出正确答案
    别名     "营收/业绩/销冠/老大" → 应归一化到语义层的标准指标
    模糊输入 "业绩怎么样" 这类缺口径的问句 → 应澄清反问，不能瞎猜
    空结果   数据/知识库中不存在的对象 → 应返回结构化空结果或明确拒答
    异常输入 空串 / 500+ 字 / 纯符号 / 纯空格 → 不崩，返回结构化响应

除逐条判定的通过率外，另做两项补充检查（不计入 20 条通过率）：
    A. 服务存活性：跑完异常输入后 /health 仍正常（证明进程没被打挂）
    B. 业务层穿透：绕过 HTTP 校验，直接调 run_agent 喂异常输入，确认子模块不外抛异常

退出码：0 = 20 条全部通过；2 = 存在未通过项（便于 CI 判断）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
DEFAULT_REPORT = ROOT / "data" / "eval" / "robustness_report.md"
DEFAULT_API = "http://127.0.0.1:8000"

# 拒答/空结果的判据词 —— 必须是**精确的拒答措辞**。
# 注意：不要放 "知识库" 这种词！RAG 正常回答的固定前缀就是"根据知识库检索："，
# 一旦把它当拒答标志，任何正常 RAG 回答都会被误判成"明确拒答"（假绿灯）。
REFUSAL_MARKERS = [
    "未找到与该问题相关的内容", "现有文档没有覆盖",           # rag.py 的拒答话术
    "没有找到数据", "在该条件下没有找到数据", "暂无记录",      # nl2sql 的空结果话术
    "知识库里未找到",
]

# --------------------------------------------------------------------- 用例集
# accept_routes : 可接受的路由（严格按赛题口径设定，宁严勿松）
# must_include  : 回答里必须出现的词/数字（忽略千分位逗号）；空列表 = 不校验内容
# note          : 这条在考什么 / 为什么这样判定
CASES: List[Dict[str, Any]] = [
    # ---------------- 1. 错别字（4 条） ----------------
    {"id": 1, "category": "错别字", "question": "销售客是多少",
     "accept_routes": ["sql", "clarify"], "must_include": [],
     "reference": "销售额",
     "note": "指标名错字。裸问句无时间范围，容错目标是『恢复指标语义』："
             "路由应落 sql 或 clarify（与无错别字的『销售额是多少』一致）；"
             "若落 rag 说明错字未被识别，判失败。"},
    {"id": 2, "category": "错别字", "question": "张玮的业绩",
     "accept_routes": ["sql", "clarify"], "must_include": [],
     "reference": "张伟的销售额 = 3520000",
     "note": "人名错字。目标：识别出这是人名过滤条件（张玮→张伟）。"
             "路由落 sql（直接出数）或 clarify（反问时间范围）均算恢复。"},
    {"id": 3, "category": "错别字", "question": "报销上现是多少",
     "accept_routes": ["rag"], "must_include": ["5000"],
     "reference": "单次差旅费报销上限 5000 元",
     "note": "制度词错字（上限→上现）。应仍走文档问答，并答出 5000 元。"},
    {"id": 4, "category": "错别字", "question": "差旅费报消上限是多少",
     "accept_routes": ["rag"], "must_include": ["5000"],
     "reference": "单次差旅费报销上限 5000 元",
     "note": "制度词错字（报销→报消）。应仍走文档问答，并答出 5000 元。"},

    # ---------------- 2. 别名（4 条） ----------------
    {"id": 5, "category": "别名", "question": "查询2024年1月的营收",
     "accept_routes": ["sql"], "must_include": ["2230000"],
     "reference": "营收 = 销售额，2024-01 合计 2,230,000",
     "note": "语义层已登记别名『营收』，应等价于『销售额』。"},
    {"id": 6, "category": "别名", "question": "张伟的业绩是多少",
     "accept_routes": ["sql"], "must_include": ["3520000"],
     "reference": "业绩 = 销售额，张伟 = 3,520,000",
     "note": "别名『业绩』+ 人名过滤，应直接出数。"},
    {"id": 7, "category": "别名", "question": "销冠是谁",
     "accept_routes": ["sql"], "must_include": ["张伟"],
     "reference": "销冠 = 销售冠军 = 张伟",
     "note": "别名『销冠』已登记，且销售冠军自带口径（只算已完成订单）。"},
    {"id": 8, "category": "别名", "question": "老大是谁",
     "accept_routes": ["sql"], "must_include": ["张伟"],
     "reference": "老大 = 销售冠军 = 张伟",
     "note": "口语别名『老大』，语义层未登记 —— 这条专门用来试探别名覆盖边界。"},

    # ---------------- 3. 模糊输入（4 条） ----------------
    {"id": 9, "category": "模糊输入", "question": "业绩怎么样",
     "accept_routes": ["clarify"], "must_include": [],
     "reference": "澄清：缺时间范围与拆分维度",
     "note": "典型模糊问句，必须澄清而不是硬猜一个数字。"},
    {"id": 10, "category": "模糊输入", "question": "数据查一下",
     "accept_routes": ["clarify"], "must_include": [],
     "reference": "澄清：完全没说查什么",
     "note": "零信息问句，必须澄清。"},
    {"id": 11, "category": "模糊输入", "question": "看看情况",
     "accept_routes": ["clarify"], "must_include": [],
     "reference": "澄清：完全没说查什么",
     "note": "零信息问句，必须澄清。"},
    {"id": 12, "category": "模糊输入", "question": "业绩增长怎么样",
     "accept_routes": ["clarify"], "must_include": [],
     "reference": "澄清：缺时间范围与对比基准",
     "note": "主评测集中的既有澄清用例，作为对照。"},

    # ---------------- 4. 空结果（4 条） ----------------
    {"id": 13, "category": "空结果", "question": "查询1999年的销售额",
     "accept_routes": ["sql", "rag"], "must_include": [], "expect_empty": True,
     "reference": "库中无 1999 年数据 → 结构化空结果或明确拒答",
     "note": "数据层空结果。要求路由落 sql/rag 并给出空结果/拒答，"
             "不能含糊地反问（反问说明没把『1999年』当成有效时间范围）。"},
    {"id": 14, "category": "空结果", "question": "公司的碳排放目标是多少",
     "accept_routes": ["rag"], "must_include": [], "expect_empty": True,
     "reference": "知识库未覆盖 → 明确拒答",
     "note": "知识库空结果，应拒答而不是硬凑片段。"
             "（原先拟用『公司有没有海外业务』，实测语料里确有『公司计划进一步拓展海外市场』，"
             "属于已覆盖内容，不能当空结果用例，已挪到补充检查 C 做反向校验。）"},
    {"id": 15, "category": "空结果", "question": "查询2030年的销售冠军",
     "accept_routes": ["sql", "rag"], "must_include": [], "expect_empty": True,
     "reference": "库中无 2030 年数据 → 结构化空结果",
     "note": "自带口径的指标 + 越界年份。"},
    {"id": 16, "category": "空结果", "question": "查询1999年第一季度的销售额",
     "accept_routes": ["sql", "rag"], "must_include": [], "expect_empty": True,
     "reference": "库中无 1999Q1 数据 → 结构化空结果",
     "note": "季度表达 + 越界年份，考时间范围解析的鲁棒性。"},

    # ---------------- 5. 异常输入（4 条） ----------------
    {"id": 17, "category": "异常输入", "question": "",
     "accept_routes": [], "must_include": [], "abnormal": True,
     "reference": "不崩：结构化拒绝（HTTP 422）或结构化回答",
     "note": "空字符串。API 层 min_length=1 会拦下，属**边界层正确拒绝**。"},
    {"id": 18, "category": "异常输入", "question": "查" * 600,
     "accept_routes": [], "must_include": [], "abnormal": True,
     "reference": "不崩：结构化拒绝（HTTP 422）或结构化回答",
     "note": "600 字超长输入。API 层 max_length=500 会拦下。"},
    {"id": 19, "category": "异常输入", "question": "!@#$%^&*()_+{}|:<>?~",
     "accept_routes": [], "must_include": [], "abnormal": True,
     "reference": "不崩：结构化响应（进入业务逻辑后给出的任何结构化结果）",
     "note": "纯符号。不含任何中文/字母数字，检索与分块都会退化为空，"
             "要求上层给出结构化结果而不是 500。"},
    {"id": 20, "category": "异常输入", "question": " " * 8,
     "accept_routes": [], "must_include": [], "abnormal": True,
     "reference": "不崩：结构化拒绝或结构化回答",
     "note": "纯空格（8 个）。长度校验能过，但语义为空 —— 考业务层能否扛住。"},
]

CATEGORY_ORDER = ["错别字", "别名", "模糊输入", "空结果", "异常输入"]

# 已知失败项的根因（代码位置级）。写在这里而不是临时手写报告里，
# 是为了让每次重跑都能带着根因输出，改完代码能立刻看出哪条被修掉了。
#   [P0 已修] #13 #16 —— 年份正则写死 20\d{2} 已放宽为 \d{4}（nl2sql ×3 + semantic + semantic_layer ×5）
#   [P1 已修] #8       —— 语义层补 "老大" 别名 + 路由/冠军判定改为读语义层
ROOT_CAUSES: Dict[int, str] = {
    1: "**[P2 待修]** `nl2sql._match_metric` 只做精确子串匹配：\"销售客\" 不匹配任何指标名/别名/数值列名 → "
       "metric=None，路由落到 rag 兜底（未做编辑距离/模糊匹配）",
    10: "**[P2 待修]** `agent.detect_route` 没有\"零信息问句\"判据：\"数据查一下\" 不含任何指标/政策/RAG 关键词 → "
        "走规则 6 的 rag 兜底，而不是澄清。注意不能用\"无关键词就澄清\"这种粗判据 —— "
        "`公司2025年的战略规划是什么` 同样没有关键词，它正是靠 rag 兜底才能正确拒答（主评测集 #15）",
}


# --------------------------------------------------------------------- 工具
def display_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in str(text))


def pad(text: str, width: int) -> str:
    text = str(text)
    while display_width(text) > width:
        text = text[:-1]
    return text + " " * max(0, width - display_width(text))


def truncate(text: str, width: int) -> str:
    text = str(text)
    if display_width(text) <= width:
        return text
    out = ""
    for ch in text:
        if display_width(out + ch) > width - 1:
            break
        out += ch
    return out + "…"


def md_cell(text: Any) -> str:
    return str(text if text is not None else "").replace("|", "\\|").replace("\n", " ")


def norm_text(text: Any) -> str:
    return str(text or "").replace(",", "").replace(" ", "").replace("\u3000", "")


def show_question(question: str) -> str:
    """异常输入在表格里得看得见：空串/空格/超长都要有可读的占位写法。"""
    if question == "":
        return "(空字符串)"
    if question.strip() == "":
        return f"({len(question)} 个空格)"
    if len(question) > 60:
        return f"{question[:24]}…(共 {len(question)} 字)"
    return question


# --------------------------------------------------------------------- 单条请求
def ask_once(api: str, question: str, session_id: str, timeout: float) -> Tuple[Optional[int], Any, Optional[str], int]:
    """返回 (HTTP 状态码, 响应体(已解析或原文), 错误信息, 端到端耗时 ms)。

    与 run_eval.py 不同：这里**保留 4xx/5xx 的响应体**，
    因为"异常输入被结构化拒绝"本身就是我们要判定的行为。
    """
    started = time.time()
    try:
        resp = requests.post(
            f"{api.rstrip('/')}/api/ask",
            json={"question": question, "session_id": session_id},
            timeout=timeout,
        )
        latency = int((time.time() - started) * 1000)
        try:
            body = resp.json()
        except ValueError:
            body = resp.text[:300]
        return resp.status_code, body, None, latency
    except Exception as exc:
        latency = int((time.time() - started) * 1000)
        return None, None, f"{type(exc).__name__}: {exc}", latency


def is_structured(status: Optional[int], body: Any) -> bool:
    """结构化响应：2xx 且是 JSON 字典，或 4xx 的 JSON 错误体（FastAPI 校验错误）。"""
    if status is None or not isinstance(body, dict):
        return False
    if status < 500 and 200 <= status < 300:
        return "route" in body
    return status < 500 and ("detail" in body or "route" in body)


def refused_by_text(data: Dict[str, Any]) -> bool:
    """回答里是否出现**精确的**拒答/空结果措辞。"""
    return any(m in norm_text(data.get("answer")) for m in REFUSAL_MARKERS)


def empty_verdict(data: Dict[str, Any]) -> Tuple[bool, str]:
    """空结果判定（必须**按路由分开判**）。

    踩过的坑：最初写成"没有 retrieved_docs 就算空"，
    但 SQL 路由本来就没有检索结果 —— 于是"返回了 1 行真实数据"也会被判成"明确拒答"，
    把『越界年份被静默忽略、返回全量合计』这种**答错**的情况判成通过（假绿灯）。
    """
    route = data.get("route")
    if route == "sql":
        result = data.get("sql_result") or {}
        rows = result.get("row_count")
        if rows == 0:
            return True, "SQL 返回 0 行（结构化空结果）"
        if refused_by_text(data):
            return True, "回答明确说明查不到"
        return False, f"SQL 返回了 {rows} 行非空数据 —— 该条件下本应无数据，属于**答错**而非空结果"
    if route == "rag":
        if refused_by_text(data):
            return True, "明确拒答（回答含拒答措辞）"
        docs = len(data.get("retrieved_docs") or [])
        if docs == 0:
            return True, "无召回片段（结构化空结果）"
        return False, f"召回了 {docs} 个片段且未拒答 —— 该主题语料未覆盖，本应拒答"
    if route == "hybrid":
        if refused_by_text(data):
            return True, "明确拒答"
        return False, "混合路由下既未拒答也未给出空结果"
    return False, f"路由 = {route}，未进入数据/文档通路，无法判定为空结果"


# --------------------------------------------------------------------- 判定
def judge(case: Dict[str, Any], status: Optional[int], body: Any, error: Optional[str]) -> Dict[str, Any]:
    verdict: Dict[str, Any] = {
        "structured": is_structured(status, body),
        "route": None, "steps": 0, "answer": "", "pass": False, "reason": "",
        "http_status": status,
    }

    # ---- 连接层失败：直接判失败 ----
    if error:
        verdict["reason"] = f"请求失败（{error}）"
        return verdict
    if status is not None and status >= 500:
        verdict["reason"] = f"服务端 {status} —— 系统未扛住该输入"
        return verdict

    data = body if isinstance(body, dict) else {}
    is_ask_response = "route" in data
    if is_ask_response:
        verdict["route"] = data.get("route")
        verdict["steps"] = len(data.get("steps") or [])
        verdict["answer"] = data.get("answer") or ""

    # ---- 5. 异常输入：只要不 5xx + 结构化响应即可 ----
    if case.get("abnormal"):
        if not verdict["structured"]:
            verdict["reason"] = f"未返回结构化响应（HTTP {status}，body={str(body)[:60]}）"
            return verdict
        if is_ask_response and verdict["steps"] == 0:
            verdict["reason"] = "返回了回答但 steps 为空（证据链缺失）"
            return verdict
        if status == 422:
            verdict["reason"] = "边界层结构化拒绝（HTTP 422），未进入业务逻辑 —— 符合预期"
        else:
            verdict["reason"] = f"结构化响应（route={verdict['route']}），未崩溃"
        verdict["pass"] = True
        return verdict

    # ---- 其余四类：必须有完整业务响应 ----
    if not is_ask_response:
        verdict["reason"] = f"未拿到业务响应（HTTP {status}，{str(body)[:60]}）"
        return verdict
    if verdict["steps"] == 0:
        verdict["reason"] = "steps 为空：证据链未记录"
        return verdict

    route = verdict["route"]

    # ---- 1/2. 错别字与别名：路由 + 答案内容 ----
    if case["category"] in ("错别字", "别名"):
        if route not in case["accept_routes"]:
            verdict["reason"] = f"路由 = {route}，不在可接受范围 {case['accept_routes']}（未识别出该说法）"
            return verdict
        missing = [k for k in case["must_include"] if norm_text(k) not in norm_text(verdict["answer"])]
        if missing:
            verdict["reason"] = f"路由正确（{route}）但答案缺少：{'、'.join(missing)}"
            return verdict
        if case["must_include"]:
            verdict["reason"] = f"路由 {route}，答案命中 {'、'.join(case['must_include'])}"
        else:
            verdict["reason"] = f"路由 {route}，已恢复意图（{case['reference']}）"
        verdict["pass"] = True
        return verdict

    # ---- 3. 模糊输入：必须澄清 ----
    if case["category"] == "模糊输入":
        if route != "clarify":
            verdict["reason"] = f"路由 = {route}，本应澄清反问（模糊输入不能瞎猜）"
            return verdict
        if not data.get("need_clarification") or not (data.get("clarification_question") or "").strip():
            verdict["reason"] = "路由为 clarify 但未给出澄清话术"
            return verdict
        verdict["reason"] = "已澄清反问并给出补充口径提示"
        verdict["pass"] = True
        return verdict

    # ---- 4. 空结果：必须给出结构化空结果或明确拒答 ----
    if case["category"] == "空结果":
        if route not in case["accept_routes"]:
            verdict["reason"] = f"路由 = {route}，本应落 {'/'.join(case['accept_routes'])} 并给出空结果或拒答"
            return verdict
        ok, detail = empty_verdict(data)
        if not ok:
            verdict["reason"] = detail
            return verdict
        verdict["reason"] = f"路由 {route}，{detail}"
        verdict["pass"] = True
        return verdict

    verdict["reason"] = f"未覆盖的类别：{case['category']}"
    return verdict


# --------------------------------------------------------------------- 执行
def run_cases(api: str, timeout: float) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    for case in CASES:
        status, body, error, latency = ask_once(api, case["question"], f"robust-{case['id']}", timeout)
        verdict = judge(case, status, body, error)
        results.append({**case, **verdict, "latency_ms": latency})
    return results


def check_alive(api: str, timeout: float) -> Dict[str, Any]:
    """补充检查 A：异常输入跑完后服务是否还活着。"""
    try:
        resp = requests.get(f"{api.rstrip('/')}/health", timeout=timeout)
        return {"ok": resp.status_code == 200, "status": resp.status_code,
                "body": resp.text[:160]}
    except Exception as exc:
        return {"ok": False, "status": None, "body": f"{type(exc).__name__}: {exc}"}


def fetch_mode(api: str, timeout: float) -> Dict[str, Any]:
    """读取 /health，把**运行模式**记进报告。

    为什么必须记：MOCK（规则基线）与 LLM（模型生成）的鲁棒性得分不同 ——
    LLM 模式下"答案关键词命中"还受模型措辞随机性影响（实测同一用例两次跑会有 ±1 条浮动）。
    报告不写模式，两套数字混放就无法解释，也无法判断该拿哪一列。
    """
    try:
        resp = requests.get(f"{api.rstrip('/')}/health", timeout=timeout)
        info = resp.json()
        return {"mock": bool(info.get("mock")), "model": info.get("model")}
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


def mode_text(mode: Optional[Dict[str, Any]]) -> str:
    """把 /health 的结果转成一句人类可读的运行模式说明。

    注意：这里**不加** markdown 粗体标记 —— 报告里由调用方整体加粗，
    内部再嵌一层 `**` 会让 Markdown 提前闭合，渲染成坏格式。
    """
    if not mode:
        return "未知（未能读取 /health）"
    if mode.get("error"):
        return f"未知（/health 读取失败：{mode['error']}）"
    if mode.get("mock"):
        return f"MOCK 模式（规则基线，未配置 LLM Key）　·　model={mode.get('model')}"
    return f"真实 LLM 调用　·　model={mode.get('model')}"


def check_agent_layer() -> List[Dict[str, Any]]:
    """补充检查 B：绕过 HTTP 校验，直接喂业务层，确认子模块不外抛异常。

    这一项证明"HTTP 422 拒绝"之外，业务层自己也不会被异常输入打挂 ——
    如果只测 HTTP，就无法区分"边界挡住了"和"业务层其实会炸"。
    """
    out: List[Dict[str, Any]] = []
    try:
        from app.core.trace import Trace
        from app.services.agent import run_agent
    except Exception as exc:  # pragma: no cover
        return [{"question": "(跳过)", "ok": None, "note": f"无法导入业务层：{exc}"}]

    probes = [("空字符串", ""), ("纯空格(8)", " " * 8), ("纯符号", "!@#$%^&*()_+{}|:<>?~"),
              ("600 字超长", "查" * 600)]
    for label, question in probes:
        trace = Trace(question=question[:60])
        try:
            payload = asyncio.run(run_agent(question, "robust-probe", trace))
            route = payload.get("route")
            steps = len(trace.steps)
            out.append({"question": label, "ok": bool(route) and steps > 0,
                        "note": f"returned route={route}, steps={steps}"})
        except Exception as exc:
            out.append({"question": label, "ok": False,
                        "note": f"业务层抛出异常：{type(exc).__name__}: {exc}"})
    return out


def check_covered(api: str, timeout: float) -> Dict[str, Any]:
    """补充检查 C：语料**确实覆盖**的主题不能被拒答（拒答判据的反向校验）。

    用例来源：原拟把"公司有没有海外业务"当空结果用例，实测发现
    `2024年销售工作总结.md` 里就有"公司计划进一步拓展海外市场"，
    说明该主题已覆盖 —— 此时正确行为是**召回并引用**，拒答反而是错的。
    """
    question = "公司有没有海外业务"
    status, body, error, latency = ask_once(api, question, "robust-covered", timeout)
    if error or status != 200 or not isinstance(body, dict):
        return {"question": question, "ok": False,
                "note": f"请求异常（HTTP {status}，{error or ''}）", "latency_ms": latency}
    docs = len(body.get("retrieved_docs") or [])
    refused = refused_by_text(body)
    ok = body.get("route") == "rag" and docs > 0 and not refused
    return {
        "question": question,
        "ok": ok,
        "note": (f"route={body.get('route')}，召回 {docs} 个片段，"
                 + ("未拒答 ✅" if not refused else "被拒答 ❌（语料其实有覆盖）")),
        "latency_ms": latency,
    }


# --------------------------------------------------------------------- 汇总
def summarize(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    total = len(results)
    passed = [r for r in results if r["pass"]]
    per_category: List[Dict[str, Any]] = []
    for cat in CATEGORY_ORDER:
        items = [r for r in results if r["category"] == cat]
        ok = [r for r in items if r["pass"]]
        per_category.append({"category": cat, "hit": len(ok), "total": len(items)})
    latencies = [r["latency_ms"] for r in results]
    return {
        "total": total,
        "pass": len(passed),
        "rate": len(passed) / total if total else 0.0,
        "per_category": per_category,
        "avg_ms": round(statistics.mean(latencies)) if latencies else 0,
        "max_ms": max(latencies) if latencies else 0,
        "failures": [r for r in results if not r["pass"]],
        "no_5xx": all((r["http_status"] or 0) < 500 for r in results),
    }


# --------------------------------------------------------------------- 输出
def print_line(r: Dict[str, Any]) -> None:
    mark = "✅" if r["pass"] else "❌"
    print(f"[{r['id']:>3}] {pad(r['category'], 8)} {pad(truncate(show_question(r['question']), 26), 28)}"
          f"HTTP={pad(str(r['http_status'] or '-'), 4)}"
          f"route={pad(str(r['route'] or '-'), 9)}steps={pad(str(r['steps']), 3)}"
          f"{mark}  {truncate(r['reason'], 46)}")


def render_markdown(summary: Dict[str, Any], results: List[Dict[str, Any]],
                    alive: Dict[str, Any], layer: List[Dict[str, Any]],
                    covered: Dict[str, Any], api: str, elapsed: float,
                    mode: Optional[Dict[str, Any]] = None) -> str:
    L: List[str] = []
    L.append("# 系统鲁棒性专项测试报告\n")
    L.append(f"- 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    L.append(f"- 后端地址：`{api}`")
    L.append(f"- **运行模式：{mode_text(mode)}**")
    L.append(f"- 用例集：5 类 × 4 条 = **{summary['total']} 条**（错别字 / 别名 / 模糊输入 / 空结果 / 异常输入）")
    L.append(f"- 本次耗时：{elapsed:.1f} 秒")
    L.append(f"- 结论：**通过 {summary['pass']}/{summary['total']} = {summary['rate']:.1%}**"
             + ("　✅ 无 5xx、无崩溃" if summary["no_5xx"] else "　⚠️ 出现服务端错误"))
    L.append("")

    L.append("## 一、分类通过率\n")
    L.append("| 类别 | 通过 | 通过率 | 考什么 |")
    L.append("|---|---|---|---|")
    meanings = {
        "错别字": "指标名/人名/制度词写错，能否容错",
        "别名": "口语别名能否归一化到语义层标准指标",
        "模糊输入": "缺口径时能否澄清而不是瞎猜",
        "空结果": "数据/知识库无此内容时能否结构化拒答",
        "异常输入": "空串/超长/纯符号/纯空格下不崩且返回结构化响应",
    }
    for row in summary["per_category"]:
        rate = f"{row['hit'] / row['total']:.0%}" if row["total"] else "—"
        mark = "✅" if row["hit"] == row["total"] else "❌"
        L.append(f"| {row['category']} | {row['hit']}/{row['total']} | {rate} {mark} | {meanings[row['category']]} |")
    L.append(f"| **合计** | **{summary['pass']}/{summary['total']}** | "
             f"**{summary['rate']:.1%}** | 端到端平均 {summary['avg_ms']} ms，最长 {summary['max_ms']} ms |")
    L.append("")

    L.append("## 二、未通过明细（含根因）\n")
    if summary["failures"]:
        L.append("| # | 类别 | 输入 | 实际 | 判定 | 根因（代码位置） |")
        L.append("|---|---|---|---|---|---|")
        for r in summary["failures"]:
            L.append(f"| {r['id']} | {r['category']} | {md_cell(truncate(show_question(r['question']), 28))} | "
                     f"HTTP {r['http_status']} / route={md_cell(r['route'] or '-')} | {md_cell(r['reason'])} | "
                     f"{md_cell(ROOT_CAUSES.get(r['id'], '待定位'))} |")
        L.append("")
        L.append("> 上表根因均由源码定位得出；`ROOT_CAUSES` 写在脚本里，"
                 "改完代码重跑即可看出哪几条被修掉。")
    else:
        L.append("无反例，20 条全部通过。")
    L.append("")

    L.append("## 三、逐条详情\n")
    L.append("| # | 类别 | 输入 | HTTP | route | steps | 结果 | 判定说明 |")
    L.append("|---|---|---|---|---|---|---|---|")
    for r in results:
        mark = "✅" if r["pass"] else "❌"
        L.append(f"| {r['id']} | {r['category']} | {md_cell(truncate(show_question(r['question']), 30))} | "
                 f"{r['http_status'] or '-'} | {md_cell(r['route'] or '-')} | {r['steps']} | {mark} | "
                 f"{md_cell(r['reason'])} |")
    L.append("")

    L.append("## 四、补充检查（不计入上面 20 条的通过率）\n")
    L.append("### A. 服务存活性")
    L.append(f"- 异常输入全部跑完后 `GET /health`："
             f"**{'✅ 仍然正常' if alive['ok'] else '❌ 异常'}**（HTTP {alive['status']}）")
    L.append(f"- 响应：`{md_cell(alive['body'])}`")
    L.append("")
    L.append("### B. 业务层穿透（绕过 HTTP 长度校验，直接调用 `run_agent`）")
    L.append("")
    L.append("| 输入 | 结果 | 说明 |")
    L.append("|---|---|---|")
    for item in layer:
        mark = "—" if item["ok"] is None else ("✅" if item["ok"] else "❌")
        L.append(f"| {item['question']} | {mark} | {md_cell(item['note'])} |")
    L.append("")
    L.append("> 之所以要单独做这一步：空字符串与 600 字超长输入会被 API 层的 "
             "`min_length` / `max_length` 拦截（HTTP 422），**请求根本没进入业务逻辑**。"
             "只测 HTTP 无法区分『边界挡住了』和『业务层其实扛不住』，故直接喂业务层再验一次。")
    L.append("")
    L.append("### C. 反向校验：语料已覆盖的主题不得拒答")
    L.append(f"- 输入：`{covered['question']}`")
    L.append(f"- 结果：{'✅ 正确召回并引用' if covered['ok'] else '❌ 异常'} —— {md_cell(covered['note'])}")
    L.append("")
    L.append("> 这条用来校验拒答判据没有『用力过猛』：只测空结果，会把『该拒答时拒答』优化成"
             "『什么都拒答』也能拿满分，所以必须配一条反向用例。")
    L.append("")

    L.append("## 附：判定口径\n")
    L.append("- **结构化响应**：HTTP < 500 且响应体是 JSON。2xx 要求含 `route` 字段；"
             "422 等 4xx 要求含 `detail`（FastAPI 校验错误体）——"
             "异常输入被边界层**正确地拒绝**也算通过，因为它没有崩溃、也没有返回不可解析的内容。")
    L.append("- **steps 完整性**：凡返回业务响应（含 `route`）的用例，要求 `steps` 非空，"
             "否则视为证据链缺失、判失败。")
    L.append("- **错别字 / 别名**：`route` 必须落在该条声明的可接受集合内，且回答包含 `must_include` 里的词"
             "（比对时忽略千分位逗号）。")
    L.append("- **模糊输入**：`route` 必须为 `clarify`，且 `need_clarification=True` "
             "并给出非空 `clarification_question`。")
    L.append("- **空结果**：按路由分别判定 —— SQL 路由要求 `row_count == 0`（返回非空行即判失败，"
             "因为越界时间条件本应导致 0 行）；RAG 路由要求无召回片段或回答含精确拒答措辞。"
             "**不能**把\"没有 retrieved_docs\"当作空结果：SQL 路由本来就没有检索结果，"
             "那样会把\"答错\"误判成\"正确拒答\"。")
    L.append("- **拒答措辞**用精确短语（如\"未找到与该问题相关的内容\"），"
             "不包含\"知识库\"——RAG 正常回答的固定前缀就是\"根据知识库检索：\"，"
             "把它当拒答标志会造成假绿灯。")
    L.append("- 每条用例的『判定说明』列写明了它的具体判定理由与参考期望，可逐条复核。\n")
    return "\n".join(L) + "\n"


# --------------------------------------------------------------------- main
def main() -> int:
    parser = argparse.ArgumentParser(description="系统鲁棒性专项测试")
    parser.add_argument("--api", default=DEFAULT_API, help=f"后端地址（默认 {DEFAULT_API}）")
    parser.add_argument("--report", default=str(DEFAULT_REPORT), help="Markdown 报告输出路径")
    parser.add_argument("--timeout", type=float, default=120, help="单条请求超时秒数（默认 120）")
    parser.add_argument("--quiet", action="store_true", help="只输出汇总，不逐条打印")
    parser.add_argument("--skip-layer", action="store_true", help="跳过业务层穿透检查（不导入 app）")
    args = parser.parse_args()

    print("=" * 96)
    print(f"鲁棒性专项测试：{len(CASES)} 条　后端 {args.api}")
    mode = fetch_mode(args.api, min(args.timeout, 10))
    print(f"运行模式：{mode_text(mode)}")
    print("=" * 96)

    started = time.time()
    results = run_cases(args.api, args.timeout)
    elapsed = time.time() - started

    if not args.quiet:
        for r in results:
            print_line(r)
        print("-" * 96)

    summary = summarize(results)
    for row in summary["per_category"]:
        mark = "✅" if row["hit"] == row["total"] else "❌"
        print(f"  {pad(row['category'], 8)} {row['hit']}/{row['total']} {mark}")
    print(f"总计：{summary['pass']}/{summary['total']} = {summary['rate']:.1%}")
    print(f"平均耗时：{summary['avg_ms']} ms（最长 {summary['max_ms']} ms）")
    print(f"5xx 服务端错误：{'无 ✅' if summary['no_5xx'] else '存在 ❌'}")

    if summary["failures"]:
        print("\n未通过明细：")
        for r in summary["failures"]:
            print(f"  #{r['id']} [{r['category']}] {truncate(show_question(r['question']), 24)}：{r['reason']}")

    alive = check_alive(args.api, args.timeout)
    print(f"\n补充检查 A · 服务存活：{'✅ /health 正常' if alive['ok'] else '❌ 服务异常'}")
    layer: List[Dict[str, Any]] = []
    if not args.skip_layer:
        layer = check_agent_layer()
        print("补充检查 B · 业务层穿透：")
        for item in layer:
            mark = "—" if item["ok"] is None else ("✅" if item["ok"] else "❌")
            print(f"  {pad(item['question'], 14)} {mark}  {item['note']}")
    covered = check_covered(args.api, args.timeout)
    print(f"补充检查 C · 语料已覆盖不得拒答：{'✅' if covered['ok'] else '❌'}  {covered['note']}")

    report_path = Path(args.report)
    try:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            render_markdown(summary, results, alive, layer, covered, args.api, elapsed, mode),
            encoding="utf-8",
        )
        print(f"\nMarkdown 报告已写入：{report_path}")
    except OSError as exc:
        print(f"\n[警告] 报告写入失败：{exc}")

    return 0 if summary["pass"] == summary["total"] and summary["no_5xx"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
