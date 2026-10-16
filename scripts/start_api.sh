#!/usr/bin/env bash
# 启动后端 API（唯一入口，从任意目录执行都可以）
#   bash scripts/start_api.sh            # 开发模式（热重载）
#   APP_ENV=prod bash scripts/start_api.sh   # 演示模式（无热重载）
set -euo pipefail

cd "$(dirname "$0")/.."                 # 关键：锚定仓库根，否则 import app 会失败
export PYTHONUTF8=1                     # 关键：Windows 控制台 gbk 打印中文/emoji 会崩
export PYTHONIOENCODING=utf-8
# HuggingFace 镜像：fastembed 首次运行需下载 BGE-small-zh-v1.5（约 95MB），
# 国内直连 hf.co 会失败并静默降级为关键词检索 —— 这里统一走国内镜像。
# 已有自建镜像/代理时，用 HF_ENDPOINT=你的地址 bash scripts/start_api.sh 覆盖。
export HF_ENDPOINT="${HF_ENDPOINT:-https://hf-mirror.com}"

# 选解释器：优先项目 venv（Windows / Unix 两种布局），再退回 PATH
PY="./.venv/Scripts/python.exe"
[ -x "$PY" ] || PY="./.venv/bin/python"
[ -x "$PY" ] || PY="$(command -v python3 || command -v python || true)"
if [ -z "${PY:-}" ]; then
  echo "[错误] 找不到 Python 解释器，也没有 .venv。请先：python -m venv .venv && pip install -r requirements.txt"
  exit 1
fi

PORT="${API_PORT:-8000}"
HOST="${API_HOST:-0.0.0.0}"

# 端口占用预检查：比让 uvicorn 抛 "address already in use" 友好得多
"$PY" - "$HOST" "$PORT" <<'PYEOF' || exit 1
import socket, sys
host, port = sys.argv[1], int(sys.argv[2])
probe_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try:
    s.bind((probe_host, port))
except OSError:
    print(f"[错误] 端口 {port} 已被占用。请关闭占用进程，或用 API_PORT=8001 bash scripts/start_api.sh")
    sys.exit(1)
finally:
    s.close()
print(f"[就绪] 端口 {port} 可用")
PYEOF

RELOAD=""
if [ "${APP_ENV:-dev}" != "prod" ]; then
  RELOAD="--reload"
fi

echo "------------------------------------------------------------"
echo " 后端启动中  http://127.0.0.1:${PORT}"
echo " 接口文档    http://127.0.0.1:${PORT}/docs"
echo " 自检        curl http://127.0.0.1:${PORT}/health"
echo "------------------------------------------------------------"

exec "$PY" -m uvicorn app.main:app --host "$HOST" --port "$PORT" $RELOAD
