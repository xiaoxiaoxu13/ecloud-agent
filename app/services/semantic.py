"""语义层读取（A 维护）—— 数据库语义的**唯一入口**。

为什么单独抽一层：NL2SQL 需要它做 Schema Linking，Agent 需要它判断"问题里有没有
真实的数据范围"（人名/地区/产品/枚举值），评测脚本也可能需要它。
两处各自硬编码表名列名，是这类项目最常见的漂移源。

数据来源：data/schema_description.json（由 scripts/init_data.py 生成）。
注意字段名是 table_name / chinese_name / aliases / business_metrics —— 加新表新列时
只需要改 init_data.py，本模块与 NL2SQL/Agent 自动跟着变。
"""

from functools import lru_cache
import re
from typing import Any, Dict, List, Tuple

from app.services import sql_engine

# 年份放宽为任意四位 + 数字边界：避免"12345年"被截取成 2345 年（见鲁棒性测试报告）
_YEAR_PATTERN = re.compile(r"(?<!\d)\d{4}(?!\d)\s*年")

# 分组意图触发词：只有明确的"拆分"语气才做 GROUP BY
GROUP_MARKERS: Tuple[str, ...] = ("按", "各", "分", "每", "排名", "排行", "对比", "top", "最高", "最低")

# 维度中文触发词 -> 列名（列自身的中文名/同义词会从语义层动态补进来）
DIMENSION_HINTS: Dict[str, Tuple[str, ...]] = {
    "region": ("地区", "区域", "大区"),
    "product_name": ("产品", "商品", "品类", "产品线"),
    "salesperson": ("销售员", "业务员", "销售人", "谁", "人员"),
    "month": ("月份", "月度", "每月", "各月", "按月", "逐月"),
    "department": ("部门",),
    "position": ("职位", "岗位"),
    "name": ("员工姓名", "姓名"),
}

# 取值索引里不作为"数据范围"的列（时间类另由正则处理）
_SKIP_VALUE_COLUMNS = {"month", "hire_date"}


@lru_cache(maxsize=1)
def load() -> Dict[str, Any]:
    """归一化语义层：tables / column_alias / metrics / enums。"""
    desc = sql_engine.get_schema_description() or {}
    tables: Dict[str, Dict[str, Any]] = {}
    column_alias: Dict[str, Tuple[str, str]] = {}
    enums: Dict[str, List[str]] = {}

    for table in desc.get("tables", []):
        name = table.get("table_name") or table.get("name") or ""
        if not name:
            continue
        cols: Dict[str, Dict[str, Any]] = {}
        for col in table.get("columns", []):
            col_name = col.get("name") or ""
            if not col_name:
                continue
            cols[col_name] = col
            for label in [col.get("chinese_name"), *(col.get("aliases") or [])]:
                if label and len(str(label)) >= 2:
                    column_alias.setdefault(str(label), (name, col_name))
            if col.get("enum"):
                enums[f"{name}.{col_name}"] = [str(v) for v in col["enum"]]
        tables[name] = {
            "name": name,
            "chinese_name": table.get("chinese_name") or name,
            "description": table.get("description") or "",
            "columns": cols,
        }

    metrics: List[Dict[str, Any]] = []
    for metric in desc.get("business_metrics", []):
        label = metric.get("metric") or ""
        if not label:
            continue
        metrics.append({
            "label": label,
            "aliases": [str(a) for a in (metric.get("aliases") or [])],
            "table": metric.get("table") or "",
            "column": metric.get("column"),
            "formula": str(metric.get("formula") or ""),
            "default_where": [str(w) for w in (metric.get("default_where") or [])],
            "description": metric.get("description") or "",
        })

    return {"tables": tables, "column_alias": column_alias, "metrics": metrics, "enums": enums}


@lru_cache(maxsize=1)
def values() -> Dict[str, List[str]]:
    """各文本列的真实取值：表.列 -> [值...]。

    用途：判断"问题里出现的人名/地区/产品/状态"是不是数据库里真实存在的取值
    （比维护同义词表可靠得多，且新增数据后自动生效）。
    """
    index: Dict[str, List[str]] = {}
    for table in load()["tables"].values():
        tname = table["name"]
        for col_name, col in table["columns"].items():
            if (col.get("type") or "").upper() not in ("TEXT", ""):
                continue
            if col_name in _SKIP_VALUE_COLUMNS:
                continue
            result = sql_engine.execute(
                f'SELECT DISTINCT "{col_name}" FROM "{tname}" WHERE "{col_name}" IS NOT NULL LIMIT 50'
            )
            vals = [str(r[0]) for r in result.get("rows", []) if r and r[0] is not None]
            if vals:
                index[f"{tname}.{col_name}"] = vals
    return index


def dimension_labels(column: str) -> Tuple[str, ...]:
    """某列的全部中文触发词（预置提示词 + 语义层里的中文名/同义词）。"""
    labels: List[str] = list(DIMENSION_HINTS.get(column, ()))
    for table in load()["tables"].values():
        col = table["columns"].get(column)
        if col:
            labels += [col.get("chinese_name") or "", *(col.get("aliases") or [])]
    return tuple(str(x) for x in labels if x and len(str(x)) >= 2)


def matched_values(question: str) -> Dict[str, str]:
    """问题里命中的真实取值：{表.列: 值}。"""
    hits: Dict[str, str] = {}
    for key, vals in values().items():
        for value in vals:
            if value and value in question:
                hits[key] = value
                break
    return hits


def has_data_scope(question: str) -> bool:
    """问题里是否给出了**具体的数据范围**（用于区分"查数据"与"问制度/口径"）。

    注意：这里**只认维度类词**（地区/产品/销售员/月份…）+ 库里真实存在的取值 + 年份，
    不能把语义层里指标列的中文名/同义词算进来 —— 例如 salesperson 的同义词含"销售"，
    而"销**售额**是多少"里恰好有"销售"，若一并匹配就会把"没给口径"误判成"给了范围"。
    """
    if _YEAR_PATTERN.search(question):
        return True
    if matched_values(question):
        return True
    for column in DIMENSION_HINTS:
        for label in DIMENSION_HINTS[column]:
            if label in question:
                return True
    return False
