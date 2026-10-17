"""引用上下文不得丢掉“超出部分”所指的额度。"""
import pytest

from app.core.config import BASE_DIR
from app.services import rag


@pytest.mark.parametrize('question, expected_value', [
    ('单次差旅费报销总额上限是多少？', '5000'),
    ('一线城市住宿费每晚最多报销多少？', '600'),
    ('二线城市住宿费每晚最多报销多少？', '450'),
])
def test_expense_context_preserves_applicable_total_limit(question, expected_value):
    source=(BASE_DIR/'data/docs/差旅费管理制度.md').read_text(encoding='utf-8-sig')
    content=source.split('## 报销标准',1)[1].split('## 报销流程',1)[0].strip()
    tokens=rag._tokenize(question)
    for formatter, limit in ((rag._answer_context,300),(rag._best_sentence,200)):
        excerpt=formatter(content,tokens)
        assert expected_value in excerpt
        assert '双签' in excerpt
        assert '单次差旅费报销总额上限' in excerpt and '5000' in excerpt
        assert len(excerpt)<=limit
