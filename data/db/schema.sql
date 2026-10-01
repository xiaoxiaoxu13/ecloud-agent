-- 演示数据库结构（单表基线）
-- 生成方式：python scripts/seed_db.py   （会重建 data/db/demo.sqlite）
-- 注意：demo.sqlite 被 .gitignore 忽略，靠本文件 + seed_db.py 复现，保证评委机器也能一键重建。

DROP TABLE IF EXISTS sales_orders;

CREATE TABLE sales_orders (
    order_id      TEXT PRIMARY KEY,   -- 订单编号，如 SO-2024-0001
    order_date    TEXT NOT NULL,      -- 下单日期 YYYY-MM-DD
    month         TEXT NOT NULL,      -- 月份 YYYY-MM，便于按月统计
    region        TEXT NOT NULL,      -- 大区：华东/华南/华北/西南
    channel       TEXT NOT NULL,      -- 销售渠道：线上/线下/分销
    category      TEXT NOT NULL,      -- 产品品类：智能硬件/软件服务/耗材配件/解决方案
    customer_name TEXT NOT NULL,      -- 客户名称
    amount        REAL NOT NULL,      -- 订单金额（元）
    quantity      INTEGER NOT NULL,   -- 数量
    status        TEXT NOT NULL       -- 订单状态：已完成/进行中/已取消
);

CREATE INDEX idx_sales_month   ON sales_orders(month);
CREATE INDEX idx_sales_region  ON sales_orders(region);
CREATE INDEX idx_sales_channel ON sales_orders(channel);
CREATE INDEX idx_sales_status  ON sales_orders(status);
