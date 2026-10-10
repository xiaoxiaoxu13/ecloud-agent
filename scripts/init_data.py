"""
初始化数据层：
1. 创建 SQLite 数据库 demo.sqlite
2. 导出 schema.sql
3. 生成 schema_description.json（语义层）
4. 准备文档样本
5. 生成评测集 questions.jsonl
"""
import sqlite3
import json
from pathlib import Path

# 项目根目录
ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
DB_DIR = DATA_DIR / "db"
DOCS_DIR = DATA_DIR / "docs"
EVAL_DIR = DATA_DIR / "eval"

# 确保目录存在
for d in [DB_DIR, DOCS_DIR, EVAL_DIR]:
    d.mkdir(parents=True, exist_ok=True)


def create_database():
    """创建 SQLite 数据库"""
    db_path = DB_DIR / "demo.sqlite"
    if db_path.exists():
        db_path.unlink()
    
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    
    cursor.execute("""
    CREATE TABLE sales (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        month TEXT NOT NULL,
        product_name TEXT NOT NULL,
        region TEXT NOT NULL,
        salesperson TEXT NOT NULL,
        amount REAL NOT NULL,
        quantity INTEGER NOT NULL,
        status TEXT NOT NULL
    )
    """)
    
    cursor.execute("""
    CREATE TABLE employees (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        department TEXT NOT NULL,
        position TEXT NOT NULL,
        hire_date TEXT NOT NULL,
        salary REAL NOT NULL
    )
    """)
    
    sales_data = [
        ("2024-01", "智能终端A", "华北", "张伟", 1250000.0, 500, "已完成"),
        ("2024-01", "智能终端B", "华东", "李娜", 980000.0, 420, "已完成"),
        ("2024-02", "智能终端A", "华北", "张伟", 1380000.0, 550, "已完成"),
        ("2024-02", "智能终端B", "华东", "李娜", 1050000.0, 450, "已完成"),
        ("2024-03", "智能终端A", "华南", "王强", 1520000.0, 610, "已完成"),
        ("2024-03", "智能终端B", "华北", "张伟", 890000.0, 380, "已完成"),
        ("2024-04", "智能终端A", "华东", "李娜", 1650000.0, 660, "进行中"),
        ("2024-04", "智能终端B", "华南", "王强", 720000.0, 310, "进行中"),
    ]
    cursor.executemany(
        "INSERT INTO sales (month, product_name, region, salesperson, amount, quantity, status) VALUES (?,?,?,?,?,?,?)",
        sales_data
    )
    
    employees_data = [
        ("张伟", "销售部", "销售总监", "2020-03-15", 35000.0),
        ("李娜", "销售部", "高级销售经理", "2021-06-01", 28000.0),
        ("王强", "销售部", "销售经理", "2022-01-10", 22000.0),
        ("赵敏", "技术部", "首席架构师", "2019-09-01", 45000.0),
        ("陈浩", "技术部", "高级工程师", "2023-02-20", 25000.0),
    ]
    cursor.executemany(
        "INSERT INTO employees (name, department, position, hire_date, salary) VALUES (?,?,?,?,?)",
        employees_data
    )
    
    conn.commit()
    conn.close()
    print(f"[OK] 数据库已创建: {db_path}")


def export_schema():
    """导出建表语句到 schema.sql"""
    db_path = DB_DIR / "demo.sqlite"
    schema_path = DB_DIR / "schema.sql"
    
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
    tables = cursor.fetchall()
    conn.close()
    
    with open(schema_path, "w", encoding="utf-8") as f:
        f.write("-- 自动生成的数据库 Schema\n\n")
        for (sql,) in tables:
            f.write(sql + ";\n\n")
    print(f"[OK] Schema 已导出: {schema_path}")


def create_semantic_layer():
    """生成语义层描述文件"""
    schema_desc = {
        "tables": [
            {
                "table_name": "sales",
                "chinese_name": "销售表",
                "description": "记录各月份、各地区的产品销售数据",
                "columns": [
                    {"name": "id", "type": "INTEGER", "chinese_name": "记录ID", "aliases": []},
                    {"name": "month", "type": "TEXT", "chinese_name": "月份", "aliases": ["时间", "月份"], "format": "YYYY-MM"},
                    {"name": "product_name", "type": "TEXT", "chinese_name": "产品名称", "aliases": ["产品", "商品"]},
                    {"name": "region", "type": "TEXT", "chinese_name": "地区", "aliases": ["区域", "大区"]},
                    {"name": "salesperson", "type": "TEXT", "chinese_name": "销售员", "aliases": ["业务员", "销售"]},
                    {"name": "amount", "type": "REAL", "chinese_name": "销售额", "aliases": ["营收", "销售收入", "业绩", "金额"], "unit": "元"},
                    {"name": "quantity", "type": "INTEGER", "chinese_name": "销售数量", "aliases": ["销量", "件数"], "unit": "件"},
                    {"name": "status", "type": "TEXT", "chinese_name": "订单状态", "aliases": ["状态"], "enum": ["已完成", "进行中", "已取消"]}
                ]
            },
            {
                "table_name": "employees",
                "chinese_name": "员工表",
                "description": "记录公司员工的基本信息",
                "columns": [
                    {"name": "id", "type": "INTEGER", "chinese_name": "员工ID", "aliases": []},
                    {"name": "name", "type": "TEXT", "chinese_name": "姓名", "aliases": ["名字"]},
                    {"name": "department", "type": "TEXT", "chinese_name": "部门", "aliases": ["所属部门"]},
                    {"name": "position", "type": "TEXT", "chinese_name": "职位", "aliases": ["岗位"]},
                    {"name": "hire_date", "type": "TEXT", "chinese_name": "入职日期", "aliases": ["入职时间"], "format": "YYYY-MM-DD"},
                    {"name": "salary", "type": "REAL", "chinese_name": "薪资", "aliases": ["工资", "月薪"], "unit": "元"}
                ]
            }
        ],
        "business_metrics": [
            {
                "metric": "销售额",
                "aliases": ["营收", "销售收入", "业绩", "金额"],
                "formula": "SUM(sales.amount)",
                "table": "sales",
                "column": "amount",
                "unit": "元",
                "description": "所有订单的销售金额之和"
            },
            {
                "metric": "销售冠军",
                # "老大" 是鲁棒性专项测试补上的口语别名（见 data/eval/robustness_report.md #8）：
                # 口语里"咱们的老大是谁"就是问销冠，语义层不登记就永远识别不出来。
                "aliases": ["销冠", "业绩冠军", "销售第一", "老大"],
                # 口径说明（重要）：业绩排名只统计「已完成」订单。
                # 若不加 status 过滤，2024-04 两笔「进行中」订单会把李娜顶到第一（368 万 > 张伟 352 万），
                # 与业务口径"冠军=已成交业绩最高者"不符，也与评测集期望（张伟）冲突。
                "formula": "SELECT salesperson FROM sales WHERE status = '已完成' GROUP BY salesperson ORDER BY SUM(amount) DESC LIMIT 1",
                "table": "sales",
                "default_where": ["status = '已完成'"],
                "description": "已成交（status='已完成'）订单销售额最高的销售员"
            },
            {
                "metric": "增长率",
                "aliases": ["增速", "增幅"],
                "formula": "(本期销售额 - 上期销售额) / 上期销售额 * 100",
                "description": "相对上期的销售增长百分比"
            }
        ]
    }
    
    schema_path = DATA_DIR / "schema_description.json"
    with open(schema_path, "w", encoding="utf-8") as f:
        json.dump(schema_desc, f, ensure_ascii=False, indent=2)
    print(f"[OK] 语义层描述已生成: {schema_path}")


def create_documents():
    """创建文档样本"""
    doc1 = """# 差旅费报销管理制度

## 第一章 总则

第一条 为规范公司差旅费报销流程，提高管理效率，特制定本制度。

第二条 本制度适用于公司全体员工的国内出差活动。

## 第二章 报销标准

第三条 交通费报销标准：
- 飞机：经济舱实报实销
- 高铁：二等座实报实销
- 市内交通：凭票据实报实销

第四条 住宿费报销标准：
- 一线城市：每晚不超过 600 元
- 二线城市：每晚不超过 400 元
- 三线及以下城市：每晚不超过 300 元

第五条 差旅补贴标准：
- 一线城市：每天 200 元
- 二线城市：每天 150 元
- 三线及以下城市：每天 100 元

## 第三章 报销流程

第六条 员工出差结束后 5 个工作日内，需提交以下材料：
1. 差旅费报销单
2. 交通票据原件
3. 住宿发票原件
4. 出差审批单

第七条 单次报销金额不超过 5000 元的，由部门经理审批；超过 5000 元的，需报财务总监审批。

第八条 报销款项将在审批通过后 7 个工作日内发放到员工工资卡。

## 第四章 附则

第九条 本制度自 2024 年 1 月 1 日起执行，由财务部负责解释。
"""
    
    doc2 = """# 2024年销售工作总结报告

## 一、总体业绩

2024年公司整体销售额稳步增长。根据财务数据：
- 一季度销售额：约 885 万元
- 二季度销售额：约 1020 万元
- 三季度销售额：约 1150 万元

## 二、销售冠军经验分享

张伟同志连续多个季度获得销售冠军，其成功方法论包括：

1. **客户关系维护**：坚持每月回访重点客户，建立长期信任关系。
2. **产品知识深耕**：对每一款产品的技术细节了如指掌，能够精准匹配客户需求。
3. **团队协作**：主动分享销售经验，帮助新人快速成长。
4. **数据驱动决策**：通过分析历史销售数据，预判市场趋势，提前布局。

张伟表示："销售不是推销产品，而是帮客户解决问题。只有真正理解客户痛点，才能提供有价值的方案。"

## 三、区域分析

- 华北地区：销售额领先，占总业绩的 45%
- 华东地区：增长最快，同比增长 32%
- 华南地区：稳中有升，占总业绩的 25%

## 四、2024年展望

公司计划进一步拓展海外市场，同时加大研发投入，推出更多高附加值产品。
"""
    
    doc3 = """# 员工手册（2024版）

## 一、入职与离职

员工入职需提供身份证、学历证明、体检报告等材料。
试用期一般为 3 个月，表现优异者可提前转正。
员工离职需提前 30 天提交书面申请。

## 二、考勤制度

- 上班时间：上午 9:00 - 下午 6:00
- 迟到超过 30 分钟，扣除半天工资
- 请假需提前 1 天在系统提交申请

## 三、薪酬福利

- 工资发放日：每月 15 日
- 年终奖：根据公司业绩和个人绩效发放，一般为 1-3 个月工资
- 五险一金：入职即缴纳

## 四、晋升机制

公司每年进行两次绩效评估，分别在 6 月和 12 月。
晋升需满足：当前岗位工作满 1 年，绩效评级为 A 或 B+。
"""
    
    docs = {
        "差旅费报销制度.md": doc1,
        "2024年销售工作总结.md": doc2,
        "员工手册.md": doc3,
    }
    
    for filename, content in docs.items():
        path = DOCS_DIR / filename
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        print(f"[OK] 文档已创建: {path}")


def create_eval_set():
    """生成评测集"""
    questions = [
        {"id": 1, "question": "查询2024年1月的销售额", "expected_route": "sql", "expected_answer_contains": ["1250000", "980000"]},
        {"id": 2, "question": "查询张伟的总销售额", "expected_route": "sql", "expected_answer_contains": ["3520000"]},
        {"id": 3, "question": "统计各地区的销售额", "expected_route": "sql", "expected_answer_contains": ["华北", "华东", "华南"]},
        {"id": 4, "question": "销售冠军是谁", "expected_route": "sql", "expected_answer_contains": ["张伟"]},
        {"id": 5, "question": "查询2024年3月的销售数量", "expected_route": "sql", "expected_answer_contains": ["990"]},
        {"id": 6, "question": "差旅费报销上限是多少？", "expected_route": "rag", "expected_answer_contains": ["5000"]},
        {"id": 7, "question": "一线城市住宿费标准是多少？", "expected_route": "rag", "expected_answer_contains": ["600"]},
        {"id": 8, "question": "张伟的成功方法论是什么？", "expected_route": "rag", "expected_answer_contains": ["客户关系", "产品知识"]},
        {"id": 9, "question": "员工迟到超过30分钟怎么处理？", "expected_route": "rag", "expected_answer_contains": ["半天工资"]},
        {"id": 10, "question": "年终奖一般是多少个月工资？", "expected_route": "rag", "expected_answer_contains": ["1-3"]},
        {"id": 11, "question": "查询张伟的销售额，并总结他的成功方法论", "expected_route": "hybrid", "expected_answer_contains": ["3520000", "客户关系"]},
        {"id": 12, "question": "查询销售冠军是谁，并说明他的经验分享", "expected_route": "hybrid", "expected_answer_contains": ["张伟", "客户"]},
        {"id": 13, "question": "业绩增长怎么样", "expected_route": "clarify", "expected_answer_contains": ["时间", "范围"]},
        {"id": 14, "question": "销售额是多少", "expected_route": "clarify", "expected_answer_contains": ["时间", "月份"]},
        {"id": 15, "question": "公司2025年的战略规划是什么", "expected_route": "rag", "expected_answer_contains": ["未找到", "没有"]},
    ]
    
    eval_path = EVAL_DIR / "questions.jsonl"

    # ---- 护栏：文件已存在且非空 → 跳过生成，绝不覆盖 ----
    # 为什么必须有这道护栏：下面这份内置 questions 是 **15 题的旧基线**，
    # 而 data/eval/questions.jsonl 后来已被扩充到 30 题（多了 origin_id / source / difficulty
    # 字段和 5 道难题）。原来这里是无条件 open(..., "w")，只要跑一次 init_data.py
    # 就会把人工维护的评测集**直接砍回 15 题**且没有任何提示 —— 静默丢数据。
    # 现在改为：已存在非空就跳过并告警，要重建必须人工先删除/改名。
    if eval_path.exists() and eval_path.stat().st_size > 0:
        count = 0
        try:
            count = sum(
                1 for line in eval_path.read_text(encoding="utf-8").splitlines() if line.strip()
            )
        except (OSError, UnicodeDecodeError):
            count = 0
        print(f"[跳过] 评测集已存在{'（' + str(count) + ' 条）' if count else ''}，未覆盖：{eval_path}")
        print("       内置模板仅 15 题，覆盖会丢失已扩充的题目；"
              "如需按模板重建，请先手动删除或改名该文件。")
        return

    with open(eval_path, "w", encoding="utf-8") as f:
        for q in questions:
            f.write(json.dumps(q, ensure_ascii=False) + "\n")
    print(f"[OK] 评测集已生成: {eval_path} ({len(questions)} 条)")


if __name__ == "__main__":
    print("=" * 50)
    print("开始初始化数据层...")
    print("=" * 50)
    create_database()
    export_schema()
    create_semantic_layer()
    create_documents()
    create_eval_set()
    print("=" * 50)
    print("数据层初始化完成！")
    print("=" * 50)