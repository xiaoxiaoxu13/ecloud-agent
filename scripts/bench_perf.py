"""系统效率基准测试 —— 复现 docs/performance_analysis.md 里的全部实测数字。

用法：
    .venv\\Scripts\\python.exe scripts/bench_perf.py
    # Windows 中文控制台建议先 $env:PYTHONIOENCODING="utf-8"

测四件事：
    1. SQL 执行时延 vs 数据规模（合成 sales 表 100 / 1k / 10k / 100k 行）
    2. 索引效应（普通聚合加索引 vs 多表 JOIN 的等值连接键加索引）
    3. 规则链路耗时（Schema Linking + SQL 生成，纯 Python，与行数无关）
    4. RAG 关键词检索耗时 vs 语料块数（含"每次重新读盘切块"的占比拆解）

临时数据库写在 data/_bench/ 下，脚本结束时删除。
"""
import os
import random
import shutil
import sqlite3
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

ROOT = Path(__file__).resolve().parent.parent
BENCH_DIR = ROOT / "data" / "_bench"
BENCH_DIR.mkdir(parents=True, exist_ok=True)

random.seed(20241009)

MONTHS = [f"2024-{m:02d}" for m in range(1, 13)]
PRODUCTS = ["智能终端A", "智能终端B", "智能终端C", "云服务D", "安全套件E"]
REGIONS = ["华北", "华东", "华南", "西南", "华中"]
PEOPLE = ["张伟", "李娜", "王强", "赵敏", "陈杰", "刘洋"]
STATUS = ["已完成", "已完成", "已完成", "处理中", "已取消"]
EMPLOYEES = [("张伟", "销售部", "销售总监"), ("李娜", "销售部", "高级销售经理"),
             ("王强", "销售部", "销售经理"), ("赵敏", "市场部", "市场专员"),
             ("陈杰", "技术部", "工程师")]

# 系统真实生成的 SQL 形态（取自 data/eval/questions.jsonl 的 10 道问数题）
SQLS = {
    "聚合+时间过滤(GROUP BY 产品)": (
        "SELECT product_name AS 产品, SUM(amount) AS 销售额 FROM sales "
        "WHERE month = '2024-01' GROUP BY product_name ORDER BY 2 DESC"
    ),
    "全表聚合": "SELECT SUM(amount) AS 销售额 FROM sales",
    "分组聚合(按地区)": (
        "SELECT region AS 地区, SUM(amount) AS 销售额 FROM sales GROUP BY region ORDER BY 2 DESC"
    ),
    "Top-N(按销售员)": (
        "SELECT salesperson AS 销售员, SUM(amount) AS 销售额 FROM sales "
        "GROUP BY salesperson ORDER BY 2 DESC LIMIT 3"
    ),
    "状态过滤聚合": "SELECT SUM(amount) AS 销售额 FROM sales WHERE status = '已完成'",
    "季度范围聚合": (
        "SELECT product_name AS 产品, SUM(amount) AS 销售额 FROM sales "
        "WHERE month BETWEEN '2024-01' AND '2024-03' GROUP BY product_name ORDER BY 2 DESC"
    ),
    "环比(CTE+窗口函数)": (
        "WITH monthly AS (SELECT month, SUM(amount) AS m FROM sales GROUP BY month), "
        "with_prev AS (SELECT month, m, LAG(m) OVER (ORDER BY month) AS p FROM monthly) "
        "SELECT month, m, p, ROUND((m - p) * 100.0 / p, 2) AS rate FROM with_prev "
        "WHERE month = '2024-02' LIMIT 5"
    ),
    "多表 JOIN": (
        "SELECT s.salesperson AS 销售员, e.position AS 职位, SUM(amount) AS 销售额 "
        "FROM sales s JOIN employees e ON s.salesperson = e.name "
        "WHERE e.department = '销售部' GROUP BY s.salesperson, e.position ORDER BY 3 DESC"
    ),
}
JOIN_SQL = SQLS["多表 JOIN"]
GROUP_INDEXES = ("CREATE INDEX idx_sales_month ON sales(month)",
                 "CREATE INDEX idx_sales_product ON sales(product_name)",
                 "CREATE INDEX idx_sales_region ON sales(region, salesperson, status)")
JOIN_INDEXES = ("CREATE INDEX idx_sales_person ON sales(salesperson)",
                "CREATE INDEX idx_emp_name ON employees(name)")


def build(path: Path, rows: int, indexes=()) -> sqlite3.Connection:
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE sales (id INTEGER PRIMARY KEY, month TEXT, product_name TEXT, "
                 "region TEXT, salesperson TEXT, amount REAL, quantity INTEGER, status TEXT)")
    conn.execute("CREATE TABLE employees (id INTEGER PRIMARY KEY, name TEXT, department TEXT, "
                 "position TEXT, hire_date TEXT, salary REAL)")
    conn.executemany("INSERT INTO employees (name, department, position, hire_date, salary) "
                     "VALUES (?,?,?,?,?)",
                     [(n, d, p, "2020-01-01", 20000) for n, d, p in EMPLOYEES])
    batch = []
    for i in range(rows):
        batch.append((i + 1, random.choice(MONTHS), random.choice(PRODUCTS), random.choice(REGIONS),
                      random.choice(PEOPLE), round(random.uniform(1000, 500000), 2),
                      random.randint(1, 50), random.choice(STATUS)))
        if len(batch) >= 50000:
            conn.executemany("INSERT INTO sales (id,month,product_name,region,salesperson,"
                             "amount,quantity,status) VALUES (?,?,?,?,?,?,?,?)", batch)
            batch = []
    if batch:
        conn.executemany("INSERT INTO sales (id,month,product_name,region,salesperson,"
                         "amount,quantity,status) VALUES (?,?,?,?,?,?,?,?)", batch)
    for ddl in indexes:
        conn.execute(ddl)
    conn.commit()
    return conn


def timed(conn: sqlite3.Connection, sql: str, repeat: int = 5) -> float:
    samples = []
    for _ in range(repeat):
        t0 = time.perf_counter()
        conn.execute(sql).fetchall()
        samples.append((time.perf_counter() - t0) * 1000)
    return statistics.median(samples)


def main() -> int:
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass

    print("=" * 78)
    print("一、SQL 执行时延 vs 数据规模（合成 sales 表，中位数，单位 ms，无索引）")
    print("=" * 78)
    scales = [100, 1000, 10000, 100000]
    table = {}
    for n in scales:
        p = BENCH_DIR / f"scale_{n}.sqlite"
        conn = build(p, n)
        table[n] = {name: timed(conn, sql) for name, sql in SQLS.items()}
        conn.close()
        print(f"    {n:>7,} 行（库文件 {p.stat().st_size // 1024:,} KB）")
        for name, ms in table[n].items():
            print(f"        {name:<30}{ms:>9.2f} ms")
    print()
    print(f"    {'查询':<30}{'100':>9}{'1k':>9}{'10k':>9}{'100k':>9}")
    for name in SQLS:
        row = "".join(f"{table[n][name]:>9.2f}" for n in scales)
        print(f"    {name:<30}{row}")

    print()
    print("=" * 78)
    print("二、索引效应")
    print("=" * 78)
    p_idx = BENCH_DIR / "scale_10000_idx.sqlite"
    conn = build(p_idx, 10000, GROUP_INDEXES)
    print("    2.1 普通聚合 + month/product_name/(region,salesperson,status) 索引（10,000 行）")
    print(f"        {'查询':<30}{'无索引':>10}{'有索引':>10}{'加速':>9}")
    for name, sql in SQLS.items():
        a, b = table[10000][name], timed(conn, sql)
        print(f"        {name:<30}{a:>10.2f}{b:>10.2f}{a / b:>8.2f}x")
    conn.close()

    print()
    print("    2.2 多表 JOIN + 连接键索引 sales(salesperson) / employees(name)")
    print(f"        {'行数':>10}{'无索引':>12}{'有索引':>12}{'加速':>9}")
    for n in (10000, 100000, 500000):
        repeat = 3 if n >= 500000 else 5
        p_no = BENCH_DIR / f"join_{n}.sqlite"
        c = build(p_no, n)
        t_no = timed(c, JOIN_SQL, repeat)
        c.close()
        p_yes = BENCH_DIR / f"join_{n}_idx.sqlite"
        c = build(p_yes, n, JOIN_INDEXES)
        t_yes = timed(c, JOIN_SQL, repeat)
        c.close()
        print(f"        {n:>10,}{t_no:>12.2f}{t_yes:>12.2f}{t_no / t_yes:>8.1f}x")

    print()
    print("=" * 78)
    print("三、规则链路耗时（意图路由 + Schema Linking + SQL 生成，纯 Python，与行数无关）")
    print("=" * 78)
    from app.services import nl2sql  # noqa: E402
    from app.services.agent import detect_route  # noqa: E402

    class _Step:
        def __enter__(self):
            return {}

        def __exit__(self, *a):
            return False

    class _Trace:
        def step(self, name, payload=None):
            return _Step()

    questions = [
        "查询2024年1月的销售额", "查询张伟的总销售额", "统计各地区的销售额", "销售冠军是谁",
        "查询2024年3月的销售数量", "查询销售部各销售员的职位与销售额",
        "按销售额排名前 3 的销售员是谁？", "2024年第一季度的销售额是多少？",
        "已完成订单的销售额是多少？", "2024年2月销售额相比1月环比增长了多少？",
    ]
    link_times, gen_times, route_times = [], [], []
    for q in questions:
        for _ in range(20):
            t0 = time.perf_counter()
            detect_route(q)
            tr = time.perf_counter()
            link = nl2sql._linking_by_rules(q, _Trace())
            t1 = time.perf_counter()
            nl2sql._generate_sql_by_template(q, link)
            t2 = time.perf_counter()
            route_times.append((tr - t0) * 1000)
            link_times.append((t1 - tr) * 1000)
            gen_times.append((t2 - t1) * 1000)
    lm, gm, rm = (statistics.median(link_times), statistics.median(gen_times),
                  statistics.median(route_times))
    print(f"    意图路由 detect_route 中位数 : {rm:.4f} ms")
    print(f"    Schema Linking 中位数 : {lm:.3f} ms  （注：首次调用含语义层懒加载，约"
          f" {max(link_times):.2f} ms）")
    print(f"    SQL 生成中位数        : {gm:.3f} ms")
    print(f"    合计中位数            : {rm + lm + gm:.3f} ms")

    print()
    print("=" * 78)
    print("四、RAG 关键词兜底检索耗时 vs 语料块数")
    print("=" * 78)
    from app.core.config import settings  # noqa: E402
    from app.services import rag  # noqa: E402

    real_docs = Path(settings.docs_dir)
    real_chunks = rag._load_chunks()
    print(f"    真实语料：{len(real_chunks)} 块 / "
          f"{len({c['source'] for c in real_chunks})} 篇（含 PDF）")
    end_to_end = statistics.median([
        (lambda t0: (rag._keyword_retrieve("差旅费报销上限是多少", 5),
                     (time.perf_counter() - t0) * 1000)[1])(time.perf_counter())
        for _ in range(5)
    ])
    parse_only = statistics.median([
        (lambda t0: (
            [len(rag._md_paragraphs(p)) if p.suffix.lower() in rag._DOC_SUFFIXES
             else len(rag._pdf_paragraphs(p))
             for p in sorted(real_docs.rglob("*")) if p.is_file()],
            (time.perf_counter() - t0) * 1000)[1])(time.perf_counter())
        for _ in range(5)
    ])
    print(f"    _keyword_retrieve 端到端      : {end_to_end:.2f} ms")
    print(f"      其中 候选块构建(读盘+切块)  : {parse_only:.2f} ms "
          f"({parse_only / end_to_end * 100:.0f}%)  ← 每次提问都重做，无缓存")
    print(f"      其中 打分+排序+拒答判据     : {max(end_to_end - parse_only, 0):.2f} ms "
          f"({max(end_to_end - parse_only, 0) / end_to_end * 100:.0f}%)")

    md_files = sorted(p for p in real_docs.iterdir() if p.suffix.lower() in rag._DOC_SUFFIXES)
    orig = settings.docs_dir
    print()
    print("    语料规模趋势（把 6 份 Markdown 复制 N 倍，替换 settings.docs_dir）")
    for mult in (1, 10, 30, 60):
        d = BENCH_DIR / f"docs_x{mult}"
        if not d.exists():
            d.mkdir(parents=True)
            for k in range(mult):
                for f in md_files:
                    (d / f"{f.stem}__m{k}{f.suffix}").write_bytes(f.read_bytes())
        settings.docs_dir = str(d)
        chunks_n = len(rag._load_chunks())
        ms = statistics.median([
            (lambda t0: (rag._keyword_retrieve("差旅费报销上限是多少", 5),
                         (time.perf_counter() - t0) * 1000)[1])(time.perf_counter())
            for _ in range(5)
        ])
        print(f"        {len(md_files) * mult:>4} 文件 / {chunks_n:>5,} 块  →{ms:>9.2f} ms"
              f"   （单块均摊 {ms / chunks_n * 1000:.1f} µs）")
    settings.docs_dir = orig

    return 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        for f in BENCH_DIR.glob("*.sqlite"):
            try:
                f.unlink()
            except OSError:
                pass
        shutil.rmtree(BENCH_DIR / "docs_x60", ignore_errors=True)
        shutil.rmtree(BENCH_DIR / "docs_x30", ignore_errors=True)
        shutil.rmtree(BENCH_DIR / "docs_x10", ignore_errors=True)
        shutil.rmtree(BENCH_DIR / "docs_x1", ignore_errors=True)
    raise SystemExit(code)
