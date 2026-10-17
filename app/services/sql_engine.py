"""SQL 执行引擎（A 维护 —— B 专注于"生成 SQL"，执行/安全/限流统一走这里）。

提供：
- execute(): 只读、限行、限时地执行 SELECT/WITH，返回契约里的 sql_result 结构
- get_schema_description(): 读 data/schema_description.json（中文别名/枚举/示例）
- list_tables(): 给 Schema Linking 用

安全约束（演示与评测都必需）：
- 只允许 SELECT / WITH 开头；出现写操作关键字直接拒绝
- 以 sqlite 只读模式打开（file:...?mode=ro），物理上写不进去
- 自动补 LIMIT，避免 SELECT * 拉爆内存导致演示卡死
"""

import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.core.config import settings
from app.core.logging_setup import get_logger

logger = get_logger(__name__)

_WRITE_PATTERN = re.compile(
    r"\b(insert|update|delete|drop|alter|create|attach|detach|pragma|vacuum|grant|revoke)\b",
    re.IGNORECASE,
)
_LIMIT_PATTERN = re.compile(r"\blimit\b\s+\d+", re.IGNORECASE)


class SqlExecutionError(Exception):
    pass


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (int, float, str, bool)):
        return value
    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", errors="replace")
    return str(value)


def list_tables(db_path: Optional[str] = None) -> List[str]:
    path = Path(db_path or settings.db_path)
    if not path.exists():
        return []
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as conn:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    return [r[0] for r in rows]


def describe_table(table: str, db_path: Optional[str] = None) -> List[Dict[str, str]]:
    path = Path(db_path or settings.db_path)
    if not path.exists():
        return []
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as conn:
        rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    return [{"name": r[1], "type": r[2]} for r in rows]


def get_schema_description() -> Dict[str, Any]:
    path = Path(settings.schema_file)
    if not path.exists():
        logger.warning("schema 描述文件不存在: %s", path)
        return {"tables": []}
    import json

    return json.loads(path.read_text(encoding="utf-8"))


def guard_sql(sql: str) -> str:
    """校验并规范化 SQL；不合法直接抛 SqlExecutionError。"""
    cleaned = (sql or "").strip().rstrip(";").strip()
    if not cleaned:
        raise SqlExecutionError("SQL 为空")

    lowered = cleaned.lower()
    if not (lowered.startswith("select") or lowered.startswith("with")):
        raise SqlExecutionError("只允许 SELECT / WITH 查询")

    hit = _WRITE_PATTERN.search(cleaned)
    if hit:
        # 去掉字符串字面量后再判断，避免把 WHERE note='delete' 误杀
        without_literals = re.sub(r"'[^']*'", "''", cleaned)
        if _WRITE_PATTERN.search(without_literals):
            raise SqlExecutionError(f"检测到写操作关键字，已拒绝: {hit.group(0)}")
        cleaned = without_literals.join([]) or cleaned  # 保留原 SQL

    if len(cleaned) > 4000:
        raise SqlExecutionError("SQL 过长（>4000 字符）")
    return cleaned


def execute(
    sql: str,
    db_path: Optional[str] = None,
    max_rows: Optional[int] = None,
    timeout_s: float = 5.0,
) -> Dict[str, Any]:
    """执行只读查询，返回 sql_result 契约结构（不抛异常，错误写进 error 字段）。"""
    started = time.time()
    limit = max_rows or settings.sql_max_rows
    try:
        safe_sql = guard_sql(sql)
        if not _LIMIT_PATTERN.search(safe_sql):
            safe_sql = f"SELECT * FROM ({safe_sql}) LIMIT {limit + 1}"

        path = Path(db_path or settings.db_path)
        if not path.exists():
            raise SqlExecutionError(f"数据库不存在: {path}（初始化入口为 scripts/init_data.py；会重建样例库并写入配置、文档和评测集，执行前请备份，不用于单独更新索引）")

        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=timeout_s)
        try:
            conn.execute(f"PRAGMA busy_timeout = {int(timeout_s * 1000)}")
            cur = conn.execute(safe_sql)
            columns = [d[0] for d in (cur.description or [])]
            raw = cur.fetchmany(limit + 1)
        finally:
            conn.close()

        truncated = len(raw) > limit
        rows = [[_jsonable(v) for v in row] for row in raw[:limit]]
        return {
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "truncated": truncated,
            "execution_ms": int((time.time() - started) * 1000),
            "error": None,
        }
    except Exception as e:
        logger.warning("SQL 执行失败: %s | sql=%s", e, sql)
        return {
            "columns": [],
            "rows": [],
            "row_count": 0,
            "truncated": False,
            "execution_ms": int((time.time() - started) * 1000),
            "error": f"{type(e).__name__}: {e}",
        }


__all__ = [
    "execute",
    "guard_sql",
    "list_tables",
    "describe_table",
    "get_schema_description",
    "SqlExecutionError",
]
