# 多模态数据驱动的可解释精准问数/问答智能体


用自然语言**同时**问数据库和知识库，并把推理过程完整摊开：实际执行的 SQL、命中的表与字段、检索到的片段与相关度、每一步工具调用的输入输出、以及口径不足时的澄清反问。**每条回答都能按 `trace_id` 原样回放**，而不是只给一个结论。

- **自然语言问数**：将问题转为只读 SQL，支持当前演示业务的统计、分组、排名和关联查询，展示结果表格与适用的图表。
- **文档问答**：从已配置的 PDF、Markdown 和 TXT 知识库中查找依据，回答问题并展示引用来源。
- **混合查询**：结合数据库结果与文档内容，回答同时涉及数据和知识的问题。
- **澄清交互**：条件不明确时提示补充指标、时间范围或查询维度。
- **过程可追溯**：展示 SQL、使用的表字段、检索片段及工具执行记录。
- **双模式运行**：支持真实模型调用；未配置模型时，可用规则与本地资料完成基础演示。

## 一、核心亮点

| # | 亮点 | 一句话说明 |
|---|---|---|
| 1 | **受约束的智能体编排** | 路由与校验由**确定性代码**完成。模型可以自由组织表述，但不能自行决定"我说的算不算证据" |
| 2 | **业务语义层驱动** | 指标、别名、维度、口径、过滤取值全部来自 `data/schema_description.json`，路由 / NL2SQL / 澄清话术读同一份配置 |
| 3 | **程序化证据校验** | 答案产出后用代码复核：回答里的数字能否在 SQL 结果或引用片段中找到出处；缺失则压低置信度并显式提示 |
| 4 | **全链路可解释** | SQL、Schema Linking 依据、检索片段与分数、引用页码/章节、工具调用链、置信度，全部落盘且可回放 |
| 5 | **检索回退** | 向量检索异常或证据不足时尝试关键词检索；证据缺失时给出提示。回退机制不保证所有问题均能正确回答 |

---

## 二、系统架构

```mermaid
flowchart TB
    U["用户<br/>自然语言问题 + 图片/PDF"] --> FE["Streamlit 前端<br/>结果表格 · 引用来源 · 置信度 · 澄清交互"]
    FE -->|"POST /api/ask"| API["FastAPI 服务层"]
    API --> AG["Agent 编排器"]

    AG --> R1["① 意图路由<br/>规则 + 证据打分"]
    R1 --> R2["② 语义层解析<br/>指标 / 别名 / 时间标准化"]
    R2 --> R3{"③ 分支决策"}

    R3 -->|问数| SQL["NL2SQL<br/>Schema Linking → 生成 → 校验 → 只读执行"]
    R3 -->|问答| RG["RAG<br/>向量检索 → 重排 → 生成（失败回退关键词）"]
    R3 -->|混合| HY["并行双路 + 融合"]
    R3 -->|口径不足| CL["澄清反问"]

    SQL --> EV["④ 程序化证据校验"]
    RG --> EV
    HY --> EV
    EV --> OUT["⑤ 答案 + SQL + 引用 + 置信度 + 工具调用链"]
    OUT --> TR["Trace 落盘 data/traces/*.json"]

    SEM["语义层 schema_description.json"] -.驱动.-> R2
    SEM -.驱动.-> SQL
    DB[("SQLite sales/employees")] -.-> SQL
    DOC["data/docs 语料"] --> VS[("ChromaDB + BGE-small-zh")]
    VS -.-> RG
```

三层职责：**前端**只做呈现与会话；**服务层**只做契约校验与落盘；**Agent 层**只做编排与校验。三个能力模块（NL2SQL / RAG / 语义层）之间只靠冻结的字段契约耦合 —— 任一模块故障都会被兜底，不会拖垮整条链路。

---

## 三、快速开始

### 环境要求

| 项 | 要求 |
|---|---|
| Python | **3.11+**；本轮验收使用 **3.12.10**，其他版本需按依赖兼容情况验证 |
| 操作系统 | 本轮在 Windows 验证；另提供 Linux / macOS 启动脚本 |
| 磁盘 | 包内含约 95 MB 的 BGE 模型文件，解压后的项目文件约 100 MB；Python 环境、依赖和重建索引还需额外空间。模型缓存位于 `data/vector_store/models/`；依赖和缓存就绪后可在本地计算嵌入，缓存缺失时可能需要联网下载 |
| LLM Key | **可选**。不配则进入 MOCK 规则模式，可演示现有问数、文档摘录与澄清流程 |

### 1. 安装依赖

```bash
python -m venv .venv

# Windows powershell
.venv\Scripts\activate
# Git Bash
source .venv/Scripts/activate
# Linux / macOS
source .venv/bin/activate

pip install -r requirements.txt          # 运行必需
pip install -r requirements-ml.txt       # RAG 向量检索与 PDF 解析必需（chromadb + faiss + fastembed + pymupdf）
pip install -r requirements-dev.txt      # 开发测试（pytest）
# 需要完全锁定的传递依赖时：pip install -r requirements.lock.txt
```

### 2. 配置（可选）

```bash
copy .env.example .env      # Windows
cp .env.example .env        # Linux / macOS / Git Bash
```

真实模型模式需在 `.env` 中填入 `LLM_API_KEY`。不填时可运行规则模式，`/health` 返回 `"mock": true`；此模式执行本地 SQL、检索文档并组织规则或摘录式回答，不调用外部大模型。

### 3. 确认已有数据；仅缺失时考虑初始化

本提交包已带数据库、语义配置、10份知识文档和30题主评测集，正常解压后直接进入下一步启动，**不需要重新初始化**。

以下命令仅供确需重建内置样例数据时使用。它会删除并重建样例数据库，并写入配置与部分文档；执行前应备份已有数据，不能用于单独更新索引。

```bash
python scripts/init_data.py
```

生成数据库（`sales` 8 行 / `employees` 5 行）、语义层 `data/schema_description.json`、示例文档与评测集。

> 该脚本**不会覆盖**已存在的 `data/eval/questions.jsonl`（防止把人工维护的 30 题砍回内置模板）。

### 4. 启动后端与前端

```bash
# Windows：两个窗口各跑一条
scripts\start_api.bat
scripts\start_ui.bat
```

```bash
# Linux / macOS / Git Bash: 两个窗口各跑一条
bash scripts/start_api.sh
bash scripts/start_ui.sh
```

浏览器打开 <http://127.0.0.1:8501>，接口文档 <http://127.0.0.1:8000/docs>。

### 5. 运行前检查（可选）

```bash
python -m pytest -q
```

`scripts/prepare_demo.sh` 的第一步会调用初始化脚本重建样例数据，因此不作为保留当前提交数据时的常规自检入口。

不填写密钥也可运行基础演示，页面会显示 MOCK 提示。真实模型模式需保持 `MOCK_LLM=false`。包内模型缓存完整且相关依赖就绪时，首次文档检索会在本地准备索引；缓存缺失时可能需要联网下载。

## 四、目录结构

```
app/
  main.py                     FastAPI 装配：日志、启动自检、/health、/ready、异常兜底
  api/
    routes.py                 POST /api/ask · GET /api/trace/{id} · GET /api/schema
    schemas.py                Pydantic 契约模型（字段名与类型即接口法律）
  core/
    config.py                 Settings（LLM / 服务 / 数据 / 检索 四组，.env 绝对路径加载）
    trace.py                  Trace：step() 上下文管理器 + 落盘 + 耗时
    logging_setup.py          日志（UTF-8 文件 + 终端容错，防 Windows gbk 崩溃）
  services/
    agent.py                  编排：意图路由 / 并行调度 / 证据校验 / 融合 / 兜底
    nl2sql.py                 Schema Linking / SQL 生成 / 校验 / 出错自修复
    rag.py                    语料解析与切片 / 向量检索 / 关键词回退 / 引用溯源
    sql_engine.py             只读执行器：拒绝写操作 + 自动 LIMIT + 超时
    semantic.py               语义层运行时视图（真实取值 / 维度标签 / 数据范围判定）
    semantic_layer.py         指标与时间表达解析（供可解释性输出）
    llm.py                    LLM 客户端（OpenAI 兼容 / 重试 / 超时 / JSON 模式）
  frontend/
    streamlit_app.py          会话式前端：SQL 表格 · 引用来源 · 置信度 · 澄清交互 · 附件上传
data/
  db/demo.sqlite              演示库（sales / employees）
  docs/                       知识库语料（Markdown + TXT + PDF）
  schema_description.json     **语义层**：中文别名 / 同义词 / 枚举 / 业务指标与口径（唯一事实来源）
  eval/questions.jsonl        30 题主评测集；report.md / robustness_report.md 为最近一次报告
docs/
  contract.md                 接口契约（模块协作者必读）
  tech_spec.md                技术实现说明书
  performance_analysis.md     系统效率分析（复杂度 / 规模测试 / 瓶颈）
  demo_script.md              演示脚本（操作步骤 / 预期输出 / 截图说明）
  report_preview.md           初赛设计报告核心亮点预览页
scripts/
  init_data.py                数据层生成器（库 + 语义层 + 文档 + 评测集）
  start_api.* / start_ui.*    启动脚本（可从任意目录执行，默认端口8000/8501）
  run_eval.py                 主评测（30 题）→ data/eval/report.md
  robustness_test.py          鲁棒性专项（20 条）→ data/eval/robustness_report.md
  bench_perf.py               性能基准（复现性能数字）
  verify_multimodal.py        多模态占位链路验证（确认 trace 里出现 mm_parse）
  manual_check.py             手动联调小工具（打印完整响应）
tests/                        契约 / 前端 / 路由 / 冒烟 / Trace 五类测试
```

> **改数据要改生成器**：`data/` 下的库与语义层由 `scripts/init_data.py` 生成，直接改 `schema_description.json` 会在下次重跑时被覆盖。

---

## 五、接口说明

| 方法 | 路径 | 用途 |
|---|---|---|
| POST | `/api/ask` | **主入口**：提问 → 答案 + SQL + 检索片段 + 引用 + 工具调用链 + 澄清反问 |
| GET | `/api/trace/{trace_id}` | 回放整条推理链路（答辩举证 / 离线复盘） |
| GET | `/api/schema` | 数据库结构与中文别名（Schema Linking 依据） |
| GET | `/health` | 存活 + **是否处于 MOCK 模式** + 当前模型 |
| GET | `/ready` | 依赖就绪：数据库 / 文档数 / 向量索引 / LLM Key |
| GET | `/docs` | OpenAPI 交互式文档 |

### 请求示例

```bash
curl -X POST http://127.0.0.1:8000/api/ask \
  -H "Content-Type: application/json" \
  -d '{"question":"查询2024年1月的销售额"}'
```

请求字段：`question`（必填，1–500 字）、`session_id`（可选，多轮复用）、`top_k`（可选，覆盖检索条数）、`debug`（可选）、`image_base64`（可选，多模态占位）。

### 响应要点

```json
{
  "trace_id": "…", "session_id": "…", "route": "sql",
  "answer": "销售额（按产品）：智能终端A 1,250,000、智能终端B 980,000（合计 2,230,000）。",
  "sql": "SELECT product_name AS 产品, SUM(amount) AS 销售额 FROM sales WHERE month = '2024-01' GROUP BY product_name ORDER BY 2 DESC",
  "sql_result": {"columns": ["产品","销售额"], "rows": [["智能终端A",1250000.0], …], "row_count": 2, "truncated": false},
  "schema_used": [{"table":"sales","columns":["amount","month"],"reason":"语义层命中指标「销售额」"}],
  "rewritten_question": "指标=销售额；维度=产品；筛选=month = '2024-01'；表=sales",
  "retrieved_docs": [{"title":"…","source":"….md","page":null,"score":0.85,"content":"…"}],
  "citations": [{"id":1,"title":"差旅费管理制度 / 报销标准","source":"travel_policy.pdf","page":1,"quote":"…"}],
  "steps": [{"step":1,"tool":"receive","status":"ok","elapsed_ms":0,"input":{},"output":"…"}],
  "confidence": 0.85, "need_clarification": false, "clarification_question": null,
  "error": null, "total_ms": 12, "mock": false
}
```

**路由类型**：`sql` 问数 ｜ `rag` 文档问答 ｜ `hybrid` 混合 ｜ `clarify` 需要澄清 ｜ `error` 异常降级。

**工具名清单**（Trace 中 `tool` 字段的合法取值）：
`receive` · `mm_parse` · `intent` · `semantic_resolve` · `schema_linking` · `nl2sql_generate` · `sql_validate` · `sql_execute` · `sql_repair` · `rag_rewrite` · `rag_retrieve` · `rag_rerank` · `rag_generate` · `rag_fallback` · `evidence_check` · `fusion` · `clarify` · `debug_mode`

---

## 六、测试与评测

### 自动化测试

```bash
python -m pytest -q                       # 全部测试，数量以当前收集结果为准
python -m pytest tests/test_contract.py -v   # 契约守卫（改接口字段前必跑）
python -m pytest tests/test_routing.py -v    # 路由回归（按 30 题参数化）
```

> `tests/test_frontend.py` 有3个端到端用例依赖可连接的后端，地址取自 `API_BASE`，默认 `http://127.0.0.1:8000`；未连接时跳过。本轮在Windows既有依赖环境中强制规则模式，连接本机8003服务，78项测试全部通过；这不等于已完成全新机器上的安装验证。

### 主评测（30 题）

```bash
# 需先启动后端
# Windows powershell
.venv\Scripts\python.exe scripts\run_eval.py
# Git Bash
python scripts/run_eval.py
# 或指定地址 / 报告路径
python scripts/run_eval.py --api http://127.0.0.1:8000 --report data/eval/report.md
```

逐题明细与统计写入 `data/eval/report.md`，包含路由命中率、SQL 生成命中、RAG 召回、澄清命中、答案关键词命中与耗时。

### 鲁棒性专项（20 条）

```bash
python scripts/robustness_test.py
```

覆盖错别字 / 别名 / 模糊输入 / 空结果 / 异常输入 5 类各 4 条，报告写入 `data/eval/robustness_report.md`，并附带三项补充检查：服务存活性、业务层穿透（绕过 HTTP 校验直喂 `run_agent`）、反向校验（语料已覆盖的主题不得拒答）。

### 性能基准

```bash
python scripts/bench_perf.py
```

复现复杂度与规模测试数字（SQL 执行随行数、检索随块数、索引效应）。

### 多模态占位验证

```bash
python scripts/verify_multimodal.py http://127.0.0.1:8000
```

上传一张图片的 base64，断言 Trace 中出现 `mm_parse` 步骤，并附带对照组（不带图片时不应出现）。

### 分批保存的评测与验收结果

> 下表规则模式采用2026年10月17日主评测的预热后批次；真实模型采用10月10日历史记录。代码、语料和运行条件不完全一致，分别报告，不据此直接比较模式优劣。

| 指标 | 规则模式（主评测批次） | 历史真实模型（配置名 `deepseek-chat`） |
|---|---|---|
| 路由命中率 | 30/30 = 100% | 30/30 = 100% |
| 答案关键词命中 | 30/30 = 100% | 29/30 = 96.7% |
| SQL非空 / RAG片段非空 / 澄清触发 | 10/10 · 15/16 · 2/2 | 10/10 · 15/16 · 2/2 |
| 服务端平均耗时 | 21 ms（中位数30 ms，最长41 ms） | 1961 ms（中位数1064 ms，最长7577 ms） |
| 鲁棒性（20 条） | 18/20 = 90% | 16/20 = 80% |

主评测包含SQL 10题、RAG 16题、混合2题、澄清2题。RAG的15/16仅表示候选片段非空，另1题为库外拒答；非空、关键词命中和引用编号有效均不能代替答案正确性或忠实度评价。首次文档检索准备的独立批次平均225 ms、最长6114 ms，未与预热后批次混算。记录见 `data/eval/acceptance_final_20261017/`。

修复后的专项验收另行保存，不与30题主评测合并计算准确率：

- 基础单表SQL：10题执行结果与独立参考结果匹配，见 `data/eval/sql_single_table_acceptance_20261017_after_fix/report.md`。
- 固定单文档RAG：复用既有10道差旅题，在《差旅费管理制度.md》的隔离副本上检查正确证据、答案要点、适用条件及引用支持，10题通过；见 `data/eval/rag_single_doc_acceptance_20261017_after_fix/report.md`。不代表完整知识库或真实模型问答效果。
- 页面澄清：两例规则模式从追问、补充提交到SQL执行的结果符合参考值，见 `data/eval/clarification_acceptance_20261017/report.md`；不代表其他场景或持续多轮上下文已验证。
- 完整API响应性能：1000行与10000行销售测试库各预热3次、测量30次，客户端平均16.86 ms与17.61 ms；仅为固定SQL问题的规则模式串行基线，见 `data/eval/api_sql_scale_benchmark_20261017/report.md`。

历史真实模型成绩保留原批次含义，尚未针对本轮全部修复重新验收。规则模式不调用外部大模型；本地检索仍需提前准备依赖和模型缓存。

本轮已选定《差旅费管理制度.md》作为差旅演示的统一口径，将 `差旅费报销制度.md` 整理为配套流程说明，并同步制度汇编的超额审批条件。原Markdown主制度与文本PDF内容保持不变，语料仍为10份。已显式重建10份语料的索引；完整知识库上的12道差旅问题均通过规定的答案要点、条件及引用检查，见 `data/eval/policy_unification_20261017/report.md`。这说明所选条款已统一，不代表实现了通用多文档冲突消解算法。

复现本次差旅核对：先按上文启动规则模式后端，再运行 `python scripts/verify_travel_policy.py --api http://127.0.0.1:8000 --out <新的结果目录>`。使用新目录时，先从上述证据目录复制 `reference_cases.json` 与 `canonical_policy.md`，以保留预先确定的参考依据。

---

## 七、常见问题

| 现象 | 原因与解决 |
|---|---|
| `/health` 显示 `"mock": true` | `.env` 未配 `LLM_API_KEY`（或设了 `MOCK_LLM=true`）。填好后**重启后端**；不填也能完整演示，只是回答为规则模板 |
| `/ready` 显示 `"status": "degraded"` | 正常现象：该字段要求"库存在**且** LLM 已配置"才返回 `ready`，MOCK 模式下必然是 `degraded` |
| `/ready` 里 `"docs": 6` 与目录里文件数不符 | 该计数只统计 `.md/.txt/.markdown`，**不含 PDF** |
| 页面提示"后端未连接" | 后端没起，或端口不一致。先启动后端；换端口要同步设 `API_BASE`（如 `set API_BASE=http://127.0.0.1:8001`） |
| 启动报端口被占用 | 按提示关掉占用进程，或 `set API_PORT=8001` 后重跑 `start_api.bat` |
| 首次文档问答卡 2–3 秒 | 向量模型加载，属进程级一次性成本。演示前先预热 |
| 模型未下载 / 向量检索不可用 | `fastembed` 首次运行会下载 `BAAI/bge-small-zh-v1.5`（约 95 MB，缓存在 `data/vector_store/models/`）。国内网络需设置镜像 `HF_ENDPOINT=https://hf-mirror.com`，否则下载失败并自动降级为关键词检索（功能不中断，但召回质量下降） |
| 查询报"数据库不存在" | 跑 `python scripts/init_data.py` 重建数据层 |
| 改了 `schema_description.json` 没生效 | 该文件由 `scripts/init_data.py` 生成，重跑会被覆盖 —— 请改生成器对应段落 |
| `ModuleNotFoundError: No module named 'app'` | 未从仓库根目录执行。启动脚本会自动 `cd`，手动执行时请先切到根目录 |
| 控制台 `UnicodeEncodeError` | Windows gbk 控制台遇到 emoji。启动脚本已设 `PYTHONUTF8=1`；手动跑脚本时先 `$env:PYTHONIOENCODING="utf-8"` |
| 问数答不出来、只让澄清 | 提问缺少时间/维度口径（如"销售额是多少"）。补上"2024年1月""按地区"即可 |
| 文档问答回答"未找到" | 触发了两道拒答判据（分数下限 + 关键信息词不在语料中），说明知识库确实没覆盖 |
| 评测/演示请求每个都慢约 2 秒 | Windows 上 `localhost` 会优先解析为 IPv6 `::1`，而后端监听 IPv4 → 每次都要等回退。**统一用 `127.0.0.1`**（本项目脚本与前端默认已是） |
| 后端用 `--host ::` 后 `127.0.0.1` 连不上 | Windows 的 `IPV6_V6ONLY` 默认为 1，`::` 是 IPv6 单栈。请用 `--host 0.0.0.0`（默认），或显式设 `IPV6_V6ONLY=0` 再绑 `::` |
| `pytest` 出现 `sss` 跳过 | 3个前端端到端用例未连通后端；检查 `API_BASE` 与实际端口是否一致。跳过与通过分别报告，测试总数以当前收集结果为准 |

---

## 八、协作与契约

- **接口契约**：`docs/contract.md`。改字段先沟通 —— 否则字段会被 Pydantic 静默丢弃，功能"写了但页面看不见"。
- **模块边界**：`app/services/` 下各模块内部自由实现，只要 `query()` 返回的字典字段名与类型对齐契约即可。
- **异常处理**：子模块失败返回结构化降级结果（`error` 字段 + 置信度下调），**不得向外抛异常**。
- **分支**：`feat/a-core`（集成主干）、`feat/nl2sql`、`feat/rag`。

---

## 九、致谢

本作品由团队三人协作完成：A（架构 / Agent 编排 / 可解释性 / 前端 / 工程化）、B（NL2SQL 与 LLM 路径）、C（RAG 与向量检索）。感谢「中国电子杯」ICT 大赛提供的赛题与评审反馈机会。
