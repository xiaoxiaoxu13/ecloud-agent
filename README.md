# 多模态可解释问数 / 问答智能体

「中国电子杯」ICT 大赛赛题八参赛项目：将自然语言问题路由到数据库查询、知识库问答或两者结合，并展示答案对应的 SQL、表字段、文档片段、引用来源和工具执行记录。

项目采用 **FastAPI + Streamlit + SQLite**，支持真实 LLM 与规则兜底两种运行方式。核心目标是让用户既能看到结果，也能核对依据。`trace_id` 可回放工具执行链路；“可解释”指可检查的执行记录与证据，不代表公开模型内部思维过程。

> 本文依据截至 **2026-10-10** 已合入主分支的代码与仓库评测材料整理。文本问数、文档问答、混合查询与澄清已实现；上传入口已接入，但图片 / PDF 上传内容解析仍为占位，尚无 OCR 或视觉理解能力。

## 1. 已实现的功能

### 自然语言问数（NL2SQL）

- 从语义层读取中文表字段名、别名、指标公式、枚举和默认统计口径，完成 Schema Linking。
- 配置模型后，优先使用 LLM 做语义匹配、生成 SQL 和组织回答；模型不可用或生成失败时，在相应环节回退规则与模板。
- 支持当前演示业务中的人员 / 地区 / 产品 / 月份过滤、聚合、排名、季度、环比及销售与员工表关联查询。
- SQL 校验后通过 SQLite 只读连接执行，拒绝写操作、限制返回行数；执行失败时，LLM 路径最多尝试一次 SQL 修复。
- 返回 SQL、结果表格、使用的表字段、问题改写、耗时和错误信息。缺少指标或统计范围时给出澄清提示。

这些能力以当前语义层与演示数据为基础，不等同于已验证任意数据库、任意业务问题的通用 Text-to-SQL。

### 文档问答（RAG）

- 支持 **PDF、Markdown（`.md` / `.markdown`）和 TXT**；PDF 提取文本与真实页码，纯文本文件的 `page` 为 `null`。
- 使用 **Chroma + FastEmbed + `BAAI/bge-small-zh-v1.5`** 做本地中文向量检索；当前集合名为 `rag_docs_day1_bge_zh`。
- 向量索引覆盖上述文档类型，首次查询检查并按需构建索引；向量检索失败、为空或相关性不足时回退关键词检索。
- 结合检索分数与关键词匹配做规则重排，返回片段、原始分数、重排分数、引用编号和命中文本。
- 有模型时基于召回内容生成带引用的回答；MOCK 或生成失败时使用抽取式兜底。语料未覆盖时返回资料不足提示。
- 回退原因记录在 `rag_fallback` 等 Trace 步骤中。向量路径发生异常后会在本进程内停止重试，修复后需重启。

当前重排是规则组合，未接入独立的 Cross-Encoder 模型。检索分数、引用编号有效和最终答案事实正确，需要分别验证。

### Agent 编排与证据检查

- 根据关键词、语义层指标和数据范围，路由到 `sql`、`rag`、`hybrid` 或 `clarify`。
- 混合查询并行调用问数和问答，再通过 LLM 或模板融合数字与文档依据；分支异常保留错误记录和可用证据。
- `semantic_resolve` 展示别名归一化、指标口径和时间范围解析。
- `evidence_check` 检查 SQL 结果、引用范围及部分数字证据；证据不足时给出警告、降低置信度或提示补充资料。
- 工具步骤与耗时落盘，可通过 `trace_id` 回放。

证据检查是启发式检查，不能替代完整事实核验；`confidence` 也不是经校准的正确概率。

### 前端交互

- Streamlit 提供提问、示例问题、运行模式提示和结果展示。
- 展示 SQL 表格与适用的柱状图、Schema Linking、来源、检索片段、命中文本和工具步骤。
- 澄清后可提交补充信息，将原问题与补充内容合并后重新提问。
- 页面保存最近问答历史，支持图片 / PDF 上传并传递 `image_base64`。

**当前边界：**历史展示与会话 ID 已有，但主入口尚未向 NL2SQL 传递历史对话，不能宣称完整的后端多轮上下文理解。上传文件只记录接收与 `mm_parse` 占位步骤；知识库 PDF 文本解析与用户上传附件解析是不同链路。

## 2. 系统流程

```text
用户问题（可附上传文件）
        │
        ▼
Streamlit → POST /api/ask → Trace / 意图路由 / 语义解析
        │
        ├─ sql     → Schema Linking → SQL 生成 / 校验 → 只读执行 → 答案
        ├─ rag     → 文档切块 / 向量检索 → 关键词兜底 → 规则重排 → 引用答案
        ├─ hybrid  → SQL 与 RAG 并行 → 证据检查 → 融合
        └─ clarify → 提示补充指标、时间或维度
        │
        ▼
结构化响应：答案 + 数据 / 文档证据 + 工具步骤 + 耗时 + 错误 / 澄清提示
        │
        └─ data/traces/<trace_id>.json → GET /api/trace/{trace_id}
```

上传文件目前只进入占位接收步骤，不参与真实内容识别。

## 3. 快速开始

以下命令在仓库根目录执行。项目使用现代 Python 类型语法；仓库依赖文件记录了 Python 3.14 的安装情况，其他版本与平台请以实际安装结果为准。

### Windows PowerShell

```powershell
git clone https://github.com/xiaoxiaoxu13/ecloud-agent.git
cd ecloud-agent
python -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 向量检索与 PDF 解析所需依赖：基础 requirements.txt 尚未列全
& .\.venv\Scripts\python.exe -m pip install PyMuPDF==1.28.2 chromadb==1.5.9 fastembed==0.8.1

# 仅在还没有 .env 时复制，随后用编辑器填写本地配置
Copy-Item .env.example .env
```

仓库已包含演示库、语义层、知识库和评测题，可以直接启动。确需重建演示数据时运行：

```powershell
& .\.venv\Scripts\python.exe scripts\init_data.py
```

**注意：**`init_data.py` 会重建数据库、语义层和内置文档；现有评测集会保留，生成器内置模板只有 15 题，仓库评测集已扩充为 30 题。修改演示数据前先保留自己的版本，语义层的持久修改需同步到生成器，避免重建覆盖。

分别在两个终端运行：

```powershell
# 终端 1：后端
.\scripts\start_api.bat
```

```powershell
# 终端 2：前端
.\scripts\start_ui.bat
```

- 前端：[http://127.0.0.1:8501](http://127.0.0.1:8501)
- 健康检查：[http://127.0.0.1:8000/health](http://127.0.0.1:8000/health)
- 接口文档：[http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)

### Git Bash / Linux / macOS

```bash
git clone https://github.com/xiaoxiaoxu13/ecloud-agent.git
cd ecloud-agent
python -m venv .venv
source .venv/bin/activate             # Windows Git Bash 用 source .venv/Scripts/activate
python -m pip install -r requirements.txt
python -m pip install PyMuPDF==1.28.2 chromadb==1.5.9 fastembed==0.8.1
cp .env.example .env                  # 已有 .env 时跳过
bash scripts/start_api.sh             # 终端 1
bash scripts/start_ui.sh              # 终端 2
```

### LLM 与离线模式

在本地 `.env` 中配置：

```dotenv
LLM_API_KEY=填写自己的密钥
LLM_BASE_URL=https://api.deepseek.com
LLM_MODEL=deepseek-chat
LLM_TIMEOUT=60
LLM_MAX_RETRIES=2
MOCK_LLM=false
TOP_K=5
SQL_MAX_ROWS=200
SAVE_TRACES=true
```

LLM 封装请求 `${LLM_BASE_URL}/v1/chat/completions`，更换兼容服务时确认路径，避免重复添加 `/v1`。

- **真实 LLM：**Key 非空且 `MOCK_LLM=false`，问数与问答链路会尝试模型调用。
- **MOCK / 离线基线：**Key 留空或 `MOCK_LLM=true`，SQL 仍查询实际演示库，RAG 仍检索本地文档，回答使用规则、模板或抽取式兜底。
- `/health` 的 `mock` 表示配置模式；即使 `mock=false`，单个环节仍可能回退规则。调用与回退情况应结合 Trace 判断，配置 Key 不等于调用成功。

`.env`、密钥、日志、Trace、向量库与模型缓存不应提交。服务默认绑定 `0.0.0.0`；仅本机使用时可在启动终端设置 `API_HOST=127.0.0.1`。现有脚本通过终端环境变量选择绑定地址和端口。

### 构建 / 更新知识库索引

首次构建需要下载嵌入模型，模型缓存与向量索引保存在 `data/vector_store/`。建议演示前完成构建和预热。

```powershell
& .\.venv\Scripts\python.exe -c "from app.services.rag import _build_pdf_index; import json; print(json.dumps(_build_pdf_index(), ensure_ascii=False))"
```

`_build_pdf_index()` 是兼容旧名称的入口，当前会构建所有支持的文档格式。新增、删除或修改文档后，建议停止后端、显式运行上述命令，再重启；自动指纹主要依据切片 ID 与模型名，不能保证识别所有正文修改。

不安装向量依赖时可运行关键词兜底，但不能作为向量检索验证。`requirements-ml.txt` 也不是当前 RAG 的完整依赖清单，上述三项补充依赖应单独确认。

## 4. 演示问题与数据口径

SQLite 演示库包含 `sales`（8 行）和 `employees`（5 行）；数据为演示样本，不代表真实企业经营成果。

推荐演示顺序：

1. **问数：**“查询2024年1月的销售额”——看结果、SQL、字段与耗时。
2. **业务口径：**“销售冠军是谁”——看默认过滤条件与排名。
3. **问答：**“差旅费报销上限是多少？”——看答案、引用、片段与检索方式。
4. **混合：**“查询张伟的销售额，并总结他的成功方法论”——看数字与方法论的两路证据。
5. **澄清：**“业绩增长怎么样”——看补充指标与范围的提示。
6. **资料不足：**“公司2025年的战略规划是什么”——看拒答与证据记录。

不要混用不同指标口径。例如“销售冠军”只统计已完成订单；普通销售额与销售冠军应分别核对各自公式和默认过滤。文档与数据库不一致时，应展示并解释冲突。

更多步骤见 [演示脚本](docs/demo_script.md)。

## 5. API 与响应证据

- `POST /api/ask`：统一问数 / 问答入口。
- `GET /api/trace/{trace_id}`：读取已落盘工具链路，需开启 `SAVE_TRACES`。
- `GET /api/schema`：数据库结构与语义层描述。
- `GET /health`：存活、版本、模型配置模式。
- `GET /ready`：数据库、文档、索引目录与 LLM 配置检查。
- `GET /docs`：OpenAPI 交互文档。

PowerShell 请求示例：

```powershell
$body = @{
    question = '查询2024年1月的销售额'
    session_id = 'demo-01'
    top_k = 5
    debug = $false
} | ConvertTo-Json
Invoke-RestMethod -Uri 'http://127.0.0.1:8000/api/ask' -Method Post `
    -ContentType 'application/json; charset=utf-8' -Body ([System.Text.Encoding]::UTF8.GetBytes($body))
```

请求字段：`question` 必填（1–500 字符）；`session_id` 可选（最多 64 字符）；`top_k` 可选（1–20）；`debug` 可选；`image_base64` 可选（上传接收占位）。

响应重点字段：

- 标识与结论：`trace_id`、`session_id`、`route`、`answer`。
- 问数证据：`sql`、`sql_result`、`schema_used`、`rewritten_question`。
- 问答证据：`retrieved_docs`、`citations`、`retrieval`。
- 执行与降级：`steps`、`total_ms`、`confidence`、`error`、`mock`。
- 澄清：`need_clarification`、`clarification_question`。

业务路由主要为 `sql` / `rag` / `hybrid` / `clarify`，异常兜底可返回 `error`。错误也可能保留业务路由，调用方需同时检查 `error`、SQL 执行错误和步骤。

`/ready` 属于轻量检查：文档计数不包含 PDF，向量“已建”主要检查目录是否有内容；`ready` 不代表模型连通或检索质量已验证，仍需实际查询。

## 6. 评测与验证

`data/eval/questions.jsonl` 是**项目维护的 30 题评测集**，覆盖问数、问答、混合和澄清，不是赛事主办方发布的官方测试集。

### 仓库已有结果

- [主评测报告](data/eval/report.md)：2026-10-10 记录路由命中 **30/30**、答案关键词命中 **29/30**、SQL 生成命中 **10/10**、RAG 非空召回 **15/16**、澄清命中 **2/2**，平均耗时 **1961 ms**。RAG 包含资料不足题，非空召回计数不能直接理解为答案准确率。
- [鲁棒性报告](data/eval/robustness_report.md)：同日记录 **16/20** 通过，覆盖错别字、别名、模糊输入、空结果和异常输入；该次未出现 5xx 或崩溃。报告列出“销售客是多少”“数据查一下”与两道 1999 年空结果问题的失败，不能宣称边界问题全部解决。
- [真实 LLM 演示报告](data/eval/llm_demo_report.md)及 `llm_demo_1.json` 至 `llm_demo_4.json`：保存 SQL、RAG、混合、澄清四个固定问题的真实调用证据；四个案例不代表整个评测集均已完成事实复核。
- [历史 RAG 回归](data/eval/c_rag_improvements_results.json)：旧集合 `rag_documents_bge_zh_v2`、`top_k=2` 下，10 道差旅题的检索命中、预期值匹配和引用编号有效均为 10/10。该报告是模块级历史证据，不是当前索引版本或完整 Agent 链路的重新验收，且尚未做独立人工复核。

以上数字来自保存的报告，不是本 README 编写时新跑出的成绩；“路由 100%”不能写成“答案准确率 100%”。报告可能早于最新修复提交，重新验收需明确代码版本、模型、数据、检索方式与模式。

[效率分析](docs/performance_analysis.md)记录规则 / MOCK 路径与合成数据规模实验，部分端到端耗时是推算；不能与真实 LLM 的秒级响应混用，也不能作为生产并发性能承诺。

### 运行测试与生成新报告

```powershell
& .\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt

# 强制离线模型模式，避免测试调用付费 API；向量路径仍可能首次下载模型
$env:MOCK_LLM = 'true'
& .\.venv\Scripts\python.exe -m pytest -q
& .\.venv\Scripts\python.exe -m pytest tests\test_contract.py tests\test_routing.py -v
```

测试覆盖接口契约、服务冒烟、语义路由、Trace 和 Streamlit AppTest。MOCK 测试通过不能证明真实模型答案正确。测试终端设置的 `MOCK_LLM` 环境变量会覆盖 `.env`；之后若在同一终端启动真实模型服务，需先运行 `Remove-Item Env:MOCK_LLM` 或换新终端。

先启动后端，再在另一终端运行（自定义输出文件，保留原报告）：

```powershell
& .\.venv\Scripts\python.exe scripts\run_eval.py --api http://127.0.0.1:8000 --report .tmp\eval-current.md
& .\.venv\Scripts\python.exe scripts\robustness_test.py --api http://127.0.0.1:8000 --report .tmp\robustness-current.md
```

`run_eval.py` 的退出码主要检查路由命中与请求失败，即使为 0，也需阅读答案关键词与其他质量指标。

真实 LLM 演示可运行 `scripts/test_llm.py`，会调用本地后端并覆盖 `data/eval/llm_demo_*.json`，运行前保留旧证据。效率实验入口为 `scripts/bench_perf.py`。

Git Bash 可运行 `bash scripts/prepare_demo.sh` 做集中自检；**该脚本会重建演示数据，且配置 Key 时会测试真实 LLM**，运行前确认本地数据可重建，它不等同于纯只读检查。

## 7. 目录与协作

```text
app/
  main.py                       FastAPI、健康检查、异常响应
  api/routes.py                 问数问答、Trace 与 Schema API
  api/schemas.py                Pydantic 请求 / 响应契约
  core/config.py                .env 与项目配置
  core/trace.py                 工具步骤、耗时与落盘
  core/logging_setup.py         日志与编码处理
  services/agent.py             路由、并行编排、融合、证据检查
  services/semantic.py          语义层加载、指标与数据库取值
  services/semantic_layer.py    别名、指标、时间范围解释
  services/nl2sql.py            LLM / 规则问数、校验与修复
  services/rag.py               文档解析、向量 / 关键词检索、重排、引用
  services/sql_engine.py        SQLite 只读执行与返回行数限制
  services/llm.py               模型调用、超时、重试与用量记录
  frontend/streamlit_app.py     提问、结果、澄清、来源与链路展示
data/
  db/demo.sqlite                已纳入 Git 的演示库
  db/schema.sql                 表结构
  schema_description.json       中文语义层、指标公式与口径
  docs/                         PDF / Markdown 等知识库
  eval/                         评测集、报告、LLM 与历史 RAG 证据
  vector_store/                 向量索引与模型缓存（不提交）
  traces/                       执行链路（不提交）
scripts/
  init_data.py                  演示库、语义层、文档与初始评测生成
  start_api.bat / start_api.sh   后端启动
  start_ui.bat / start_ui.sh     前端启动
  run_eval.py                   主评测
  robustness_test.py            鲁棒性测试
  test_llm.py                   四问题真实模型演示
  verify_multimodal.py           上传字段 / 占位链路检查
  bench_perf.py                 合成数据性能实验
  prepare_demo.sh               数据重建与演示自检
tests/                          契约、冒烟、路由、Trace、前端测试
docs/                           接口契约、技术说明、演示与报告材料
```

- 字段、类型与工具名约定见 [接口契约](docs/contract.md)；改公共字段时同步检查 Agent、API 和前端。
- 问数保留 `app.services.nl2sql.query`、问答保留 `app.services.rag.query` 入口，内部实现可演进。
- 数据与语义层修改后重启进程，文档修改必要时重建索引，避免缓存沿用旧内容。
- 队友提交前先同步主分支；使用功能分支、只暂存本次改动，避免旧 README、运行报告和本地配置混入。
- 更多材料见 [技术文档](docs/tech_spec.md)、[报告预览](docs/report_preview.md)与 [效率分析](docs/performance_analysis.md)。材料可能保留历史阶段描述，最终以当前代码与可复现结果为准。

## 8. 常见问题

- **`mock=true`：**检查 Key 与 `MOCK_LLM`，修改后重启后端。
- **前端未连接：**确认后端已启动；自定义后端端口时，在前端启动终端设置 `API_BASE`，如 `$env:API_BASE='http://127.0.0.1:8001'`。
- **端口被占用：**选择其他端口，如后端启动前设置 `$env:API_PORT='8001'`。`.bat` 不提供与 `.sh` 相同的端口预检查。
- **数据库缺失：**检查路径；演示库需要重建时运行 `scripts/init_data.py`，不要沿用已移除的 `seed_db.py`。
- **向量依赖 / 模型下载失败：**确认 PyMuPDF、Chroma、FastEmbed 与模型访问；检查 `rag_fallback`，修复后重启。
- **新增文档未生效：**确认格式和 `DOCS_DIR`，显式重建索引并重启。
- **资料不足：**确认语料是否覆盖主题，核对片段与引用；非空召回不保证答案有依据。
- **问数要求澄清：**补充指标、人员 / 地区或时间范围，检查语义层是否支持该问题。
- **中文编码错误：**启动脚本已设置 UTF-8；手动执行可设置 `$env:PYTHONUTF8='1'` 和 `$env:PYTHONIOENCODING='utf-8'`。
- **上传后未识别：**目前是占位能力，上传成功不代表 OCR 或多模态问答已完成。

## 9. 当前限制与后续方向

1. 接入真实 OCR / 视觉模型，完成截图与上传附件解析，并补对应评测。
2. 将历史对话接入主编排，验证代词、省略问题、澄清续问与跨轮口径。
3. 扩展样本，分别评测 SQL 数值正确性、检索相关性、引用完整性与回答忠实度。
4. 改进错别字、模糊问句和越界时间处理，重跑鲁棒性失败案例。
5. 改进索引正文变更检测、缓存、规模与并发验证；部署场景再补鉴权、访问控制和监控。

当前项目是可演示、可追溯的业务原型；已实现能力、历史评测和后续计划分别列明，不以演示案例替代生产验收。
