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

中文文件名（重要）：
    写入时显式声明 ZipInfo 的 bit 11（0x800，UTF-8 文件名标志），打包后还会**自检并
    打印抽查结果**。但必须记录一个实测结论：**CPython 自己就会正确处理这件事** ——
    `ZipFile._open_to_write()` 在写每个条目时先把 `flag_bits` 归零，再由
    `_encodeFilenameFlags()` 对非 ASCII 文件名补上 bit 11；受控实测中"显式置位"
    与"不置位"产生完全相同的字节（中文名 0x0800 / ASCII 名 0x0000）。
    也就是说：这个显式声明是**冗余的意图记录**，真正让属性可验证的是 `verify_zip()` 自检。
    即便如此，仍有工具（老版 Info-ZIP unzip，Git Bash / MSYS2 自带）会忽略 bit 11、
    按本地 GBK 解码 → 中文名乱码。实测**正常**的解压方式：Python zipfile、
    PowerShell Expand-Archive(.NET)、bsdtar、Windows 资源管理器 Shell 解压。
    这种工具无法从 ZIP 侧修复，因此包根额外放了一份 `UNZIP_README.txt` 指引评委换工具。

用法：
    python scripts/pack_submission.py                 # 生成 ecloud-agent-submission.zip
    python scripts/pack_submission.py --list          # 额外打印完整文件清单
    python scripts/pack_submission.py --out D:/x.zip  # 指定输出路径
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import time
import zipfile
from collections import defaultdict
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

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

# ZIP 的 UTF-8 文件名标志位（general purpose bit 11）
UTF8_FLAG = 0x800

# ZIP 时间戳最早只能表示 1980-01-01；早于此的 mtime 会被拒绝写入
ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)

# chromadb 的索引目录以 collection UUID 命名（不是固定的 index/）
_COLLECTION_DIR_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

# 打进 ZIP 根目录的解压说明（不是仓库里的磁盘文件，故单独写入）
#
# 为什么需要它：data/docs/ 下是中文文件名。ZIP 里这些名字已带 UTF-8 标志（bit 11），
# 但**仍有解压工具会忽略该标志**、按本地 GBK 解码，导致解压后文件名乱码
# （实测：Python zipfile / PowerShell Expand-Archive / bsdtar / 资源管理器 Shell 解压
#  均正常；老版 Info-ZIP unzip 会乱码）。乱码本身不影响程序运行（代码按后缀递归扫描），
# 但引用溯源里会显示乱码文件名，观感很差 —— 所以在包根放一份说明，让评委三步自救。
ROOT_README_NAME = "UNZIP_README.txt"
ROOT_README_TEXT = """=== ecloud-agent 提交包 解压说明 ===

若解压后 data/docs/ 下中文文件名显示为乱码，说明你使用的解压工具未遵循
ZIP 的 UTF-8 文件名标志（bit 11）。请换用以下任一工具重新解压：

  ✅ Windows 资源管理器「解压全部」（Win10+ 已支持）
  ✅ 7-Zip / Bandizip / WinRAR
  ✅ PowerShell：Expand-Archive -Path ecloud-agent-submission.zip -DestinationPath .
  ✅ Python：
       python -c "import zipfile; zipfile.ZipFile('ecloud-agent-submission.zip').extractall('.')"

不推荐：老版本 Info-ZIP unzip（Git Bash / MSYS2 自带），它按本地编码解码文件名，
可能产生乱码。

ZIP 内部结构：
  app/       源代码
  data/      数据库 + 语料 + 模型缓存
  docs/      项目文档
  scripts/   启动/评测脚本
  tests/     自动化测试
  README.md  详细使用说明
"""


# --------------------------------------------------------------------- 过滤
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


# --------------------------------------------------------------------- 写入
def add_file(zf: ZipFile, source: Path, arcname: str) -> None:
    """写入单个文件，**显式**声明 UTF-8 文件名标志并补齐可执行权限。

    与 `zf.write(path, arcname)` 的区别：
      1. `flag_bits |= 0x800` 把"文件名是 UTF-8"这个意图写在代码里。
         **但要说清楚实测机制**（Python 3.14）：`ZipFile._open_to_write()` 写每个条目
         之前会把 `zinfo.flag_bits` 归零，随后 `_encodeFilenameFlags()` 只在文件名
         非 ASCII 时才补 bit 11。受控实测：中文名无论是否显式置位都是 0x0800，
         ASCII 名无论是否置位都是 0x0000 —— 即这一行是**冗余的意图声明**，
         真正保证该性质的是打包后的 `verify_zip()` 自检。
         仍然保留它：一是需求如此，二是它记录了"这里依赖 bit 11"这一前提，
         将来若有人改成手工拼 ZIP 头（绕过 `_open_to_write`），这行就会真正生效。
      2. `external_attr` 写入 Unix 权限位，并给 `*.sh` 置 `0o755`。
         为什么要"补"：本项目在 Windows 上开发，仓库里的 .sh 实测是 `666`
         （Windows 文件系统没有 Unix 可执行位），单纯"保留"等于什么都没留，
         Linux/macOS 评委解压后 `./scripts/start_api.sh` 会 Permission denied。
         用 `bash scripts/start_api.sh` 不受影响，但补上更稳妥。
      3. 用 `zf.open()` 流式写入而不是 `f.read()` 一次性读入：
         包里最大的单文件是 94MB 的 ONNX，避免打包时白占一份内存。

    `date_time` 低于 1980 会被 ZIP 格式拒绝，这里统一回退到 1980-01-01。
    """
    info = ZipInfo(filename=arcname)
    info.flag_bits |= UTF8_FLAG
    info.compress_type = ZIP_DEFLATED
    mtime = time.localtime(os.path.getmtime(source))[:6]
    info.date_time = mtime if mtime[0] >= 1980 else ZIP_EPOCH

    mode = os.stat(source).st_mode & 0xFFFF
    if source.suffix == ".sh":
        # 仓库里的 .sh 实测是 666（Windows 无 Unix 可执行位），直接置 0o755：
        # 用 `|= 0o111` 会得到 0o777（其他人也可写），对提交包过于宽松。
        mode = 0o755
    info.external_attr = mode << 16

    with open(source, "rb") as src, zf.open(info, "w") as dst:
        shutil.copyfileobj(src, dst, 1024 * 1024)


def add_text(zf: ZipFile, arcname: str, text: str) -> None:
    """把一段文本作为条目直接写进 ZIP（不是仓库里的磁盘文件）。

    内容按 UTF-8 编码写入。
    这里**不**去动 `flag_bits`：实测（Python 3.14）`ZipFile._open_to_write()` 在写
    每个条目时会先把 `zinfo.flag_bits` 归零，再由 `_encodeFilenameFlags()` **仅在文件名
    非 ASCII 时**补上 bit 11。也就是说：ASCII 文件名即使显式置位也会被清成 0x0000
    （实测确认），而 ASCII 名在任何代码页下解码结果都相同，本就不需要该标志。
    """
    info = ZipInfo(filename=arcname)
    info.compress_type = ZIP_DEFLATED
    info.date_time = time.localtime()[:6]
    info.external_attr = 0o644 << 16
    zf.writestr(info, text.encode("utf-8"))


# --------------------------------------------------------------------- 自检
def verify_zip(out: Path) -> tuple[int, list[str], list[str], list[str]]:
    """打包后自检：中文名要带 UTF-8 标志，.sh 要带可执行位。

    返回 (非 ASCII 条目数, 缺 UTF-8 标志的条目名, 抽查样本, 缺可执行位的 .sh)。
    这一步的意义：bit 11 一旦丢失，**只有一部分解压工具**会乱码，
    在 Windows 上很可能"自己测没事、评委那儿乱码"。自检把它变成确定结论。
    """
    with ZipFile(out) as zf:
        infos = zf.infolist()
        non_ascii = [i for i in infos if any(ord(c) > 127 for c in i.filename)]
        no_flag = [i.filename for i in non_ascii if not (i.flag_bits & UTF8_FLAG)]
        samples = [i.filename for i in non_ascii[:3]]
        noexec = [i.filename for i in infos
                  if i.filename.endswith(".sh") and not ((i.external_attr >> 16) & 0o111)]
    return len(non_ascii), no_flag, samples, noexec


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

    with ZipFile(out, "w", ZIP_DEFLATED) as zf:
        for p in files:
            add_file(zf, p, p.relative_to(ROOT).as_posix())
        # 根目录额外放一份解压说明（见 ROOT_README_TEXT 的注释说明用途）
        add_text(zf, ROOT_README_NAME, ROOT_README_TEXT)

    # ---------- 统计（一律以归档实际内容为准，避免"统计里漏了刚加进去的条目"）----------
    with ZipFile(out) as zf:
        infos = zf.infolist()

    by_top: dict[str, list[int]] = defaultdict(lambda: [0, 0])   # 顶层目录 -> [文件数, 字节]
    for i in infos:
        parts = i.filename.split("/")
        top = parts[0] if len(parts) > 1 else "(仓库根目录)"
        by_top[top][0] += 1
        by_top[top][1] += i.file_size

    model_infos = [i for i in infos
                   if f"{VECTOR_STORE_DIRNAME}/{VECTOR_KEEP_DIRNAME}/" in i.filename]
    model_bytes = sum(i.file_size for i in model_infos)
    model_ok = any(i.filename.endswith(".onnx") for i in model_infos)

    zip_bytes = out.stat().st_size
    raw_bytes = sum(i.file_size for i in infos)
    print(f"[OK] 已生成：{out}")
    print(f"     共 {len(infos)} 个文件，ZIP {human(zip_bytes)}（原始 {human(raw_bytes)}）")
    print("     --- 各顶层目录 ---")
    for top, (n, size) in sorted(by_top.items(), key=lambda kv: -kv[1][1]):
        print(f"       {top:<12} {n:>4} 个文件  {human(size)}")
    print("     --- 模型缓存 ---")
    print(f"       data/vector_store/{VECTOR_KEEP_DIRNAME}/  {len(model_infos)} 个文件  {human(model_bytes)}")
    if model_ok:
        print("       ✅ 含 model_optimized.onnx —— 评委解压后首次提问可直接用向量检索")
    else:
        print("       ❌ 未找到 .onnx 模型文件！评委环境将退化为 keyword-fallback，"
              "请先在本机跑一次问答把模型下载到 data/vector_store/models/")
    print(f"     --- 根目录说明 ---")
    print(f"       ✅ 已写入 {ROOT_README_NAME}（中文名乱码时的换工具指引）")

    # ---------- 文件名编码 + 权限自检 ----------
    n_nonascii, no_flag, samples, noexec = verify_zip(out)
    print("     --- 打包自检 ---")
    if no_flag:
        print(f"       ❌ {len(no_flag)} 个非 ASCII 条目缺少 UTF-8 标志（bit 11）：{no_flag[:3]}")
        print("          这些文件名在部分解压工具下会乱码，请检查 add_file() 是否被改动")
    else:
        print(f"       ✅ {n_nonascii} 个非 ASCII 文件名全部带 UTF-8 标志（bit 11 = 0x800）")
    for s in samples:
        print(f"          抽查：{s}")
    if noexec:
        print(f"       ❌ 以下 .sh 缺少可执行位：{noexec}")
    else:
        print("       ✅ 所有 .sh 已带可执行位（0o755），Linux/macOS 可直接 ./scripts/xxx.sh")

    print()
    print(f"     ⓘ 含 BGE 模型缓存，ZIP 约 {zip_bytes / 1024 / 1024:.0f}MB；"
          f"评委解压后首次提问可直接用向量检索")
    print("     ⓘ 未打包向量索引本体（chroma.sqlite3 与集合目录）——"
          "评委机器首次启动会用包内模型自动重建，无需联网")
    print("     ⓘ 已在包根写入 UNZIP_README.txt：万一评委的解压工具把中文名解成乱码，"
          "里面写了换工具指引")
    print("     ⓘ 实测中文名正常的解压方式：Python zipfile / PowerShell Expand-Archive / "
          "bsdtar / 资源管理器（Win10+）；")
    print("       老版 Info-ZIP unzip（Git Bash、MSYS2 自带）按本地编码解码、会乱码，不要用它解压提交包")

    if args.list:
        print("\n     --- 完整文件清单（含根目录说明）---")
        with ZipFile(out) as zf:
            for name in zf.namelist():
                print(f"       {name}")
    return 1 if (no_flag or noexec or not model_ok) else 0


if __name__ == "__main__":
    raise SystemExit(main())
