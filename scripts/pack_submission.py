"""打包初赛提交 ZIP，排除敏感/运行时文件。"""
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "ecloud-agent-submission.zip"

INCLUDE = ["app", "data", "docs", "scripts", "tests"]
INCLUDE_FILES = [
    "requirements.txt", "requirements.lock.txt",
    "requirements-ml.txt", "requirements-dev.txt",
    "README.md", ".env.example", "pyproject.toml", "conftest.py",
]

EXCLUDE_PARTS = {".venv", ".git", "__pycache__", "logs", "traces", "vector_store", "_bench"}
EXCLUDE_SUFFIX = {".pyc", ".pyo"}


def should_exclude(p: Path) -> bool:
    if p.suffix in EXCLUDE_SUFFIX:
        return True
    return any(part in EXCLUDE_PARTS for part in p.parts)


def main():
    if OUT.exists():
        OUT.unlink()
    count = 0
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as zf:
        for item in INCLUDE:
            base = ROOT / item
            if not base.exists():
                continue
            if base.is_file():
                if not should_exclude(base):
                    zf.write(base, base.relative_to(ROOT))
                    count += 1
            else:
                for p in base.rglob("*"):
                    if p.is_file() and not should_exclude(p):
                        zf.write(p, p.relative_to(ROOT))
                        count += 1
        for f in INCLUDE_FILES:
            p = ROOT / f
            if p.exists() and not should_exclude(p):
                zf.write(p, p.relative_to(ROOT))
                count += 1
    size_mb = OUT.stat().st_size / 1024 / 1024
    print(f"[OK] 已生成：{OUT}")
    print(f"     共 {count} 个文件，{size_mb:.2f} MB")


if __name__ == "__main__":
    main()