# 基础单表SQL修复后验收记录

日期：2026年10月17日。模式：规则模式（MOCK），实际调用本地HTTP接口并执行SQLite查询。

修复后的10道单表题，SQL执行结果与预先冻结的参考结果均匹配（10/10）。逐题检查时间、状态、人员、地区、分组及排序口径，最终回答中的对应数值均与参考值一致。该结果是本样例上的修复后验收，不是盲测或真实模型成绩。

## 测试与判定方法

- 题目与独立参考SQL在首次调用前确定，修复过程中未修改题目和参考结果。原始参考定义见reference_cases.json。
- 数据库为sales单表8条记录，数据库文件及代码哈希见environment.json。SQL均通过只读连接独立复算。
- 比较执行结果而非SQL字符串；忽略列别名；无顺序要求时比较行集合；排名题检查顺序；数值绝对容差1e-6、相对容差1e-9。未将额外产品分组事后聚合以凑成匹配。
- 检查API结果与其生成SQL的再次执行结果一致，并逐题审阅过滤条件与最终回答。审阅字段记录在results_reviewed.json。

## 修复前后

修复前的直接结果集匹配为2/10，最终回答所需数值正确为8/10。其中6题虽然回答合计正确，但SQL额外按产品分组；另两题分别存在销售总数量未识别、多月份漏查。两种口径分别列出，不能将2/10解读为其余8题数值全部错误。修复前原始请求及Trace保留在相邻目录sql_single_table_acceptance_20261017。

本次修复增加总数量/总额措辞识别、用和/及/顿号连接的离散月份条件及按月份分别统计，并在明确要求汇总或统计且未指定分组维度时返回总量。原有普通查询的默认产品明细、显式产品分组、环比及缺条件澄清另做回归检查。

## 逐题记录

### S01 统计2024年1月的总销售额，不限制订单状态

判定：通过。1月过滤；全部订单状态；SUM(amount)单行总额2230000。

参考SQL：
```sql
SELECT SUM(amount) AS total_amount FROM sales WHERE month='2024-01'
```

实际SQL：
```sql
SELECT SUM(amount) AS 销售额
FROM sales
WHERE month = '2024-01'
```

参考结果：[[2230000.0]]
实际结果：[[2230000.0]]
实际回答：根据数据库查询，销售额为 2,230,000。
Trace：3f3c0b37-a673-49d8-a1e2-63fcf66e21fc；完整证据见S01.json和S01_trace.json。

### S02 统计2024年3月销售总数量，不限制订单状态

判定：通过。3月过滤；全部订单状态；SUM(quantity)为990，未再要求多余澄清。

参考SQL：
```sql
SELECT SUM(quantity) AS total_quantity FROM sales WHERE month='2024-03'
```

实际SQL：
```sql
SELECT SUM(quantity) AS 销售数量
FROM sales
WHERE month = '2024-03'
```

参考结果：[[990]]
实际结果：[[990]]
实际回答：根据数据库查询，销售数量为 990。
Trace：a7d33fff-131d-4d41-89be-f799d220f2d9；完整证据见S02.json和S02_trace.json。

### S03 统计2024年第一季度总销售额，不限制订单状态

判定：通过。第一季度限制为1至3月，未扩大到全年；SUM(amount)=7070000。

参考SQL：
```sql
SELECT SUM(amount) AS total_amount FROM sales WHERE month BETWEEN '2024-01' AND '2024-03'
```

实际SQL：
```sql
SELECT SUM(amount) AS 销售额
FROM sales
WHERE month BETWEEN '2024-01' AND '2024-03'
```

参考结果：[[7070000.0]]
实际结果：[[7070000.0]]
实际回答：根据数据库查询，销售额为 7,070,000。
Trace：11bcb52e-289a-40bd-8959-150f74cec5a9；完整证据见S03.json和S03_trace.json。

### S04 统计2024年已完成订单的总销售额

判定：通过。2024年且status=已完成；同时核对SQL条件，不能仅因数值与季度题相同就判正确。

参考SQL：
```sql
SELECT SUM(amount) AS total_amount FROM sales WHERE month >= '2024-01' AND month < '2025-01' AND status='已完成'
```

实际SQL：
```sql
SELECT SUM(amount) AS 销售额
FROM sales
WHERE substr(month, 1, 4) = '2024'
  AND status = '已完成'
```

参考结果：[[7070000.0]]
实际结果：[[7070000.0]]
实际回答：根据数据库查询，销售额为 7,070,000。
Trace：55a36cb7-f2b1-4bb7-ad23-791954c81f16；完整证据见S04.json和S04_trace.json。

### S05 不限制订单状态，按2024年销售额列出前3名销售员及金额

判定：通过。2024年全部状态；按销售员聚合，金额降序并保留LIMIT 3；三人及金额、顺序匹配。

参考SQL：
```sql
SELECT salesperson, SUM(amount) AS total_amount FROM sales WHERE month >= '2024-01' AND month < '2025-01' GROUP BY salesperson ORDER BY total_amount DESC LIMIT 3
```

实际SQL：
```sql
SELECT salesperson AS 销售员, SUM(amount) AS 销售额
FROM sales
WHERE substr(month, 1, 4) = '2024'
GROUP BY salesperson
ORDER BY 2 DESC
LIMIT 3
```

参考结果：[["李娜", 3680000.0], ["张伟", 3520000.0], ["王强", 2240000.0]]
实际结果：[["李娜", 3680000.0], ["张伟", 3520000.0], ["王强", 2240000.0]]
实际回答：销售额（按销售员排名前 3）：李娜 3,680,000、张伟 3,520,000、王强 2,240,000。
Trace：b27dbbf8-065d-47e0-8cfc-a93ad5a2f132；完整证据见S05.json和S05_trace.json。

### S06 不限制订单状态，统计2024年各地区销售额

判定：通过。2024年全部状态；按地区聚合；未要求输出顺序，三组键值一致。

参考SQL：
```sql
SELECT region, SUM(amount) AS total_amount FROM sales WHERE month >= '2024-01' AND month < '2025-01' GROUP BY region ORDER BY region
```

实际SQL：
```sql
SELECT region AS 地区, SUM(amount) AS 销售额
FROM sales
WHERE substr(month, 1, 4) = '2024'
GROUP BY region
ORDER BY 2 DESC
```

参考结果：[["华东", 3680000.0], ["华北", 3520000.0], ["华南", 2240000.0]]
实际结果：[["华东", 3680000.0], ["华北", 3520000.0], ["华南", 2240000.0]]
实际回答：销售额（按地区）：华东 3,680,000、华北 3,520,000、华南 2,240,000。
Trace：161cdce6-1040-418d-967a-b4f78f92e95b；完整证据见S06.json和S06_trace.json。

### S07 统计张伟在2024年的总销售额，不限制订单状态

判定：通过。2024年且salesperson=张伟；单行总额3520000。

参考SQL：
```sql
SELECT SUM(amount) AS total_amount FROM sales WHERE month >= '2024-01' AND month < '2025-01' AND salesperson='张伟'
```

实际SQL：
```sql
SELECT SUM(amount) AS 销售额
FROM sales
WHERE substr(month, 1, 4) = '2024'
  AND salesperson = '张伟'
```

参考结果：[[3520000.0]]
实际结果：[[3520000.0]]
实际回答：根据数据库查询，销售额为 3,520,000。
Trace：f9cf81fe-0415-4baa-9397-c2af91fb07e9；完整证据见S07.json和S07_trace.json。

### S08 统计2024年4月进行中订单的销售额

判定：通过。2024年4月且status=进行中；单行销售额2370000，未额外按产品分组。

参考SQL：
```sql
SELECT SUM(amount) AS total_amount FROM sales WHERE month='2024-04' AND status='进行中'
```

实际SQL：
```sql
SELECT SUM(amount) AS 销售额
FROM sales
WHERE month = '2024-04'
  AND status = '进行中'
```

参考结果：[[2370000.0]]
实际结果：[[2370000.0]]
实际回答：根据数据库查询，销售额为 2,370,000。
Trace：816e53e5-7d94-4b3b-ba7f-659925c70303；完整证据见S08.json和S08_trace.json。

### S09 统计华南地区2024年总销售额，不限制订单状态

判定：通过。2024年且region=华南；单行销售额2240000。

参考SQL：
```sql
SELECT SUM(amount) AS total_amount FROM sales WHERE month >= '2024-01' AND month < '2025-01' AND region='华南'
```

实际SQL：
```sql
SELECT SUM(amount) AS 销售额
FROM sales
WHERE substr(month, 1, 4) = '2024'
  AND region = '华南'
```

参考结果：[[2240000.0]]
实际结果：[[2240000.0]]
实际回答：根据数据库查询，销售额为 2,240,000。
Trace：60bbd270-9ccb-45b3-b4ab-7e829af963f4；完整证据见S09.json和S09_trace.json。

### S10 分别统计2024年1月和2月的销售额，不限制订单状态

判定：通过。同时保留1月、2月，按month分组；结果分别为2230000、2430000，未误按销售员分组。

参考SQL：
```sql
SELECT month, SUM(amount) AS total_amount FROM sales WHERE month IN ('2024-01','2024-02') GROUP BY month ORDER BY month
```

实际SQL：
```sql
SELECT month AS 月份, SUM(amount) AS 销售额
FROM sales
WHERE month IN ('2024-01', '2024-02')
GROUP BY month
ORDER BY month
```

参考结果：[["2024-01", 2230000.0], ["2024-02", 2430000.0]]
实际结果：[["2024-01", 2230000.0], ["2024-02", 2430000.0]]
实际回答：销售额（按月份）：2024-01 2,230,000、2024-02 2,430,000。
Trace：cd3ad6ed-4524-40c7-86b4-addb9aca964c；完整证据见S10.json和S10_trace.json。

## 回归与边界

候选修复另通过7道对照题，并在进程内ASGI检查中保持原主评测路由30/30、关键词30/30；完整结果见candidate_regression.json。已安装代码通过新增10道参考结果回归、原路由测试和接口契约检查，共53项。原30题的历史耗时批次未被本次验收替换。

本验收仅覆盖固定销售样例和规则模式。用例参与了修复定位，不是独立盲测集；未验证真实模型、复杂关联、库外数据适配或RAG忠实度。样例只有3名销售员，Top-3题不足以评价大量候选下的排名截断；尚未系统覆盖NULL、重复关联及全部时间表达。本批为后端API验收，不宣称重新完成浏览器页面验收。
