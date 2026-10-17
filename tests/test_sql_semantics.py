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

CASES = json.loads(
    (BASE_DIR / 'data/eval/sql_single_table_acceptance_20261017/reference_cases.json').read_text(encoding='utf-8')
)['cases']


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
