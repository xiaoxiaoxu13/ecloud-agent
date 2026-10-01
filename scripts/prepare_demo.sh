#!/usr/bin/env bash
# 演示前一键自检（Day6/答辩当天只跑这一条）
#   bash scripts/prepare_demo.sh
set -uo pipefail

cd "$(dirname "$0")/.."
export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

PY="./.venv/Scripts/python.exe"
[ -x "$PY" ] || PY="./.venv/bin/python"
[ -x "$PY" ] || PY="$(command -v python3 || command -v python || true)"

echo "=============== 演示环境自检 ==============="
FAIL=0

echo "[1/6] 重建演示数据库..."
if "$PY" scripts/seed_db.py > seed_out.log 2>&1; then
  grep -E '"(total_rows|completed_orders|total_sales)"' seed_out.log | sed 's/^/      /'
  echo "      OK：data/db/demo.sqlite 已重建"
else
  echo "      [失败] 造数失败，详情："; tail -5 seed_out.log; FAIL=1
fi
rm -f seed_out.log

echo "[2/6] 应用启动自检（config / import / 字段完整性）..."
if "$PY" -c "
from app.core.config import settings
import app.main
assert settings.llm_base_url and settings.llm_model, 'settings 字段缺失'
print('      OK：LLM 模式 =', 'MOCK（未配 Key）' if settings.is_mock_llm else '真实调用')
"; then :; else echo "      [失败] 应用无法导入"; FAIL=1; fi

echo "[3/6] 依赖就绪检查..."
"$PY" -c "
import importlib
need = ['fastapi','uvicorn','pydantic','pydantic_settings','httpx','requests','streamlit','pandas','pytest']
opt  = ['sqlalchemy','duckdb','pypdf','rank_bm25','jieba','chromadb','faiss']
miss = [m for m in need if importlib.util.find_spec(m) is None]
print('      OK：核心依赖齐全' if not miss else f'      [失败] 缺少核心依赖: {miss}')
print('      可选（B/C 用）:', ', '.join(m for m in opt if importlib.util.find_spec(m)) or '无')
raise SystemExit(1 if miss else 0)
" || FAIL=1

echo "[4/6] 运行测试套件..."
if "$PY" -m pytest -q 2>&1 | tail -3; then :; else echo "      [失败] 测试未通过"; FAIL=1; fi

echo "[5/6] 数据检查..."
"$PY" -c "
from app.core.config import settings
from app.services.sql_engine import list_tables, execute
from pathlib import Path
tables = list_tables()
docs = list(Path(settings.docs_dir).glob('*.md'))
print('      数据库表:', tables or '无')
print('      知识库文档:', len(docs), '篇')
r = execute('SELECT COUNT(*) FROM sales_orders WHERE status=\'已完成\'')
print('      已完成订单:', r['rows'][0][0] if r['rows'] else '查询失败')
assert tables and docs, '数据未就绪'
" || FAIL=1

echo "[6/6] LLM 连通性（仅在配置了 Key 时测试）..."
"$PY" -c "
import asyncio
from app.core.config import settings
from app.services.llm import chat
if settings.is_mock_llm:
    print('      跳过：当前为 MOCK 模式（.env 未配置 LLM_API_KEY）')
else:
    text = asyncio.run(chat([{'role':'user','content':'回复两个字：正常'}]))
    print('      OK：', text[:40].replace(chr(10),' '))
" || FAIL=1

echo "==========================================="
if [ "$FAIL" = "0" ]; then
  echo " 自检通过 ✅  接下来：bash scripts/start_api.sh  然后  bash scripts/start_ui.sh"
  echo " 演示三件套："
  echo "   1) 2024年1月销售额是多少"
  echo "   2) 差旅费报销上限是多少"
  echo "   3) 按销售数据分析规范，2024年各地区的销售额排名是怎样的"
  echo "   4) 业绩怎么样          （演示澄清反问）"
else
  echo " 自检存在问题 ❌ 请先按上面的 [失败] 项修复"
fi
echo "==========================================="
exit $FAIL
