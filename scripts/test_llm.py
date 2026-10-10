import json
import httpx

API = "http://127.0.0.1:8000/api/ask"

QUESTIONS = [
    "查询2024年1月的销售额",
    "差旅费报销上限是多少？",
    "查询张伟的销售额，并总结他的成功方法论",
    "业绩增长怎么样",
]

for i, q in enumerate(QUESTIONS, 1):
    resp = httpx.post(API, json={"question": q, "session_id": f"llm-demo-{i}"}, timeout=120)
    d = resp.json()
    print(f"\n===== [{i}] {q} =====")
    print(f"route:      {d.get('route')}")
    print(f"confidence: {d.get('confidence')}")
    print(f"total_ms:   {d.get('total_ms')}")
    print(f"answer:     {d.get('answer')}")
    print(f"sql:        {d.get('sql')}")
    for s in d.get("steps", []):
        if s["tool"] in ("nl2sql_generate", "rag_generate"):
            print(f"  [{s['tool']}] {s.get('output')}")
    with open(f"data/eval/llm_demo_{i}.json", "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)

print("\n已保存到 data/eval/llm_demo_*.json")