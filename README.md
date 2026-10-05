# 多模态可解释问数/问答智能体

「中国电子杯」ICT 大赛参赛作品。用自然语言同时问**数据库**和**知识库**，并且把推理过程完整摊开给用户看：
生成的 SQL、命中的表字段、检索到的片段与得分、每一次工具调用、以及需要澄清时的反问。

核心特征：**每一步都可追溯**（`trace_id` 可回放整条链路），而不是只给一个答案。

---

## 一、快速开始

### Windows（推荐，两条命令各开一个窗口）

```bat
scripts\start_api.bat        :: 后端 http://127.0.0.1:8000
scripts\start_ui.bat         :: 前端 http://127.0.0.1:8501
```

### Git Bash / Linux / macOS

```bash
python -m venv .venv
source .venv/Scripts/activate      # Windows Git Bash；Linux/macOS 用 .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env               # 填入 LLM_API_KEY（不填会走 MOCK 模式）

python scripts/seed_db.py          # 生成演示数据库 data/db/demo.sqlite
bash scripts/start_api.sh          # 终端 1
bash scripts/start_ui.sh           # 终端 2
```

**演示前一键自检**（Day6 / 答辩当天只跑这一条）：
```bash
bash scripts/prepare_demo.sh
```

> 没配 `LLM_API_KEY` 也能跑：系统自动进入 MOCK 模式，`/health` 会显示 `"mock": true`，
> 前端侧边栏会给出黄色告警 —— 目的是避免"看起来跑通了、其实是占位文本"。

---

### RAG 补充配置

在仓库根目录执行（Windows PowerShell）：

```powershell
.\.venv\Scripts\python.exe -m pip install PyMuPDF==1.28.2 chromadb==1.5.9 fastembed==0.8.1
.\.venv\Scripts\python.exe -c "from app.services.rag import _build_document_index; import json; print(json.dumps(_build_document_index(), ensure_ascii=True))"
```

首次构建索引需要下载中文嵌入模型 `BAAI/bge-small-zh-v1.5`。
模型缓存和 Chroma 向量库保存在 `data/vector_store/`，不提交 Git，可在本地重新生成。

支持 PDF、Markdown（`.md` / `.markdown`）和 TXT。新增或修改文档后，停止后端、运行上述重建命令，再启动后端。
PDF 返回真实页码，Markdown 和 TXT 返回 `page=None`。忽略空白后正文完全相同的文档只索引一份，优先保留 PDF；章节内容部分重合的不同文档仍保留。
当前使用独立集合 `rag_documents_bge_zh_v2`，旧 PDF 集合保留。`_build_pdf_index()` 仍可作为兼容入口调用，但现在会构建全部支持的文档格式。

答案生成调用现有 LLM 封装。本次自测使用 DeepSeek，API 密钥仅在本地 `.env` 配置，不提交 Git；未配置 API 时使用抽取式兜底。

---

## 二、接口

| 方法 | 路径 | 用途 |
|---|---|---|
| POST | `/api/ask` | **主入口**：提问 → 答案 + SQL + 检索片段 + 工具调用链 + 澄清反问 |
| GET | `/api/trace/{trace_id}` | 回放整条推理链路（答辩举证 / 复现问题） |
| GET | `/api/schema` | 数据库结构与中文别名（Schema Linking 依据） |
| GET | `/health` | 存活 + **是否处于 MOCK 模式** + 当前模型 |
| GET | `/ready` | 依赖就绪：数据库 / 文档数 / 向量索引 / LLM Key |
| GET | `/docs` | OpenAPI 交互式文档 |

请求 / 响应示例：

```bash
curl -X POST http://127.0.0.1:8000/api/ask \
  -H "Content-Type: application/json" \
  -d '{"question":"2024年各地区的销售额排名"}'
```
```json
{
  "trace_id": "…", "session_id": "sess-…", "route": "sql",
  "answer": "查询结果（前 5 组）：华东 91,552,551、华南 77,703,570、…",
  "sql": "SELECT region AS 地区, SUM(amount) AS 销售额\nFROM sales_orders\nWHERE status = '已完成'…",
  "sql_result": {"columns": ["地区","销售额"], "rows": [["华东", 91552551.0], …], "row_count": 4},
  "schema_used": [{"table":"sales_orders","columns":["amount","month","region","status"],"reason":"…"}],
  "rewritten_question": "指标=销售额；维度=地区；筛选=substr(month, 1, 4) = '2024'；表=sales_orders",
  "steps": [{"step":1,"tool":"receive","status":"ok","elapsed_ms":0,…}, …],
  "confidence": 0.85, "need_clarification": false, "error": null,
  "total_ms": 12, "mock": true
}
```

路由类型（`route`）：`sql` 问数 ｜ `rag` 文档问答 ｜ `hybrid` 混合 ｜ `clarify` 需要澄清 ｜ `error` 异常降级。

---

## 三、目录结构

```
app/
  main.py                  FastAPI 入口：日志、lifespan 自检、/health、/ready、CORS、异常兜底
  api/
    routes.py              /api/ask 等路由 + **容错转换**（脏数据不让整体降级）
    schemas.py             接口契约（Pydantic）：B/C 的返回值必须能被它校验
  core/
    config.py              配置（.env 绝对路径加载，与 cwd 无关）
    trace.py               推理链路：step() 上下文管理器 + 落盘 + 耗时
    logging_setup.py       日志（UTF-8 文件 + 终端容错，防 Windows gbk 崩溃）
  services/
    agent.py               意图路由 + 编排 + 混合融合 + 分支级兜底      ← A
    nl2sql.py              NL2SQL（当前为契约完整基线）                ← B 替换
    rag.py                 PDF / Markdown / TXT 解析、向量检索、重排与引用 ← C
    sql_engine.py          只读 SQL 执行引擎（拒绝写操作 / 自动 LIMIT）  ← A
    llm.py                 LLM 调用（重试 / 超时 / JSON 模式 / token 统计）
  frontend/
    streamlit_app.py       会话式前端：推理链路时间轴、SQL 表格、引用溯源 ← C 后续开发与联调
data/
  db/schema.sql                  表结构（入库）
  db/demo.sqlite                 演示库（.gitignore，由 scripts/seed_db.py 重建）
  schema_description.json        中文别名 / 枚举 / 指标口径 —— Schema Linking 的依据
  docs/*.md                      Markdown 知识库文档（已纳入向量检索，无页码）
  docs/travel_policy.pdf          差旅制度示例 PDF：1 页、5 个切片
  vector_store/                  Chroma 向量库及模型缓存（不提交 Git，可重建）
  eval/questions.jsonl           31 条评测问题，其中新增 C 的 10 道 Day1 RAG 问题
  eval/c_rag_day1_results.json    C 的 RAG 基础自测结果、来源复核说明及依赖版本
  eval/c_rag_improvements_results.json  新文档索引的 10 题回归结果和来源复核记录
  traces/                        推理链路落盘（自动生成）
scripts/
  start_api.sh/.bat        启动后端（端口预检查 + 从任意目录可用）
  start_ui.sh/.bat         启动前端
  seed_db.py               重建演示数据库（确定性造数，评测可复现）
  run_eval.py              一键评测：路由准确率 / 关键词命中 / 耗时 → 报告
  prepare_demo.sh          演示前一键自检
tests/                     冒烟 / 契约 / Trace / 前端（AppTest）四类测试
docs/contract.md           **给 B/C 的接口契约**（交付前必读）
docs/demo_script.md        演示脚本与话术
```

---

## 四、开发与协作

```bash
python -m pytest -q                         # 全部测试（含前端 AppTest）
python -m pytest tests/test_contract.py -v   # 契约测试：B/C 提交前必跑
python scripts/run_eval.py                  # 一键评测（需后端已启动）
```

- **接口契约**：见 `docs/contract.md`。改字段先找 A，否则你的字段会被静默丢弃。
- **工具名表**：`receive / intent / schema_linking / nl2sql_generate / sql_validate / sql_execute /
  sql_repair / rag_rewrite / rag_retrieve / rag_rerank / rag_generate / mm_parse / fusion`。
- **分支**：`feat/nl2sql`（B）、`feat/rag`（C）、`feat/agent`（A）。
- **C 的职责**：负责 `app/services/rag.py`、RAG 样本与评测数据，以及 `app/frontend/streamlit_app.py` 的后续开发和联调。后端接口字段变更需与 A 协调。

---

## 五、常见故障排查

| 现象 | 原因与解决 |
|---|---|
| `/health` 显示 `"mock": true` | `.env` 没配 `LLM_API_KEY`（或 `MOCK_LLM=true`）。填好 Key 后**重启后端** |
| 页面提示"后端未连接" | 后端没起，或端口不是 8000。先 `bash scripts/start_api.sh`；换端口要同步设 `API_BASE` |
| 启动报"端口已被占用" | 按提示关掉占用进程，或用 `API_PORT=8001 bash scripts/start_api.sh` |
| 查询报"数据库不存在" | 跑 `python scripts/seed_db.py` 重建 `data/db/demo.sqlite` |
| `ModuleNotFoundError: No module named 'app'` | 没从仓库根目录启动。用 `scripts/start_api.sh`（它会自动 `cd`） |
| 控制台 `UnicodeEncodeError` | Windows gbk 控制台 + emoji。启动脚本已设 `PYTHONUTF8=1`，直接 `python` 手动跑时请自行设置 |
| SQL 结果为空 | 检查 `status='已完成'` 口径与时间范围；换 `curl /api/schema` 看有哪些枚举值 |

---

## 六、当前进度

- ✅ 前后端全链路可跑：问数（真数据）、文档问答（真检索）、混合查询、澄清反问四条路径
- ✅ 可解释性：SQL、Schema Linking 证据、检索片段与得分、引用溯源、工具调用链时间轴、置信度
- ✅ 推理链路落盘 + 回放接口；未捕获异常降级为结构化响应（不会 500 黑屏）
- ✅ 20 题评测集 + 一键评测脚本；24 项自动化测试
- 🚧 待 B：LLM 驱动的 NL2SQL（Schema Linking → 生成 → 校验 → 自修复）
- ✅ C 的 RAG 基础实现：已实现 PyMuPDF 文本、页码和标题层级提取，Chroma 向量检索、规则重排，以及调用现有 LLM 封装生成答案和引用。
- ✅ C 的自测：在 1 篇示例 PDF、10 道问题、top_k=2 的条件下，检索命中、预期答案匹配和引用编号有效均为 10/10；全部使用真实 DeepSeek 生成，平均耗时约 3.64 秒。
- ✅ C 的来源复核：10 条答案与引用片段的助手复核通过，尚未做独立人工复核；RAG 接口契约测试 1 passed。
- ✅ C 的前端基础联调：通过浏览器检查了差旅报销问答、月销售额、地区排名、澄清提示及资料不足回答。PDF 页码、排名图表顺序和本机路径隐藏已通过页面截图确认。
- ✅ C 的界面展示复核：首页提问引导、结果优先展示、横向排名图、数值千分位和折叠来源已通过用户页面截图核对。
- ✅ C 的界面收尾：不足一秒的耗时显示为毫秒，全部检索片段统一收进展开区；已通过用户页面截图确认。本轮尚未运行前端自动化测试。
- ✅ C 的文档覆盖改进：索引已扩展到 PDF、Markdown 和 TXT。当前样本去重后为 1 篇 PDF、2 篇 Markdown，共 25 个切片；跳过与 PDF 正文相同的差旅制度 Markdown。
- ✅ C 的本轮页面验证：销售统计口径问题检索到 Markdown 原文且不显示虚构页码；差旅报销问题仍回答 5000 元并引用 PDF 第 1 页。仅覆盖这两个案例，TXT 尚未用实际样本验证。
- ✅ C 的新索引回归：在 `rag_documents_bge_zh_v2`、top_k=2 条件下重跑原有 10 道差旅题，检索命中、预期答案匹配和引用编号有效均为 10/10，错误为 0，全部使用真实 LLM，平均耗时约 3.73 秒。完整答案与所引用的检索片段经助手逐条复核，主要事实有依据；尚未做独立人工复核，部分精炼引用未覆盖全部答案事实，仍需优化。新版本 RAG 接口契约测试 1 passed（8.66 秒）。结果保存于 `data/eval/c_rag_improvements_results.json`，旧报告保留。
- 🚧 联调发现：销售统计口径问题可能被路由到 SQL 或混合查询，需 A 优化 Agent 路由；本轮未修改 `agent.py`。
- 🚧 C 后续工作：引用高亮改进，以及更多文档和边界情况验证。10 道 RAG 评测仍为模块级测试，页面联调仅覆盖上述案例；尚未证明完整多轮上下文理解，confidence 为启发式分数。
- 🚧 待补：多模态（图像/表格截图理解）—— 赛题关键词，目前只有 `mm_parse` 占位
