import json, requests
from pathlib import Path

EVAL = Path("data/eval/questions.jsonl")
API = "http://localhost:8000/api/ask"

total, route_hit, rag_hit, sql_hit, clarify_hit = 0, 0, 0, 0, 0
for line in EVAL.read_text(encoding="utf-8").splitlines():
    if not line.strip():
        continue
    q = json.loads(line)
    total += 1
    r = requests.post(API, json={"question": q["question"]}).json()
    route = r.get("route", "unknown")
    expected = q.get("expected_route", "?")
    hit = route == expected
    route_hit += int(hit)
    if expected == "rag":
        rag_hit += int(bool(r.get("retrieved_docs")))
    if expected == "sql":
        sql_hit += int(bool(r.get("sql")) or bool(r.get("error")) is False)
    if expected == "clarify":
        clarify_hit += int(bool(r.get("need_clarification")))
    print(f"[{q['id']:>2}] {q['question'][:20]:<22} route={route:<8} 期望={expected:<8} {'✅' if hit else '❌'}")

print(f"\n===== 评测结果 =====")
print(f"总题数：{total}")
print(f"路由命中率：{route_hit}/{total} = {route_hit/total*100:.1f}%")
print(f"RAG 召回命中：{rag_hit}")
print(f"SQL 生成命中：{sql_hit}")
print(f"澄清命中：{clarify_hit}")