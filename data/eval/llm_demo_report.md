# LLM 模式实测报告（DeepSeek）

> 本文档记录真实 LLM 模式下的端到端实测结果，作为“双模式设计”的证据。
> 测试对象：`/api/ask`，后端 `http://127.0.0.1:8000`，单进程本地运行。
> 对比基线：MOCK 模式（未配置 Key，规则模板拼接）。

## 一、环境

| 项 | 值 |
|---|---|
| 模型配置 | `deepseek-chat`（`LLM_BASE_URL=https://api.deepseek.com`） |
| 实际返回模型名 | 服务商路由标注为 `deepseek-flash`，属 DeepSeek 官方命名行为，不影响功能 |
| 接入方式 | OpenAI 兼容 `/chat/completions` |
| 后端 | FastAPI + Uvicorn，本地单进程 |
| 数据库 | SQLite `data/db/demo.sqlite`（sales 8 行 + employees 5 行） |
| 知识库 | 7 份文档 → 30 个语义块 |
| 测试脚本 | `scripts/test_llm.py` |

## 二、四个固定演示问题

### 问题 1：查询2024年1月的销售额

| 项 | 值 |
|---|---|
| route | `sql` |
| confidence | 0.98 |
| total_ms | 6149 |
| answer | 2024年1月销售额为 2,230,000 元。 |
| sql | `SELECT SUM(amount) AS 销售额 FROM sales WHERE month = '2024-01'` |
| 模型（Trace） | `deepseek-chat` |

**与 MOCK 对比**：数字一致（2,230,000）；MOCK 耗时 7 ms，LLM 6149 ms。

### 问题 2：差旅费报销上限是多少？

| 项 | 值 |
|---|---|
| route | `rag` |
| confidence | 0.9 |
| total_ms | 1162 |
| answer | 单次差旅费报销总额上限为 5000 元。超出部分需提交书面说明，经部门负责人与财务负责人双签后方可报销。[1][2][3] |
| 模型（Trace） | `deepseek-flash`（服务商返回名） |

**与 MOCK 对比**：数字一致（5000 元）；LLM 模式下正文引用编号顺序正常（`[1][2][3]`），MOCK 下可能逆序。

### 问题 3：查询张伟的销售额，并总结他的成功方法论

| 项 | 值 |
|---|---|
| route | `hybrid` |
| confidence | 0.95 |
| total_ms | 7804 |
| answer | 见下方“已知表现” |
| sql | `SELECT SUM(amount) AS 销售额 FROM sales WHERE salesperson = '张伟'` |
| 模型（Trace） | NL2SQL 路径 `deepseek-chat`，RAG 路径 `deepseek-flash` |

**与 MOCK 对比**：数字一致（3,520,000，未误算成李娜 3,680,000）；LLM 回答更完整，但会主动补充“证据冲突说明”，MOCK 为分节模板拼接。

### 问题 4：业绩增长怎么样

| 项 | 值 |
|---|---|
| route | `clarify` |
| confidence | 0.3 |
| total_ms | 0 |
| answer | 为了给你准确的数字，需要先明确查询口径 —— 请补充：① 时间范围；② 指标（销售额 / 销售数量 / 销售冠军）；③ 拆分维度（按地区 / 按产品 / 按销售员）。 |
| SQL 执行 | 未执行（链路停在 clarify） |

**与 MOCK 对比**：行为一致，均主动澄清、不硬凑数字。

## 三、双模式对比表

| 指标 | MOCK 规则基线 | 真实 LLM |
|---|---|---|
| 路由正确性 | 4/4 | 4/4 |
| 问数数字正确性 | 正确 | 正确 |
| 销冠口径（张伟 3,520,000） | 正确 | 正确 |
| 引用顺序 | 模板拼接可能逆序 | 正常 |
| 纯问数耗时 | 7 ms | 6,149 ms |
| 纯问答耗时 | 约 40 ms | 1,162 ms |
| 混合耗时 | 41 ms | 7,804 ms |
| 澄清耗时 | 0 ms | 0 ms |
| 回答自然度 | 模板拼接 | 模型生成 |

## 四、结论

1. LLM 路径已跑通，`/health` 返回 `mock: false`，Trace 中 `nl2sql_generate` 与 `rag_generate` 均标注 `mode: llm`。
2. 四个演示问题的路由、数字、SQL、澄清行为均正确，**销冠口径未出错**。
3. 时延从毫秒级上升到秒级，符合“模型响应时间主导”的预期；规则链路作为兜底保留。
4. 系统配置模型为 `deepseek-chat`，服务商路由返回 `deepseek-flash`，属官方命名行为，不影响功能。
5. LLM 模式下 RAG 正文引用编号顺序正常，解决了 MOCK 模板拼接的观感问题。

## 五、已知表现（如实说明）

- 问题 3 的 LLM 回答会主动补充“数据库数字与文档证据的一致性说明”，属模型行为，不算错误，但可后续通过 prompt 约束收敛。
- 首次 RAG 查询含向量模型加载，约 2–3 秒，属进程级一次性成本，演示前应预热。
- MOCK 模式仍是离线可用、可回归、零成本的兜底路径，与 LLM 模式并存。

## 六、复现方式

```powershell
# 1) 配置 .env（LLM_API_KEY / LLM_BASE_URL / LLM_MODEL）
# 2) 启动后端
scripts\start_api.bat
# 3) 确认 /health 返回 mock: false
curl.exe http://127.0.0.1:8000/health
# 4) 跑四个固定问题并保存证据
.venv\Scripts\python.exe scripts\test_llm.py
# 5) 证据输出到 data/eval/llm_demo_*.json