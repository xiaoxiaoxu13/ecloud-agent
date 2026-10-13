"""一键评测脚本（A 维护）—— 逐题打真实 HTTP 请求，输出控制台表格 + Markdown 报告。

用法：
    python scripts/run_eval.py                                  # 默认 http://127.0.0.1:8000
    python scripts/run_eval.py --api http://127.0.0.1:8001       # 指定后端地址
    python scripts/run_eval.py --api http://1.2.3.4:8000 --report data/eval/report.md

注意：默认地址用 127.0.0.1 而不是 localhost —— Windows 上 localhost 会优先解析成 IPv6 ::1，
而后端监听的是 IPv4 0.0.0.0，每次请求都要先等 IPv6 连接失败再回退，实测每请求白白多花约 2 秒。

统计指标（按需求约定）：
    路由命中率   route 与 expected_route 一致
    RAG 召回命中  expected_route=rag 且 retrieved_docs 非空
    SQL 生成命中  expected_route=sql 且 sql 字段非空
    澄清命中      expected_route=clarify 且 need_clarification 为 True
    平均耗时      total_ms 的平均值
另外附带一个"答案关键词命中"（读 expected_answer_contains / must_include）——
只统计路由会漏掉"路由对但答错"这种情况，这一列是可选的附加项。

退出码：0 = 全部命中且无请求失败；2 = 存在未命中或失败（便于 CI/脚本判断）。
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
import sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EVAL = ROOT / "data" / "eval" / "questions.jsonl"
DEFAULT_REPORT = ROOT / "data" / "eval" / "report.md"
DEFAULT_API = "http://127.0.0.1:8000"


# --------------------------------------------------------------------- 工具
def display_width(text: str) -> int:
    """按终端显示宽度算长度（中文/全角算 2），否则表格对不齐。"""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in str(text))


def pad(text: str, width: int) -> str:
    """左侧对齐 + 右侧补空格到指定显示宽度（超长则截断）。"""
    text = str(text)
    while display_width(text) > width:
        text = text[:-1]
    return text + " " * max(0, width - display_width(text))


def truncate(text: str, width: int) -> str:
    """按显示宽度截断，超出加 '…'。"""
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
    """Markdown 表格单元格转义（竖线、换行）。"""
    return str(text if text is not None else "").replace("|", "\\|").replace("\n", " ")


def norm_numbers(text: Any) -> str:
    """去掉千分位逗号与空白，避免 '1,250,000' 匹配不上 '1250000'。"""
    return str(text or "").replace(",", "").replace(" ", "").replace("\u3000", "")


# --------------------------------------------------------------------- 评测集
def load_questions(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        print(f"[错误] 评测集不存在：{path}")
        sys.exit(1)
    questions: List[Dict[str, Any]] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            print(f"[警告] 第 {lineno} 行不是合法 JSON，已跳过：{exc}")
            continue
        if not item.get("question"):
            print(f"[警告] 第 {lineno} 行缺少 question 字段，已跳过")
            continue
        item.setdefault("id", len(questions) + 1)
        questions.append(item)
    return questions


# --------------------------------------------------------------------- 单题请求
def fetch_mode(api: str, timeout: float) -> Dict[str, Any]:
    """读取 /health，把**运行模式**记进报告。

    为什么必须记：MOCK（规则基线）与 LLM（模型生成）两套成绩的量级完全不同
    （实测 MOCK 平均 21 ms / LLM 约 2000 ms，鲁棒性 18/20 vs 与模型措辞相关的 17~18/20）。
    报告里不写模式，两份数字放在一起就会互相打脸，也无法判断该拿哪一列。
    """
    try:
        resp = requests.get(f"{api.rstrip('/')}/health", timeout=timeout)
        info = resp.json()
        return {
            "mock": bool(info.get("mock")),
            "model": info.get("model"),
            "version": info.get("version"),
        }
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


def ask_once(api: str, question: str, session_id: str, timeout: float) -> Tuple[Optional[dict], Optional[str], int]:
    """返回 (响应体, 错误信息, 端到端耗时 ms)。"""
    started = time.time()
    try:
        resp = requests.post(
            f"{api.rstrip('/')}/api/ask",
            json={"question": question, "session_id": session_id},
            timeout=timeout,
        )
        latency = int((time.time() - started) * 1000)
        if resp.status_code >= 400:
            detail = resp.text[:200]
            try:
                detail = json.dumps(resp.json(), ensure_ascii=False)[:200]
            except Exception:
                pass
            return None, f"HTTP {resp.status_code}: {detail}", latency
        return resp.json(), None, latency
    except Exception as exc:
        latency = int((time.time() - started) * 1000)
        return None, f"{type(exc).__name__}: {exc}", latency


def evaluate(items: List[Dict[str, Any]], api: str, timeout: float) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    for item in items:
        question = str(item["question"])
        expected = item.get("expected_route")
        data, error, latency = ask_once(api, question, f"eval-{item['id']}", timeout)

        record: Dict[str, Any] = {
            "id": item.get("id"),
            "question": question,
            "expected_route": expected,
            "error": error,
            "latency_ms": latency,
            "route": None,
            "hit": False,
            "evidence": "—",
            "answer": "",
            "has_sql": False,          # expected_route=sql 时的判定依据
            "has_docs": False,         # expected_route=rag 时的判定依据
            "clarify_flag": False,     # expected_route=clarify 时的判定依据
            "content_hit": None,       # None = 该题没有配置关键词期望
            "content_missing": [],
        }
        if data is not None:
            route = data.get("route", "unknown")
            docs = data.get("retrieved_docs") or []
            row_count = ((data.get("sql_result") or {}) or {}).get("row_count")
            answer = data.get("answer") or ""
            record.update({
                "route": route,
                "answer": answer,
                "total_ms": data.get("total_ms"),
                "has_sql": bool(data.get("sql")),
                "has_docs": bool(docs),
                "clarify_flag": data.get("need_clarification") is True,
                # 命中判定：期望为空(null)的题不参与路由评分
                "hit": True if expected is None else route == expected,
                "evidence": (
                    f"rows={row_count}" if expected == "sql"
                    else f"docs={len(docs)}" if expected == "rag"
                    else "need_clarification" if expected == "clarify"
                    else f"docs={len(docs)}"
                ),
            })
            expect_kw = item.get("expected_answer_contains") or item.get("must_include") or []
            if expect_kw:
                answer_norm = norm_numbers(answer)
                missing = [k for k in expect_kw if norm_numbers(k) not in answer_norm]
                record["content_hit"] = not missing
                record["content_missing"] = missing
        results.append(record)
    return results


# --------------------------------------------------------------------- 汇总
def summarize(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    total = len(results)
    scored = [r for r in results if r["expected_route"] is not None]
    route_hit = sum(1 for r in scored if r["hit"])

    def bucket(kind: str, ok):
        items = [r for r in results if r["expected_route"] == kind]
        return sum(1 for r in items if ok(r)), len(items)

    rag_hit, rag_total = bucket("rag", lambda r: r["has_docs"])
    sql_hit, sql_total = bucket("sql", lambda r: r["has_sql"])
    clarify_hit, clarify_total = bucket("clarify", lambda r: r["clarify_flag"])

    latencies = [r["total_ms"] for r in results if isinstance(r.get("total_ms"), (int, float))]
    if not latencies:  # 后端没返回 total_ms 时退化为端到端耗时
        latencies = [r["latency_ms"] for r in results if not r["error"]]

    content_items = [r for r in results if r["content_hit"] is not None]
    failures = [r for r in results if r["error"]]
    return {
        "total": total,
        "scored": len(scored),
        "route_hit": route_hit,
        "route_rate": route_hit / len(scored) if scored else 0.0,
        "rag_hit": rag_hit, "rag_total": rag_total,
        "sql_hit": sql_hit, "sql_total": sql_total,
        "clarify_hit": clarify_hit, "clarify_total": clarify_total,
        "avg_ms": round(statistics.mean(latencies)) if latencies else 0,
        "median_ms": round(statistics.median(latencies)) if latencies else 0,
        "max_ms": max(latencies) if latencies else 0,
        "content_hit": sum(1 for r in content_items if r["content_hit"]),
        "content_total": len(content_items),
        "request_failures": len(failures),
        "misses": [r for r in scored if not r["hit"]],
    }


# --------------------------------------------------------------------- 输出
def print_line(result: Dict[str, Any]) -> None:
    mark = "❌" if (result["error"] or not result["hit"]) else "✅"
    expected = result["expected_route"] or "(不评分)"
    print(
        f"[{str(result['id']):>3}] {pad(truncate(result['question'], 34), 36)}"
        f"实际={pad(str(result['route'] or '请求失败'), 10)}"
        f"期望={pad(str(expected), 10)}{mark}"
        + (f"  ← {truncate(result['error'], 40)}" if result["error"] else "")
    )


def mode_text(mode: Optional[Dict[str, Any]]) -> str:
    """把 /health 的结果转成一句人类可读的运行模式说明。

    注意：这里**不加** markdown 粗体标记 —— 报告里由调用方整体加粗，
    内部再嵌一层 `**` 会让 Markdown 提前闭合（实测渲染成
    `**运行模式：**MOCK 模式**…**`，是坏格式）。控制台输出也用这个函数。
    """
    if not mode:
        return "未知（未能读取 /health）"
    if mode.get("error"):
        return f"未知（/health 读取失败：{mode['error']}）"
    if mode.get("mock"):
        return (f"MOCK 模式（规则基线，未配置 LLM Key）"
                f"　·　model={mode.get('model')}")
    return f"真实 LLM 调用　·　model={mode.get('model')}"


def render_markdown(summary: Dict[str, Any], results: List[Dict[str, Any]],
                    api: str, eval_path: Path, elapsed: float,
                    mode: Optional[Dict[str, Any]] = None) -> str:
    lines: List[str] = []
    lines.append("# 评测报告\n")
    lines.append(f"- 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append(f"- 后端地址：`{api}`")
    lines.append(f"- **运行模式：{mode_text(mode)}**")
    lines.append(f"- 评测集：`{eval_path}`（{summary['total']} 题）")
    lines.append(f"- 本次耗时：{elapsed:.1f} 秒")
    lines.append(f"- 结论：**路由命中 {summary['route_hit']}/{summary['scored']} = "
                 f"{summary['route_rate']:.1%}**"
                 + ("" if summary["route_rate"] == 1 and not summary["request_failures"]
                    else "　⚠️ 存在未命中或请求失败"))
    lines.append("")

    lines.append("## 一、汇总统计\n")
    lines.append("| 指标 | 结果 |")
    lines.append("|---|---|")
    lines.append(f"| 路由命中率 | {summary['route_hit']}/{summary['scored']} = {summary['route_rate']:.1%} |")
    lines.append(f"| RAG 召回命中 | {summary['rag_hit']}/{summary['rag_total']} |")
    lines.append(f"| SQL 生成命中 | {summary['sql_hit']}/{summary['sql_total']} |")
    lines.append(f"| 澄清命中 | {summary['clarify_hit']}/{summary['clarify_total']} |")
    lines.append(f"| 平均耗时 | {summary['avg_ms']} ms（中位数 {summary['median_ms']} ms，最长 {summary['max_ms']} ms） |")
    if summary["content_total"]:
        lines.append(f"| 答案关键词命中（附加） | {summary['content_hit']}/{summary['content_total']} "
                     f"= {summary['content_hit'] / summary['content_total']:.1%} |")
    if summary["request_failures"]:
        lines.append(f"| 请求失败 | {summary['request_failures']} 题 |")
    lines.append("")

    if summary["misses"]:
        lines.append("## 二、未命中明细\n")
        lines.append("| # | 问题 | 实际路由 | 期望路由 | 说明 |")
        lines.append("|---|---|---|---|---|")
        for r in summary["misses"]:
            note = r["error"] or (f"缺关键词：{'、'.join(r['content_missing'])}"
                                  if r["content_missing"] else "路由不一致")
            lines.append(f"| {r['id']} | {md_cell(truncate(r['question'], 40))} | "
                         f"{md_cell(r['route'])} | {md_cell(r['expected_route'])} | {md_cell(note)} |")
        lines.append("")

    lines.append(f"## {'三' if summary['misses'] else '二'}、逐题详情\n")
    lines.append("| # | 问题 | 实际路由 | 期望路由 | 结果 | 证据 | 关键词 | 耗时(ms) |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for r in results:
        mark = "❌" if (r["error"] or not r["hit"]) else "✅"
        keyword = "—" if r["content_hit"] is None else ("✅" if r["content_hit"] else "❌")
        latency = r.get("total_ms") if isinstance(r.get("total_ms"), (int, float)) else r["latency_ms"]
        lines.append(
            f"| {r['id']} | {md_cell(truncate(r['question'], 40))} | {md_cell(r['route'] or '请求失败')} | "
            f"{md_cell(r['expected_route'] or '—')} | {mark} | {md_cell(r['evidence'])} | {keyword} | {latency} |"
        )
    lines.append("")

    lines.append("## 附：指标口径\n")
    lines.append("- 路由命中：`route` 与 `expected_route` 一致（`expected_route` 为空的题不参与评分）。")
    lines.append("- RAG 召回命中：`expected_route=rag` 且 `retrieved_docs` 非空。")
    lines.append("- SQL 生成命中：`expected_route=sql` 且 `sql` 字段非空。")
    lines.append("- 澄清命中：`expected_route=clarify` 且 `need_clarification=True`。")
    lines.append("- 平均耗时：后端返回的 `total_ms` 平均值（缺失时退化为端到端耗时）。")
    lines.append("- 答案关键词命中：`expected_answer_contains` / `must_include` 里的词是否都出现在答案中"
                 "（比对时忽略千分位逗号）。只统计路由会漏掉「路由对但答错」的情况，故一并给出。\n")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------- main
def main() -> int:
    parser = argparse.ArgumentParser(description="问数/问答智能体一键评测")
    parser.add_argument("--api", default=DEFAULT_API,
                        help=f"后端地址（默认 {DEFAULT_API}）")
    parser.add_argument("--eval", default=str(DEFAULT_EVAL), help="评测集路径（JSONL）")
    parser.add_argument("--report", default=str(DEFAULT_REPORT), help="Markdown 报告输出路径")
    parser.add_argument("--timeout", type=float, default=120, help="单题请求超时秒数（默认 120）")
    parser.add_argument("--quiet", action="store_true", help="只输出汇总，不逐题打印")
    args = parser.parse_args()

    eval_path = Path(args.eval)
    items = load_questions(eval_path)
    if not items:
        print(f"[错误] 评测集为空：{eval_path}")
        return 1

    print("=" * 88)
    print(f"评测开始：{len(items)} 题　后端 {args.api}　评测集 {eval_path.name}")
    mode = fetch_mode(args.api, min(args.timeout, 10))
    print(f"运行模式：{mode_text(mode)}")
    print("=" * 88)

    started = time.time()
    results = evaluate(items, args.api, args.timeout)
    elapsed = time.time() - started

    if not args.quiet:
        for r in results:
            print_line(r)
        print("-" * 88)

    summary = summarize(results)
    print(f"总题数：{summary['total']}")
    print(f"路由命中率：{summary['route_hit']}/{summary['scored']} = {summary['route_rate']:.1%}")
    print(f"RAG 召回命中：{summary['rag_hit']}/{summary['rag_total']}")
    print(f"SQL 生成命中：{summary['sql_hit']}/{summary['sql_total']}")
    print(f"澄清命中：{summary['clarify_hit']}/{summary['clarify_total']}")
    print(f"平均耗时：{summary['avg_ms']} ms（中位数 {summary['median_ms']} ms，最长 {summary['max_ms']} ms）")
    if summary["content_total"]:
        print(f"答案关键词命中（附加）：{summary['content_hit']}/{summary['content_total']}")
    if summary["request_failures"]:
        print(f"请求失败：{summary['request_failures']} 题")
    if summary["misses"]:
        print("\n未命中明细：")
        for r in summary["misses"]:
            print(f"  #{r['id']} {truncate(r['question'], 30)}："
                  f"实际={r['route']} 期望={r['expected_route']}"
                  + (f"　缺关键词 {r['content_missing']}" if r["content_missing"] else ""))

    report_path = Path(args.report)
    # 保护：全部请求都失败（多半是 --api 写错或后端没起）时不要覆盖上一份好报告
    if summary["total"] and summary["request_failures"] == summary["total"]:
        report_path = report_path.with_suffix(".failed.md")
        print(f"\n[警告] {summary['total']} 题全部请求失败 —— 请检查后端地址（{args.api}）。"
              f"为避免覆盖上一份报告，本次结果写入：{report_path}")
    try:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            render_markdown(summary, results, args.api, eval_path, elapsed, mode), encoding="utf-8"
        )
        print(f"\nMarkdown 报告已写入：{report_path}")
    except OSError as exc:
        print(f"\n[警告] 报告写入失败：{exc}")

    all_ok = summary["route_hit"] == summary["scored"] and not summary["request_failures"]
    return 0 if all_ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
