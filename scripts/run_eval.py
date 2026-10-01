"""一键评测（A 的高分项：把"效果"量化成一张表）。

    python scripts/run_eval.py --base http://127.0.0.1:8000

输出：每题的路由是否正确、必含关键词是否命中、耗时、trace 文件；
最后给总表（路由准确率 / 关键词命中率 / 平均耗时 / 分类型统计 / optional 项单列）。
结果同时写入 data/eval/last_report.json，答辩时可直接引用。
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EVAL = ROOT / "data" / "eval" / "questions.jsonl"


def load_cases(path: Path) -> list[dict]:
    cases = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            cases.append(json.loads(line))
        except json.JSONDecodeError as e:
            print(f"[警告] 第 {lineno} 行 JSON 解析失败，已跳过: {e}")
    return cases


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--eval", default=str(DEFAULT_EVAL))
    ap.add_argument("--timeout", type=float, default=120)
    ap.add_argument("--json-out", default=str(ROOT / "data" / "eval" / "last_report.json"))
    args = ap.parse_args()

    cases = load_cases(Path(args.eval))
    if not cases:
        print("评测集为空")
        return 1

    rows = []
    for case in cases:
        started = time.time()
        record = {
            "id": case["id"],
            "category": case.get("category", "?"),
            "question": case["question"],
            "expect_route": case.get("expect_route"),
            "optional": bool(case.get("optional")),
        }
        try:
            resp = requests.post(
                f"{args.base.rstrip('/')}/api/ask",
                json={"question": case["question"], "session_id": f"eval-{case['id']}"},
                timeout=args.timeout,
            )
            resp.raise_for_status()
            data = resp.json()
            answer = data.get("answer") or ""
            record.update({
                "http_status": resp.status_code,
                "route": data.get("route"),
                # expect_route 为 null 表示该题只记录现状、不参与路由评分（如多模态占位题）
                "route_ok": True if case.get("expect_route") is None
                            else data.get("route") == case.get("expect_route"),
                "need_clarification": data.get("need_clarification"),
                "answered_clarify": bool(data.get("clarification_question")),
                "row_count": (data.get("sql_result") or {}).get("row_count"),
                "docs": len(data.get("retrieved_docs") or []),
                "error": data.get("error"),
                "trace_id": data.get("trace_id"),
            })
            missing = [k for k in case.get("must_include", []) if k not in answer]
            record["must_include_missing"] = missing
            record["keyword_ok"] = not missing
            record["answer_preview"] = answer[:120]
            if case.get("expect_no_data"):
                # 无数据场景：正确答案应说明查不到，而不是编数字
                record["no_data_ok"] = any(
                    k in answer for k in ("没有", "无数据", "未找到", "没有符合条件", "0")
                )
        except Exception as e:
            record.update({"route": None, "route_ok": False, "keyword_ok": False,
                           "fatal": f"{type(e).__name__}: {e}"})
        record["latency_ms"] = int((time.time() - started) * 1000)
        rows.append(record)
        flag = "PASS" if record.get("route_ok") and record.get("keyword_ok") else "FAIL"
        if record.get("optional"):
            flag = flag + "(optional)"
        print(f"[{flag:>15}] {record['id']:<4} {record['category']:<10} "
              f"route={str(record.get('route')):<8} {record['latency_ms']:>6}ms  {case['question'][:34]}")

    scored = [r for r in rows if not r["optional"]]
    route_ok = sum(1 for r in scored if r.get("route_ok"))
    kw_ok = sum(1 for r in scored if r.get("keyword_ok"))
    latencies = [r["latency_ms"] for r in rows]

    by_cat: dict[str, list] = {}
    for r in scored:
        by_cat.setdefault(r["category"], []).append(r)

    print("\n" + "=" * 78)
    print(f"总题数 {len(rows)}（计入评分 {len(scored)}，optional {len(rows) - len(scored)}）")
    print(f"路由准确率   : {route_ok}/{len(scored)} = {route_ok / max(1, len(scored)):.1%}")
    print(f"关键词命中率 : {kw_ok}/{len(scored)} = {kw_ok / max(1, len(scored)):.1%}")
    print(f"平均耗时     : {statistics.mean(latencies):.0f} ms  "
          f"(P50 {statistics.median(latencies):.0f} ms / max {max(latencies)} ms)")
    print("-" * 78)
    for cat, items in sorted(by_cat.items()):
        ok = sum(1 for r in items if r.get("route_ok") and r.get("keyword_ok"))
        print(f"  {cat:<12} {ok}/{len(items)} 通过")
    bad = [r for r in scored if not (r.get("route_ok") and r.get("keyword_ok"))]
    if bad:
        print("-" * 78)
        print("未通过明细：")
        for r in bad:
            print(f"  {r['id']}: route={r.get('route')} (期望 {r['expect_route']}) "
                  f"missing={r.get('must_include_missing')} err={r.get('error') or r.get('fatal')}")
            print(f"       回答: {r.get('answer_preview', '')[:100]}")
    print("=" * 78)

    out = Path(args.json_out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "summary": {
            "total": len(rows),
            "scored": len(scored),
            "route_accuracy": round(route_ok / max(1, len(scored)), 4),
            "keyword_accuracy": round(kw_ok / max(1, len(scored)), 4),
            "avg_latency_ms": round(statistics.mean(latencies)),
            "by_category": {c: {"pass": sum(1 for r in v if r.get("route_ok") and r.get("keyword_ok")),
                                "total": len(v)} for c, v in by_cat.items()},
        },
        "details": rows,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"报告已写入 {out}")
    return 0 if route_ok == len(scored) else 2


if __name__ == "__main__":
    raise SystemExit(main())
