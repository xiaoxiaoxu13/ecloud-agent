"""手动联调小工具（A 用）——不是自动化测试，放在 scripts/ 下，pytest 不会收集它。

    bash scripts/start_api.sh          # 另一个终端先起后端
    python scripts/manual_check.py "业绩增长怎么样"
    python scripts/manual_check.py                    # 不传就用默认问题
    API_BASE=http://127.0.0.1:8001 python scripts/manual_check.py "销售冠军是谁"

注意：**不要**在仓库根目录放 `test_*.py` 的脚本式文件 —— pytest 收集时会执行模块级代码，
后端没起就会整轮 collection error（Day1 踩过这个坑）。
"""

import json
import os
import sys

import requests

BASE = os.getenv("API_BASE", "http://127.0.0.1:8000").rstrip("/")
DEFAULT_QUESTION = "业绩增长怎么样"


def main() -> int:
    question = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_QUESTION
    try:
        resp = requests.post(
            f"{BASE}/api/ask",
            json={"question": question, "session_id": "manual"},
            timeout=120,
        )
    except Exception as e:
        print(f"[错误] 无法连接后端 {BASE}：{type(e).__name__}: {e}")
        print("       请先执行：bash scripts/start_api.sh")
        return 1

    print(f"HTTP {resp.status_code}")
    try:
        data = resp.json()
    except Exception:
        print(resp.text[:500])
        return 1

    print(f"路由={data.get('route')} | 置信度={data.get('confidence')} | 耗时={data.get('total_ms')}ms"
          f" | mock={data.get('mock')}")
    print(f"答案: {data.get('answer')}")
    if data.get("sql"):
        print(f"SQL : {data['sql']}")
    if data.get("clarification_question"):
        print(f"澄清: {data['clarification_question']}")
    print("推理链路:")
    for step in data.get("steps", []):
        print(f"  {step['step']:>2}. {step['tool']:<16} {step['status']:<5} {step['elapsed_ms']:>5}ms")
    print(f"\n完整响应:\n{json.dumps(data, ensure_ascii=False, indent=2)[:1500]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
