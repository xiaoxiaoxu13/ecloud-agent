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

python scripts/init_data.py        # 生成数据层：库 + 语义层 + 文档 + 评测集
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
  "answer": "销售额（按地区）：华东 3,680,000、华北 3,520,000、华南 2,240,000（合计 9,440,000）。",
  "sql": "SELECT region AS 地区, SUM(amount) AS 销售额\nFROM sales\nGROUP BY region\nORDER BY 2 DESC",
  "sql_result": {"columns": ["地区","销售额"], "rows": [["华东", 3680000.0], …], "row_count": 3},
  "schema_used": [{"table":"sales","columns":["amount","region"],"reason":"问句命中指标「销售额」，按「地区」拆分"}],
  "rewritten_question": "指标=销售额；维度=地区；表=sales",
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
    semantic.py            语义层读取（表/列/同义词/指标口径的唯一入口）← A
    nl2sql.py              NL2SQL（当前为契约完整基线）                ← B 替换
    rag.py                 RAG（当前为契约完整基线）                   ← C 替换
    sql_engine.py          只读 SQL 执行引擎（拒绝写操作 / 自动 LIMIT）  ← A
    llm.py                 LLM 调用（重试 / 超时 / JSON 模式 / token 统计）
  frontend/
    streamlit_app.py       会话式前端：推理链路时间轴、SQL 表格、引用溯源
data/
  db/demo.sqlite           演示库（sales / employees 两张表）
  db/schema.sql            表结构（由 init_data.py 导出）
  schema_description.json  **语义层**：中文别名 / 同义词 / 枚举 / 业务指标与口径
  docs/*.md                知识库文档（RAG 语料）
  eval/questions.jsonl     15 题官方评测集（sql / rag / hybrid / clarify）
  traces/                  推理链路落盘（自动生成，gitignore）
scripts/
  init_data.py             **数据层总生成器**：库 + 语义层 + 文档 + 评测集
  start_api.sh/.bat        启动后端（端口预检查 + 从任意目录可用）
  start_ui.sh/.bat         启动前端
  run_eval.py              一键评测：路由准确率 / 关键词命中 / 整题通过率 / 耗时
  prepare_demo.sh          演示前一键自检
  manual_check.py          手动联调小工具（不参与 pytest）
tests/                     冒烟 / 契约 / 路由 / Trace / 前端（AppTest）五类测试
docs/contract.md           **给 B/C 的接口契约**（交付前必读）
docs/demo_script.md        演示脚本与话术
```

> **改数据要改生成器**：`data/` 下的库、语义层、文档、评测集都由 `scripts/init_data.py` 生成。
> 直接改 `schema_description.json` 会在下次重跑时被覆盖 —— 请改 `init_data.py` 里的对应段落。

---

## 四、开发与协作

```bash
python -m pytest -q                    # 全部测试（含前端 AppTest）
python -m pytest tests/test_contract.py -v   # 契约测试：B/C 提交前必跑
python -m pytest tests/test_routing.py -v    # 路由回归：15 题官方评测集
python scripts/run_eval.py             # 一键评测（需后端已启动）
python scripts/manual_check.py "销售冠军是谁"  # 手动看一眼完整响应
```

- **接口契约**：见 `docs/contract.md`。改字段先找 A，否则你的字段会被静默丢弃。
- **工具名表**：`receive / intent / schema_linking / nl2sql_generate / sql_validate / sql_execute /
  sql_repair / rag_rewrite / rag_retrieve / rag_rerank / rag_generate / mm_parse / fusion / clarify`。
- **分支**：`feat/nl2sql`（B）、`feat/rag`（C）、`feat/agent`（A）。

---

## 五、常见故障排查

| 现象 | 原因与解决 |
|---|---|
| `/health` 显示 `"mock": true` | `.env` 没配 `LLM_API_KEY`（或 `MOCK_LLM=true`）。填好 Key 后**重启后端** |
| 页面提示"后端未连接" | 后端没起，或端口不是 8000。先 `bash scripts/start_api.sh`；换端口要同步设 `API_BASE` |
| 启动报"端口已被占用" | 按提示关掉占用进程，或用 `API_PORT=8001 bash scripts/start_api.sh` |
| 查询报"数据库不存在" | 跑 `python scripts/init_data.py` 重建数据层（库 + 语义层 + 文档 + 评测集） |
| 改了 `schema_description.json` 没生效 | 该文件由 `scripts/init_data.py` 生成，重跑会被覆盖 —— 请改生成器 |
| `ModuleNotFoundError: No module named 'app'` | 没从仓库根目录启动。用 `scripts/start_api.sh`（它会自动 `cd`） |
| 控制台 `UnicodeEncodeError` | Windows gbk 控制台 + emoji。启动脚本已设 `PYTHONUTF8=1`，直接 `python` 手动跑时请自行设置 |
| SQL 结果为空 | 检查时间范围与筛选值；`curl /api/schema` 可看语义层里的枚举取值 |
| 问数答不出来、只让澄清 | 提问里缺少时间/维度口径（如"销售额是多少"）。补上「2024年1月」「按地区」即可 |
| 文档问答回答"未找到" | 触发了两道拒答判据（分数下限 + 关键信息词不在语料里），说明知识库确实没覆盖 |

---

## 六、当前进度

- ✅ 前后端全链路可跑：问数（真数据）、文档问答（真检索）、混合查询、澄清反问四条路径
- ✅ 可解释性：SQL、Schema Linking 证据、检索片段与得分、引用溯源、工具调用链时间轴、置信度
- ✅ 推理链路落盘 + 回放接口；未捕获异常降级为结构化响应（不会 500 黑屏）
- ✅ **官方评测集 15/15 全通过**（路由 100% / 关键词 100%）；31 项自动化测试
- ✅ 语义层驱动：表/列/同义词/枚举/指标口径统一从 `schema_description.json` 读取
- 🚧 待 B：LLM 驱动的 NL2SQL（Schema Linking → 生成 → 校验 → 自修复）
- 🚧 待 C：向量检索 + 重排（当前为 IDF 加权的关键词基线与引用溯源）
- 🚧 待补：多模态（图像/表格截图理解）—— 赛题关键词，目前只有 `mm_parse` 占位
