#!/usr/bin/env bash
# 启动 Streamlit 前端（唯一入口）
set -euo pipefail

cd "$(dirname "$0")/.."
export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

PY="./.venv/Scripts/python.exe"
[ -x "$PY" ] || PY="./.venv/bin/python"
[ -x "$PY" ] || PY="$(command -v python3 || command -v python || true)"
if [ -z "${PY:-}" ]; then
  echo "[错误] 找不到 Python 解释器，也没有 .venv。"
  exit 1
fi

PORT="${UI_PORT:-8501}"
export API_BASE="${API_BASE:-http://127.0.0.1:${API_PORT:-8000}}"

echo "------------------------------------------------------------"
echo " 前端启动中  http://127.0.0.1:${PORT}"
echo " 后端地址    ${API_BASE}   （如后端未启动，页面会给出提示）"
echo "------------------------------------------------------------"

exec "$PY" -m streamlit run app/frontend/streamlit_app.py \
  --server.port "$PORT" \
  --server.headless true \
  --browser.gatherUsageStats false
