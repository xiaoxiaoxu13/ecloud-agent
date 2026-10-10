"""语义层解析（A 维护）—— 把口语化表达翻译成标准指标 / 字段 / 时间范围。

对外三个核心函数：
- `resolve_metric(term)`      -> 标准指标名，如 '营收' -> '销售额'
- `resolve_alias(alias)`      -> 标准字段名 'table.column'，如 '营收' -> 'sales.amount'
- `parse_time_range(question)` -> (start_date, end_date)，如 '2024年1月' -> ('2024-01-01', '2024-01-31')

另提供便于调用的辅助：
- `resolve(question)`  一次给出 matched_metric / matched_alias / time_range / metric_formula
- `metric_formulas()`  指标 -> 计算公式 的映射，如 '销售额' -> 'SUM(sales.amount)'
- `alias_mapping()`    别名 -> 'table.column' 的完整映射（调试/展示用）

数据来源：data/schema_description.json（由 scripts/init_data.py 生成）。
**本模块复用 app/services/semantic.py 的加载逻辑，不重复解析 JSON** ——
否则两个模块各自维护一份别名表，早晚会漂移（例如改表结构时只更新了一处）。
"""

import calendar
import re
from datetime import date, timedelta
from functools import lru_cache
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.core.logging_setup import get_logger
from app.services import semantic

logger = get_logger(__name__)

# --------------------------------------------------------------------- 中文数字
_CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7,
           "八": 8, "九": 9, "十": 10, "1": 1, "2": 2, "3": 3, "4": 4}

# --------------------------------------------------------------------- 时间表达
# [P0] 年份统一放宽为任意四位 `\d{4}`（原为写死的 `20\d{2}`）。
# 这几条只用于 `semantic_resolve` 的**可解释性输出**（trace 里记录解析出的时间范围），
# 但必须与 nl2sql 的取值口径保持一致 —— 否则会出现
# "SQL 按 1999 年过滤、trace 却显示 time_range=None" 的自相矛盾。
# 再加数字边界 `(?<!\d)…(?!\d)`：放宽成 `\d{4}` 后，"12345年" 会被截取后四位当成年份，
# 边界保护把这种误匹配挡掉（与 nl2sql 的写法保持一致）。
_RANGE_MONTH_RE = re.compile(
    r"(?<!\d)(\d{4})(?!\d)\s*年\s*(\d{1,2})\s*月\s*[-~—至到]\s*(\d{1,2})\s*月"
)
_QUARTER_RE = re.compile(
    r"(?:(?<!\d)(\d{4})(?!\d)\s*年?\s*)?(?:第\s*)?([一二三四1234])\s*季度"
    r"|(?<!\d)(\d{4})(?!\d)\s*[Qq]([1-4])"
)
_HALF_YEAR_RE = re.compile(r"(?:(?<!\d)(\d{4})(?!\d)\s*年)?\s*(上|下|前|后)\s*半年")
_MONTH_RE = re.compile(r"(?<!\d)(\d{4})(?!\d)\s*[-/年]\s*(\d{1,2})\s*月?")
_YEAR_RE = re.compile(r"(?<!\d)(\d{4})(?!\d)\s*年")
_RECENT_DAYS_RE = re.compile(r"(?:最近|近|过去|前)\s*(\d{1,3})\s*(?:天|日)")
_MONTH_WORDS = (("上个月", -1), ("上月", -1), ("这个月", 0), ("本月", 0),
                ("当月", 0), ("下个月", 1), ("下月", 1))
_QUARTER_WORDS = (("上个季度", -1), ("上季度", -1), ("这个季度", 0), ("本季度", 0),
                  ("当季", 0), ("下个季度", 1), ("下季度", 1))
_YEAR_WORDS = (("去年", -1), ("上一年", -1), ("今年", 0), ("本年", 0),
               ("当年", 0), ("明年", 1), ("下一年", 1))
_RECENT_WEEK_WORDS = ("最近一周", "近一周", "过去一周", "最近7天", "近7天")


# --------------------------------------------------------------------- 内部索引
@lru_cache(maxsize=1)
def _metric_index() -> Dict[str, Dict[str, Any]]:
    """口语词 -> 指标定义。标准名优先，别名次之（避免"别名把标准名顶掉"）。"""
    index: Dict[str, Dict[str, Any]] = {}
    metrics = semantic.load()["metrics"]
    for metric in metrics:                      # ① 标准名先占位
        label = metric.get("label")
        if label:
            index[str(label)] = metric
    for metric in metrics:                      # ② 别名只补空缺
        for alias in metric.get("aliases") or []:
            if alias:
                index.setdefault(str(alias), metric)
    return index


@lru_cache(maxsize=1)
def _alias_index() -> Dict[str, str]:
    """别名/中文名 -> 'table.column'（复用 semantic.load 已解析好的 column_alias）。"""
    return {
        str(label): f"{table}.{column}"
        for label, (table, column) in semantic.load()["column_alias"].items()
    }


def _longest_contained(text: str, terms: Iterable[str]) -> Optional[str]:
    """在 text 里找**最长**的命中词（"销售额" 要赢过 "销售" 这种短词）。"""
    best: Optional[str] = None
    for term in terms:
        if not term:
            continue
        term = str(term)
        if term in text and (best is None or len(term) > len(best)):
            best = term
    return best


# --------------------------------------------------------------------- 对外：指标 / 别名
def resolve_metric(term: str) -> Optional[str]:
    """返回标准指标名；找不到返回 None。

    传入整句也可以（会做最长匹配扫描）：
        resolve_metric("营收")                        -> "销售额"
        resolve_metric("查一下2024年1月的销售额")        -> "销售额"
    """
    if not term:
        return None
    text = str(term).strip()
    index = _metric_index()
    if text in index:                            # ① 传进来的就是那个词
        return str(index[text].get("label"))
    hit = _longest_contained(text, index.keys())  # ② 从整句里找
    return str(index[hit].get("label")) if hit else None


def resolve_alias(alias: str) -> Optional[str]:
    """返回标准字段名（table.column）；找不到返回 None。

        resolve_alias("营收")     -> "sales.amount"
        resolve_alias("大区")     -> "sales.region"
    """
    if not alias:
        return None
    text = str(alias).strip()
    index = _alias_index()
    if text in index:
        return index[text]
    hit = _longest_contained(text, index.keys())
    return index[hit] if hit else None


def metric_formulas() -> Dict[str, str]:
    """指标 -> 计算公式 的映射（需求里的第 2 个映射）。"""
    return {
        str(metric.get("label")): str(metric.get("formula") or "")
        for metric in semantic.load()["metrics"]
        if metric.get("label")
    }


def resolve_metric_formula(term: str) -> Optional[str]:
    """返回指标的计算公式，如 'SUM(sales.amount)'。"""
    metric_name = resolve_metric(term)
    return metric_formulas().get(metric_name) if metric_name else None


def alias_mapping() -> Dict[str, str]:
    """别名 -> 'table.column' 的完整映射（调试/展示用）。"""
    return dict(_alias_index())


def metric_mapping() -> Dict[str, str]:
    """口语词（含别名）-> 标准指标名 的完整映射（调试/展示用）。"""
    return {term: str(metric.get("label")) for term, metric in _metric_index().items()}


# --------------------------------------------------------------------- 对外：时间范围
def _month_bounds(year: int, month: int) -> Tuple[date, date]:
    return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])


def _quarter_bounds(year: int, quarter: int) -> Tuple[date, date]:
    start_month = (quarter - 1) * 3 + 1
    end_month = start_month + 2
    return date(year, start_month, 1), date(year, end_month, calendar.monthrange(year, end_month)[1])


def _shift_months(reference: date, delta: int) -> date:
    """按月平移，返回目标月的 1 号（跨年也正确）。"""
    total = reference.year * 12 + (reference.month - 1) + delta
    return date(total // 12, total % 12 + 1, 1)


def _quarter_of(month: int) -> int:
    return (month - 1) // 3 + 1


def parse_time_range(question: str, today: Optional[date] = None) -> Optional[Tuple[str, str]]:
    """把问题里的时间表达解析成 (start_date, end_date)，**闭区间**，ISO 格式。

    支持（相对表达以 today 为基准，默认今天）：
        2024年1月 / 2024-01 / 2024/1      -> 该月首末日
        2024年1月至3月                     -> 跨月区间
        2024年                             -> 全年
        2024年第一季度 / Q1 / 第一季度        -> 该季度
        2024年上半年 / 下半年                -> 半年度
        本月 / 上个月 / 下个月               -> 相对月份
        本季度 / 上季度 / 下季度             -> 相对季度
        今年 / 去年 / 明年                   -> 相对年份
        最近7天 / 近30天                     -> 滚动窗口
    解析不出返回 None（不猜）。
    """
    if not question:
        return None
    text = str(question)
    ref = today or date.today()

    # ① 显式跨月区间：2024年1月至3月
    match = _RANGE_MONTH_RE.search(text)
    if match:
        year, start_month, end_month = int(match.group(1)), int(match.group(2)), int(match.group(3))
        if 1 <= start_month <= 12 and 1 <= end_month <= 12 and start_month <= end_month:
            start, _ = _month_bounds(year, start_month)
            _, end = _month_bounds(year, end_month)
            return start.isoformat(), end.isoformat()

    # ② 滚动窗口：最近 N 天
    match = _RECENT_DAYS_RE.search(text)
    if match:
        days = max(1, int(match.group(1)))
        return (ref - timedelta(days=days - 1)).isoformat(), ref.isoformat()
    if any(word in text for word in _RECENT_WEEK_WORDS):
        return (ref - timedelta(days=6)).isoformat(), ref.isoformat()

    # ③ 季度（含 Q1 写法）—— 必须排在"年月"之前，"2024年1季度"才不会被误判
    match = _QUARTER_RE.search(text)
    if match:
        if match.group(1) or match.group(2):
            year = int(match.group(1)) if match.group(1) else ref.year
            quarter = _CN_NUM.get(match.group(2), 0)
        else:
            year = int(match.group(3)) if match.group(3) else ref.year
            quarter = int(match.group(4))
        if 1 <= quarter <= 4:
            start, end = _quarter_bounds(year, quarter)
            return start.isoformat(), end.isoformat()

    # ④ 上/下半年
    match = _HALF_YEAR_RE.search(text)
    if match:
        year = int(match.group(1)) if match.group(1) else ref.year
        first_half = match.group(2) in ("上", "前")
        if first_half:
            return date(year, 1, 1).isoformat(), date(year, 6, 30).isoformat()
        return date(year, 7, 1).isoformat(), date(year, 12, 31).isoformat()

    # ⑤ 具体年月：2024年1月 / 2024-01 / 2024/1
    match = _MONTH_RE.search(text)
    if match:
        year, month = int(match.group(1)), int(match.group(2))
        if 1 <= month <= 12:
            start, end = _month_bounds(year, month)
            return start.isoformat(), end.isoformat()

    # ⑥ 整年：2024年
    match = _YEAR_RE.search(text)
    if match:
        year = int(match.group(1))
        return date(year, 1, 1).isoformat(), date(year, 12, 31).isoformat()

    # ⑦ 相对月份
    for word, delta in _MONTH_WORDS:
        if word in text:
            anchor = _shift_months(ref, delta)
            start, end = _month_bounds(anchor.year, anchor.month)
            return start.isoformat(), end.isoformat()

    # ⑧ 相对季度
    for word, delta in _QUARTER_WORDS:
        if word in text:
            quarter = _quarter_of(ref.month) + delta
            year = ref.year
            if quarter < 1:
                year, quarter = year - 1, quarter + 4
            elif quarter > 4:
                year, quarter = year + 1, quarter - 4
            start, end = _quarter_bounds(year, quarter)
            return start.isoformat(), end.isoformat()

    # ⑨ 相对年份
    for word, delta in _YEAR_WORDS:
        if word in text:
            year = ref.year + delta
            return date(year, 1, 1).isoformat(), date(year, 12, 31).isoformat()

    return None


# --------------------------------------------------------------------- 合并入口（给 Agent 用）
def resolve(question: str, today: Optional[date] = None) -> Dict[str, Any]:
    """一次解析出指标 / 字段 / 时间范围，供 trace 记录与调试。

    任何单项解析失败都只是返回 None，**不抛异常**（调用方无需 try/except，
    但仍建议包一层，保持"永远不中断主流程"的约定）。
    """
    metric_name = resolve_metric(question)
    alias = resolve_alias(question)
    time_range = parse_time_range(question, today)
    return {
        "matched_metric": metric_name,
        "matched_alias": alias,
        "time_range": list(time_range) if time_range else None,
        "metric_formula": metric_formulas().get(metric_name) if metric_name else None,
    }
