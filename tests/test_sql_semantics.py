"""单表统计口径回归：用独立参考SQL核对实际生成SQL的执行结果。"""
import asyncio
import json
import math
import sqlite3
from pathlib import Path

import pytest

from app.core.config import BASE_DIR, settings
from app.core.trace import Trace
from app.services import nl2sql

# 定义参考文件路径
REF_FILE = BASE_DIR / 'data/eval/sql_single_table_acceptance_20261017/reference_cases.json'

# 如果文件不存在，直接跳过整个测试模块，避免 pytest 收集阶段中断
if not REF_FILE.exists():
    pytest.skip(f"缺少测试依赖数据文件: {REF_FILE}，跳过该测试模块", allow_module_level=True)

# 只有文件存在时才去读取
CASES = json.loads(REF_FILE.read_text(encoding='utf-8'))['cases']


def _normalize(rows, ordered=False):
    converted = [list(r) for r in rows]
    return converted if ordered else sorted(converted, key=repr)


@pytest.mark.parametrize('case', CASES, ids=lambda c: c['id'])
def test_single_table_matches_independent_reference(case, monkeypatch):
    monkeypatch.setattr(settings, 'mock_llm', True)
    with sqlite3.connect(Path(settings.db_path).resolve().as_uri() + '?mode=ro', uri=True) as connection:
        expected = _normalize(connection.execute(case['reference_sql']).fetchall(), case['order_required'])
    response = asyncio.run(nl2sql.query(case['question'], Trace(question=case['question'])))
    assert response['error'] is None
    assert response['need_clarification'] is False
    assert response['sql']
    actual = _normalize(response['sql_result']['rows'], case['order_required'])
    assert len(actual) == len(expected)
    for actual_row, expected_row in zip(actual, expected):
        assert len(actual_row) == len(expected_row)
        for value, reference in zip(actual_row, expected_row):
            if isinstance(value, (float, int)) and isinstance(reference, (float, int)):
                assert math.isclose(value, reference, rel_tol=1e-9, abs_tol=1e-6)
            else:
                assert value == reference