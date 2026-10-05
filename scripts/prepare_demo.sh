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
if [ -z "${PY:-}" ]; then
  echo "[错误] 找不到 Python 解释器，也没有 .venv"
  exit 1
fi

echo "=============== 演示环境自检 ==============="
FAIL=0

echo "[1/6] 重建数据层（数据库 + 语义层 + 文档 + 评测集）..."
if "$PY" scripts/init_data.py > init_out.log 2>&1; then
  grep -E "^\[OK\]" init_out.log | sed 's/^/      /'
else
  echo "      [失败] 数据层初始化失败，详情："; tail -8 init_out.log; FAIL=1
fi
rm -f init_out.log

echo "[2/6] 应用启动自检（config / import / 字段完整性）..."
if "$PY" -c "
from app.core.config import settings
import app.main
assert settings.llm_base_url and settings.llm_model and settings.db_path, 'settings 字段缺失'
print('      OK：LLM 模式 =', 'MOCK（未配 Key，回答是占位文本）' if settings.is_mock_llm else '真实调用')
"; then :; else echo "      [失败] 应用无法导入（先检查 app/core/config.py 是否有 settings = Settings()）"; FAIL=1; fi

echo "[3/6] 依赖就绪检查..."
"$PY" -c "
import importlib.util
need = ['fastapi','uvicorn','pydantic','pydantic_settings','httpx','requests','streamlit','pandas','pytest']
opt  = ['sqlalchemy','duckdb','pypdf','rank_bm25','jieba','chromadb','faiss']
miss = [m for m in need if importlib.util.find_spec(m) is None]
print('      OK：核心依赖齐全' if not miss else f'      [失败] 缺少核心依赖: {miss}')
print('      可选（B/C 用）:', ', '.join(m for m in opt if importlib.util.find_spec(m)) or '无')
raise SystemExit(1 if miss else 0)
" || FAIL=1

echo "[4/6] 运行测试套件..."
"$PY" -m pytest -q > pytest_out.log 2>&1
PYTEST_CODE=$?
tail -3 pytest_out.log | sed 's/^/      /'
if [ "$PYTEST_CODE" != "0" ]; then echo "      [失败] 测试未通过"; FAIL=1; fi
rm -f pytest_out.log

echo "[5/6] 数据与语义层检查..."
"$PY" -c "
from pathlib import Path
from app.core.config import settings
from app.services.semantic import load
from app.services.sql_engine import list_tables, execute
tables = list_tables()
docs = list(Path(settings.docs_dir).glob('*.md'))
sem = load()
print('      数据库表:', tables or '无')
print('      知识库文档:', len(docs), '篇')
print('      语义层表:', list(sem['tables']), '| 业务指标:', [m['label'] for m in sem['metrics']])
r = execute('SELECT COUNT(*) FROM sales')
print('      sales 行数:', r['rows'][0][0] if r['rows'] else '查询失败')
assert tables and docs and sem['metrics'], '数据或语义层未就绪'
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
  echo " 演示问题（取自 data/eval/questions.jsonl）："
  echo "   1) 查询2024年1月的销售额                     （问数：明细 + 合计）"
  echo "   2) 销售冠军是谁                              （问数：口径过滤，只算已完成订单）"
  echo "   3) 差旅费报销上限是多少？                     （单文档 RAG + 引用溯源）"
  echo "   4) 查询张伟的销售额，并总结他的成功方法论        （混合查询）"
  echo "   5) 销售额是多少                              （澄清反问）"
  echo " 量化成绩：python scripts/run_eval.py"
else
  echo " 自检存在问题 ❌ 请先按上面的 [失败] 项修复"
fi
echo "==========================================="
exit $FAIL
