"""多模态占位链路验证：上传一张图片的 base64，确认 trace 里出现 `mm_parse` 步骤。

用法（先启动服务）：
    python -m uvicorn app.main:app --port 8000
    python scripts/verify_multimodal.py                 # 默认 http://127.0.0.1:8000
    python scripts/verify_multimodal.py http://127.0.0.1:8001

验证三件事：
    A. 带 image_base64 时 steps 里出现 mm_parse，且位于 receive 之后、intent 之前；
    B. 不带 image_base64 时 steps 里没有 mm_parse（对照组，防止"永远为真"的假绿灯）；
    C. mm_parse 同时可在 GET /api/trace/{trace_id} 中回放。

只用标准库，不依赖 Pillow —— 图片由脚本手工拼 PNG 字节。
"""
import base64
import json
import struct
import sys
import urllib.request
import zlib

API = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
QUESTION = "差旅费报销上限是多少？"

# Windows 中文控制台是 GBK：这里只把"无法编码的字符"降级，中文仍正常显示，避免直接崩溃
try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # pragma: no cover
    pass


def make_png(width: int = 4, height: int = 4, rgb=(220, 40, 40)) -> bytes:
    """生成一张合法的 4x4 纯色 PNG（不依赖 Pillow）。"""
    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw))
            + chunk(b"IEND", b""))


def post(path: str, payload: dict) -> dict:
    req = urllib.request.Request(
        API + path,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get(path: str) -> dict:
    with urllib.request.urlopen(API + path, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> int:
    png = make_png()
    b64 = base64.b64encode(png).decode("ascii")
    print(f"后端      : {API}")
    print(f"测试图片  : {len(png)} 字节 PNG  ->  base64 {len(b64)} 字符")
    print(f"base64 前缀: {b64[:48]}...")
    print("-" * 74)

    # ---- A. 带图片 ----
    resp = post("/api/ask", {"question": QUESTION, "image_base64": b64})
    tools = [s["tool"] for s in resp.get("steps", [])]
    mm = [s for s in resp.get("steps", []) if s["tool"] == "mm_parse"]
    print("[A] 带 image_base64")
    print(f"    trace_id : {resp.get('trace_id')}")
    print(f"    route    : {resp.get('route')}")
    print(f"    steps    : {tools}")
    print(f"    mm_parse : {len(mm)} 个")
    if mm:
        print(f"      step   : {mm[0]['step']}")
        print(f"      input  : {json.dumps(mm[0]['input'], ensure_ascii=False)}")
        print(f"      output : {mm[0]['output']}")
    order_ok = tools[:3] == ["receive", "mm_parse", "intent"]
    print(f"    顺序 receive -> mm_parse -> intent : {'OK' if order_ok else 'FAIL ' + str(tools[:3])}")
    print()

    # ---- B. 对照组：不带图片 ----
    resp2 = post("/api/ask", {"question": QUESTION})
    tools2 = [s["tool"] for s in resp2.get("steps", [])]
    absent_ok = "mm_parse" not in tools2
    print("[B] 不带 image_base64（对照组，应无 mm_parse）")
    print(f"    steps    : {tools2}")
    print(f"    无 mm_parse : {'OK' if absent_ok else 'FAIL'}")
    print()

    # ---- C. trace 回放 ----
    trace = get(f"/api/trace/{resp['trace_id']}")
    t_tools = [s["tool"] for s in trace.get("steps", [])]
    replay_ok = "mm_parse" in t_tools
    print(f"[C] GET /api/trace/{resp['trace_id']}")
    print(f"    回放 steps 里可见 mm_parse : {'OK' if replay_ok else 'FAIL'}")
    print()

    ok = len(mm) == 1 and order_ok and absent_ok and replay_ok
    print("=" * 74)
    print("[PASS] 多模态占位链路验证通过" if ok else "[FAIL] 验证未通过，请检查上面标 FAIL 的项")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
