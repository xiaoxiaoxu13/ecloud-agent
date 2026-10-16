"""打包初赛提交 ZIP：**含 BGE 模型缓存**，排除敏感文件与可自动重建的运行时产物。

为什么要把模型打进去（实测依据）：
    fastembed 的 BGE 模型（约 91MB）缓存在 data/vector_store/models/ 下。此前打包
    排除了整个 data/vector_store/，导致评委解压后模型缺失 → 首次提问要联网下载
    95MB → 国内网络极易失败 → 系统静默降级为 keyword-fallback，评分受损。
    把缓存目录复制进干净环境后实测：retrieval.mode 由 keyword-fallback 变为 vector，
    且 travel_policy.pdf 成为命中第一名。

为什么可以排除索引本体：
    包里只带**模型**、不带**索引**，评委机器上首次启动会自动用本地模型重建索引
    （app/services/rag.py::_ensure_vector_index 比较 collection 指纹，为空即重建），
    因此既省体积又不需要联网。excluded 的每一项都是"重建即恢复"的运行时产物：
      data/vector_store/chroma.sqlite3    向量库元数据（含索引指纹）
      data/vector_store/*.sqlite3*        同上，含 -wal / -shm 日志
      data/vector_store/<集合 UUID>/      HNSW 索引目录（chromadb 以 collection id 命名，
                                          不存在固定的 index/ 子目录）
      data/vector_store/**/.locks/        HuggingFace 缓存锁目录（空目录，无内容）
      data/traces/ · logs/ · __pycache__/ · .venv/ · .git/ · data/_bench/

用法：
    python scripts/pack_submission.py                 # 生成 ecloud-agent-submission.zip
    python scripts/pack_submission.py --list          # 额外打印完整文件清单
    python scripts/pack_submission.py --out D:/x.zip  # 指定输出路径
"""

from __future__ import annotations

import argparse
import re
import zipfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "ecloud-agent-submission.zip"

INCLUDE = ["app", "data", "docs", "scripts", "tests"]
INCLUDE_FILES = [
    "requirements.txt", "requirements.lock.txt",
    "requirements-ml.txt", "requirements-dev.txt",
    "README.md", ".env.example", "pyproject.toml", "conftest.py",
    ".gitattributes",
]

# 目录名黑名单（按路径中的任意一段匹配）
EXCLUDE_PARTS = {
    ".venv", ".git", "__pycache__", ".pytest_cache", ".ruff_cache",
    "logs", "traces", "_bench",
    ".locks",          # HuggingFace 缓存锁（含 models/.locks/，空目录）
}
EXCLUDE_SUFFIX = {".pyc", ".pyo"}

# vector_store 下的白名单：只保留模型缓存目录，其余全部视为运行时产物
VECTOR_STORE_DIRNAME = "vector_store"
VECTOR_KEEP_DIRNAME = "models"

# chromadb 的索引目录以 collection UUID 命名（不是固定的 index/），这里用于统计说明
_COLLECTION_DIR_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


def _excluded_by_vector_store_rule(rel: Path) -> bool:
    """vector_store 下"只留 models/、其余全排"的规则。

    这条规则同时覆盖了需要排除的每一类运行时产物（含未来可能出现的 index/ 子目录），
    比逐项枚举更不容易漏；models/ 内部的黑名单（.locks）由 EXCLUDE_PARTS 负责。
    """
    parts = rel.parts
    if VECTOR_STORE_DIRNAME not in parts:
        return False
    rest = parts[parts.index(VECTOR_STORE_DIRNAME) + 1:]
    if not rest:
        return False                      # vector_store 目录自身
    return rest[0] != VECTOR_KEEP_DIRNAME


def should_exclude(p: Path) -> bool:
    if p.suffix in EXCLUDE_SUFFIX:
        return True
    if any(part in EXCLUDE_PARTS for part in p.parts):
        return True
    return _excluded_by_vector_store_rule(p.relative_to(ROOT))


def collect_files() -> list[Path]:
    """收集待打包文件（已排除项过滤完），按路径排序便于复现与核对。"""
    files: list[Path] = []

    def add(p: Path) -> None:
        if p.is_file() and not should_exclude(p):
            files.append(p)

    for item in INCLUDE:
        base = ROOT / item
        if not base.exists():
            continue
        if base.is_file():
            add(base)
        else:
            for p in base.rglob("*"):
                add(p)
    for name in INCLUDE_FILES:
        p = ROOT / name
        if p.exists():
            add(p)

    return sorted(set(files))


def human(n: int) -> str:
    return f"{n / 1024 / 1024:.2f} MB"


def main() -> int:
    parser = argparse.ArgumentParser(description="打包初赛提交 ZIP")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help=f"输出路径（默认 {DEFAULT_OUT.name}）")
    parser.add_argument("--list", action="store_true", help="额外打印完整文件清单")
    args = parser.parse_args()

    out = Path(args.out)
    files = collect_files()
    if not files:
        print("[错误] 没有收集到任何文件，检查 ROOT 是否正确：", ROOT)
        return 1

    if out.exists():
        out.unlink()

    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in files:
            zf.write(p, p.relative_to(ROOT))

    # ---------- 统计 ----------
    by_top: dict[str, list[int]] = defaultdict(lambda: [0, 0])   # 顶层目录 -> [文件数, 字节]
    for p in files:
        rel = p.relative_to(ROOT)
        top = rel.parts[0] if len(rel.parts) > 1 else "(仓库根目录)"
        size = p.stat().st_size
        by_top[top][0] += 1
        by_top[top][1] += size

    model_files = [p for p in files if VECTOR_KEEP_DIRNAME in p.parts
                   and VECTOR_STORE_DIRNAME in p.parts]
    model_bytes = sum(p.stat().st_size for p in model_files)
    model_ok = any(p.name.endswith(".onnx") for p in model_files)

    zip_bytes = out.stat().st_size
    print(f"[OK] 已生成：{out}")
    print(f"     共 {len(files)} 个文件，ZIP {human(zip_bytes)}（原始 {human(sum(p.stat().st_size for p in files))}）")
    print("     --- 各顶层目录 ---")
    for top, (n, size) in sorted(by_top.items(), key=lambda kv: -kv[1][1]):
        print(f"       {top:<12} {n:>4} 个文件  {human(size)}")
    print(f"     --- 模型缓存 ---")
    print(f"       data/vector_store/{VECTOR_KEEP_DIRNAME}/  {len(model_files)} 个文件  {human(model_bytes)}")
    if model_ok:
        print("       ✅ 含 model_optimized.onnx —— 评委解压后首次提问可直接用向量检索")
    else:
        print("       ❌ 未找到 .onnx 模型文件！评委环境将退化为 keyword-fallback，"
              "请先在本机跑一次问答把模型下载到 data/vector_store/models/")

    print()
    print(f"     ⓘ 含 BGE 模型缓存，ZIP 约 {zip_bytes / 1024 / 1024:.0f}MB；"
          f"评委解压后首次提问可直接用向量检索")
    print("     ⓘ 未打包向量索引本体（chroma.sqlite3 与集合目录）——"
          "评委机器首次启动会用包内模型自动重建，无需联网")

    if args.list:
        print("\n     --- 完整文件清单 ---")
        for p in files:
            print(f"       {p.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
