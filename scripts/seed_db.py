"""重建演示数据库（P0-11）。

    python scripts/seed_db.py            # 用默认路径 data/db/demo.sqlite
    python scripts/seed_db.py --db x.sqlite

为什么要有这个脚本：data/db/*.sqlite 被 .gitignore 忽略（避免二进制入库），
所以"可复现的造数"必须由本脚本承担 —— 评委/队友 clone 后一条命令就能重建。
数据完全确定性生成（不用 random），保证评测可重复。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

REGIONS = ["华东", "华南", "华北", "西南"]
CHANNELS = ["线上", "线下", "分销"]
CATEGORIES = ["智能硬件", "软件服务", "耗材配件", "解决方案"]
CUSTOMERS = [
    "云启科技", "北辰制造", "海通物流", "明远医疗",
    "星野零售", "德润能源", "恒信金融", "万象传媒",
]
MONTHS = [f"2024-{m:02d}" for m in range(1, 13)]

BASE_PRICE = {"智能硬件": 48000.0, "软件服务": 32000.0, "耗材配件": 6000.0, "解决方案": 120000.0}
UNIT_PRICE = {"智能硬件": 1600.0, "软件服务": 8000.0, "耗材配件": 120.0, "解决方案": 40000.0}
CHANNEL_FACTOR = {"线上": 1.0, "线下": 1.15, "分销": 0.85}
REGION_FACTOR = {"华东": 1.2, "华南": 1.05, "华北": 0.95, "西南": 0.8}


def build_rows():
    rows = []
    idx = 0
    for mi, month in enumerate(MONTHS):
        # 季节因子：全年温和增长，12 月冲量
        month_factor = round(1.0 + 0.03 * mi, 4)
        if month == "2024-12":
            month_factor = round(month_factor * 1.25, 4)
        for region in REGIONS:
            for channel in CHANNELS:
                for category in CATEGORIES:
                    idx += 1
                    amount = (
                        BASE_PRICE[category] * 10
                        * CHANNEL_FACTOR[channel]
                        * REGION_FACTOR[region]
                        * month_factor
                    )
                    amount = round(amount, 2)
                    quantity = max(1, int(amount // UNIT_PRICE[category]))
                    if idx % 17 == 0:
                        status = "已取消"
                    elif idx % 11 == 0:
                        status = "进行中"
                    else:
                        status = "已完成"
                    rows.append((
                        f"SO-{month.replace('-', '')}-{idx:04d}",
                        f"{month}-{(idx % 27) + 1:02d}",
                        month,
                        region,
                        channel,
                        category,
                        CUSTOMERS[idx % len(CUSTOMERS)],
                        amount,
                        quantity,
                        status,
                    ))
    return rows


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=str(ROOT / "data" / "db" / "demo.sqlite"))
    args = parser.parse_args()

    db_path = Path(args.db)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    schema_sql = (ROOT / "data" / "db" / "schema.sql").read_text(encoding="utf-8")

    rows = build_rows()
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(schema_sql)
        conn.executemany(
            "INSERT INTO sales_orders (order_id, order_date, month, region, channel, category,"
            " customer_name, amount, quantity, status) VALUES (?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
        conn.commit()

        summary = {"db": str(db_path), "total_rows": len(rows)}
        cur = conn.execute(
            "SELECT COUNT(*), ROUND(SUM(amount),2) FROM sales_orders WHERE status='已完成'"
        )
        summary["completed_orders"], summary["total_sales"] = cur.fetchone()
        for month in ("2024-01", "2024-12"):
            cur = conn.execute(
                "SELECT ROUND(SUM(amount),2) FROM sales_orders WHERE status='已完成' AND month=?",
                (month,),
            )
            summary[f"sales_{month}"] = cur.fetchone()[0]
        cur = conn.execute(
            "SELECT region, ROUND(SUM(amount),2) AS s FROM sales_orders WHERE status='已完成'"
            " GROUP BY region ORDER BY s DESC"
        )
        summary["sales_by_region"] = cur.fetchall()
        cur = conn.execute(
            "SELECT ROUND(AVG(amount),2) FROM sales_orders WHERE status='已完成' AND channel='线上'"
        )
        summary["online_avg_amount"] = cur.fetchone()[0]
    finally:
        conn.close()

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"\n完成：{len(rows)} 行已写入 {db_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
