# 多模态数据驱动的可解释精准问数/问答智能体 —— 技术实现说明书

| 项 | 内容 |
|---|---|
| 项目代号 | `ecloud-agent` |
| 赛题 | 多模态数据驱动的可解释精准问数/问答智能体 |
| 文档类型 | 技术实现说明书（初赛提交版） |
| 代码规模 | `app/` 4381 行 · `tests/` 510 行 · `scripts/` 1759 行（Python，不含空行统计口径差异） |
| 技术栈 | Python 3.14 · FastAPI · Pydantic v2 · Streamlit · SQLite · ChromaDB · fastembed(BGE-small-zh-v1.5) |
| 运行模式 | MOCK（未配 LLM Key，走规则基线）/ 真实 LLM 双模式 |

---

## 目录

- **第一章 系统总体架构设计**
  - 1.1 设计目标与工程约束
  - 1.2 三层架构
  - 1.3 模块划分与冻结契约
  - 1.4 数据流图
  - 1.5 代码规模与工程保障
- **第二章 NL2SQL 模块技术实现**
  - 2.1 总体流程
  - 2.2 Schema Linking（语义层精确匹配 + 库内真实取值过滤 + 规则化 JOIN/时间推断）
  - 2.3 要素识别（指标 / 维度 / 时间 / 过滤条件）
  - 2.4 SQL 生成（模板五分支 + LLM 路径 + 出错自修复）
  - 2.5 SQL 校验与只读安全执行
  - 2.6 多表 JOIN 与 Top-N 支持
  - 2.7 能力边界与已知局限
- **第三章 RAG 问答模块技术实现**
  - 3.1 语料构成
  - 3.2 文档解析（Markdown 标题切块 / PDF 字号层级识别）
  - 3.3 切片策略
  - 3.4 向量检索（ChromaDB + fastembed BGE-small-zh）
  - 3.5 关键词回退（bigram 匹配 + 拒答判据）
  - 3.6 重排与生成
  - 3.7 引用溯源
  - 3.8 能力边界与已知局限
- **第四章 多源异构数据融合推理策略**
  - 4.1 意图路由
  - 4.2 语义层解析节点
  - 4.3 混合查询并行执行
  - 4.4 结果融合
  - 4.5 程序化证据校验
  - 4.6 降级与兜底策略
- **第五章 可解释性实现方案**
  - 5.1 Trace 数据结构
  - 5.2 全链路落盘
  - 5.3 工具调用链可视化
  - 5.4 证据校验节点
  - 5.5 Trace 回放接口
  - 5.6 工具名清单与契约约束
- **第六章 中级任务攻克方案详述**
  - 6.1 中级 1：要素精准识别与问题改写
  - 6.2 中级 2：可扩展要素提取（语义层驱动）
  - 6.3 中级 3：智能语义校验与澄清
  - 6.4 中级 4：精准 Schema Linking
  - 6.5 中级 5：高质量多表关联 NL2SQL
  - 6.6 中级 7：不标准目录结构鲁棒识别
- **第七章 系统测试与性能评估**
  - 7.1 测试数据集
  - 7.2 评估指标定义
  - 7.3 测试结果与分析
  - 7.4 性能评估
  - 7.5 局限与改进方向
- **附录** A 目录结构 · B 契约字段 · C 关键常量

---

# 第一章 系统总体架构设计

## 1.1 设计目标与工程约束

本系统要解决的核心问题是：**让"问数"和"问答"这两类性质不同的数据通路，在同一个入口下被自动选择、可靠执行，并且每一条结论都可被举证。**

围绕这个目标，我们确定了四条不可让步的设计约束：

1. **可信优先于聪明。** 数字必须来自真实 SQL 执行、引用必须能回溯到原文页码，任何"看起来很像"的答案都不予采信。系统宁可拒答，也不给一个口径不明的数字。
2. **可解释性由链路自然产生，无需事后补充。** 每一次工具调用都必须在 Trace 中留下输入、输出、耗时、状态，且能被独立回放。
3. **模块解耦到"只靠字段契约耦合"。** 三人并行开发的情况下，任何模块的字段名不一致都会被 Pydantic 静默丢弃，任何未捕获异常都会让演示当场黑屏。因此我们冻结了契约，并为每个子模块准备了兜底返回。
4. **扩展新业务不改代码。** 指标、别名、维度、口径、可枚举取值全部集中在语义层配置文件中，NL2SQL、路由、澄清话术都从这一份配置派生。

### 工程约束的由来

这四条约束的来源是实际踩过的坑：

| 约束 | 触发它的事故 |
|---|---|
| 契约冻结 | 合并时字段名不一致，Pydantic 静默丢弃数据，功能"写了但页面上看不见" |
| 子模块不外抛 | 单模块异常导致整页"系统异常"，其余功能白做 |
| 语义层驱动 | 换数据域（`sales_orders` → `sales`）时，硬编码的指标词表让路由与 NL2SQL 集体失效 |
| 证据校验由代码完成 | 模型可以自由生成表述，但不能自行决定"我说的算不算证据" |

## 1.2 三层架构

系统分为三层，层与层之间只有单向依赖，不存在跨层调用。

```mermaid
flowchart TB
    subgraph L1["表现层 Presentation Layer"]
        FE["Streamlit 会话式前端<br/>app/frontend/streamlit_app.py · 474 行"]
        FE_F["结果表格 · 引用来源 · 置信度指标<br/>澄清交互 · 最近 5 轮历史 · 附件上传"]
    end

    subgraph L2["服务层 Service Layer"]
        API["FastAPI 应用<br/>app/main.py · 112 行"]
        RT["路由 app/api/routes.py · 174 行"]
        SC["契约模型 app/api/schemas.py · 159 行"]
        API --- RT --- SC
    end

    subgraph L3["智能体层 Agent Layer"]
        AG["Agent 编排器<br/>app/services/agent.py · 588 行"]
        NL["NL2SQL 模块<br/>nl2sql.py · 1040 行"]
        RG["RAG 模块<br/>rag.py · 916 行"]
        SE["语义层<br/>semantic.py 133 行<br/>semantic_layer.py 265 行"]
        SQ["只读 SQL 执行器<br/>sql_engine.py · 148 行"]
        LL["LLM 客户端<br/>llm.py · 126 行"]
        TR["Trace 记录器<br/>core/trace.py · 120 行"]
    end

    FE -->|"HTTP JSON<br/>POST /api/ask"| RT
    RT -->|"调用 run_agent()"| AG
    AG --> NL
    AG --> RG
    AG --> SE
    NL --> SQ
    NL --> SE
    RG --> SE
    AG --> TR
```

### 表现层

Streamlit 单页应用，**只负责呈现与会话管理，不含任何业务判断**。它做的四件事：

1. 把用户输入（文本 + 可选附件 base64）POST 到 `/api/ask`；
2. 按响应里的 `route` 渲染不同证据面板（数据依据 / 知识依据 / 推理链路）；
3. 用 `st.metric` 展示置信度、总耗时、推理步数；
4. 维护 `session_id` 与最近 5 轮对话摘要，供澄清后的二次提问复用。

前端不做任何"猜"的逻辑 —— 它展示什么，完全由后端响应字段决定。这样做的直接收益是：后端字段一旦对齐，前端一行都不用改。

### 服务层

- **`app/main.py`**：应用装配、启动自检（数据库/文档/向量索引/LLM 模式）、`/health`（进程存活）与 `/ready`（依赖就绪）两个运维探针。
- **`app/api/routes.py`**：三个业务接口 + 契约校验 + Trace 落盘。
- **`app/api/schemas.py`**：Pydantic 契约模型，字段名与类型即"法律"。

关键设计：`/health` 会明确返回 `mock: true/false`。**这是为了避免"演了个假的"** —— 演示前一眼就能看出当前是模板回答还是模型回答。

### 智能体层

Agent 是唯一的编排者，它不实现任何数据能力，只做四件事：**路由、调用、校验、融合**。

| 模块 | 职责 | 不做什么 |
|---|---|---|
| `agent.py` | 意图路由、语义解析节点、并行调度、证据校验、融合、兜底 | 不拼 SQL、不读文档 |
| `nl2sql.py` | Schema Linking、SQL 生成、校验、自修复 | 不直接连库（交给 `sql_engine`） |
| `rag.py` | 语料解析、切片、检索、重排、生成、引用 | 不碰数据库 |
| `sql_engine.py` | 只读执行 + 写操作防护 + 自动 LIMIT | 不生成 SQL |
| `semantic.py` / `semantic_layer.py` | 把语义层 JSON 归一化为可查询的运行时视图 | 不做任何决策 |
| `core/trace.py` | 步骤记录与落盘 | 不影响业务逻辑 |

## 1.3 模块划分与冻结契约

### 契约冻结机制

三个能力模块与 Agent 之间通过**字典字段契约**耦合，契约文件为 `docs/contract.md`，并有自动化守卫：

```
tests/test_contract.py        9 个测试函数
  ├─ test_nl2sql_returns_contract_fields      字段名与类型
  ├─ test_rag_returns_contract_fields
  ├─ test_nl2sql_is_driven_by_semantic_layer  禁止把指标写死回代码
  ├─ test_ask_response_accepts_module_payloads
  └─ ...
```

**核心原则（引自 `docs/contract.md`）：各自在文件内部随便实现，只要 `query()` 返回的字典字段名/类型对得上，Agent、API、前端一行都不用改。**

`nl2sql.query()` 与 `rag.query()` 的返回契约字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `answer` | str | 自然语言答案 |
| `sql` | str \| null | 实际执行的 SQL（RAG 恒为 null） |
| `sql_result` | dict \| null | `{columns, rows, row_count, truncated, execution_ms, error}` |
| `schema_used` | list | `[{table, columns, reason}]`，可解释性用 |
| `retrieved_docs` | list | `[{doc_id, content, source, page, score, chunk_id, title}]` |
| `citations` | list | `[{id, doc_id, title, source, page, quote}]` |
| `retrieval` | dict | `{query_rewritten, mode, top_k, rerank_model, took_ms}` |
| `rewritten_question` | str \| null | 自然语言 → 结构化查询的中间态 |
| `confidence` | float | 0~1 |
| `need_clarification` | bool | 是否需要澄清 |
| `clarification_question` | str \| null | 澄清话术 |
| `error` | str \| null | 失败原因（**不抛异常，写进字段**） |

### 契约的三个硬性要求

1. **字段名不可改。** 需要新字段先在群里说，由 A 修改 `schemas.py` 并通知。
2. **不得向外抛异常。** 每个 `query()` 的最外层都是 `try/except`，异常转成 `error` 字段 + 降级答案。
3. **空值语义明确。** 例如 RAG 的 `sql` 恒为 `null`（而非缺字段），前端据此决定渲染哪些证据面板。

## 1.4 数据流图

### 主链路数据流

```mermaid
sequenceDiagram
    participant U as 用户
    participant FE as Streamlit
    participant RT as FastAPI 路由
    participant AG as Agent
    participant SE as 语义层
    participant NL as NL2SQL
    participant RG as RAG
    participant DB as SQLite(只读)
    participant VS as ChromaDB
    participant TR as Trace

    U->>FE: 自然语言问题(+附件)
    FE->>RT: POST /api/ask {question, session_id, image_base64?}
    RT->>TR: step "receive"
    RT->>AG: run_agent(question, session_id, trace, ...)
    AG->>TR: step "mm_parse"（有图片时）
    AG->>TR: step "intent"  ← 规则路由，输出 route + 命中证据
    AG->>SE: resolve_semantics(question)
    SE-->>AG: 指标 / 别名 / 时间范围
    AG->>TR: step "semantic_resolve"

    alt route = sql / rag / hybrid
        par 混合场景并行
            AG->>NL: query(question, trace)
            NL->>SE: Schema Linking（指标/维度/取值）
            NL->>DB: 只读执行 SQL
            DB-->>NL: rows
            NL-->>AG: {sql, sql_result, answer, ...}
        and
            AG->>RG: query(question, trace)
            RG->>VS: 向量检索（失败回退关键词）
            VS-->>RG: Top-K 片段
            RG-->>AG: {retrieved_docs, citations, answer, ...}
        end
        AG->>TR: step "evidence_check"（逐路校验）
        AG->>AG: _fuse() 融合
        AG->>TR: step "fusion"
    else route = clarify
        AG->>TR: step "clarify"
    end

    AG-->>RT: 统一响应字典
    RT->>TR: save() 落盘 data/traces/{trace_id}.json
    RT-->>FE: AskResponse（含 steps 数组）
    FE-->>U: 答案 + 证据面板 + 置信度
```

### 数据资产与流向

```mermaid
flowchart LR
    SD["data/schema_description.json<br/>语义层（唯一事实来源）<br/>tables + business_metrics"]
    DB["data/db/demo.sqlite<br/>sales 8 行 / employees 5 行"]
    DOC["data/docs/<br/>6×Markdown + 1×PDF"]
    VS["data/vector_store/<br/>ChromaDB 持久化集合"]
    TR["data/traces/<br/>逐请求 JSON"]

    SD -->|"驱动"| NLQ["NL2SQL：指标/维度/取值/口径"]
    SD -->|"驱动"| ROUTE["路由：指标词表/自带口径判定"]
    SD -->|"驱动"| CLAR["澄清话术：可选指标与维度"]
    DB --> NLQ
    DOC -->|"解析+切片"| VS
    VS --> RAGQ["RAG：向量检索"]
    DOC -->|"直读（回退）"| KWR["RAG：bigram 关键词检索"]
    NLQ --> TR
    RAGQ --> TR
    KWR --> TR
```

**关键点：语义层是唯一事实来源。** 数据流图中，语义层同时驱动了 NL2SQL、路由、澄清话术三个下游 —— 这意味着新增一个业务指标只需要改一处 JSON。

## 1.5 代码规模与工程保障

| 目录 | 行数 | 说明 |
|---|---|---|
| `app/services/` | 3213 | 核心能力（nl2sql 1040 / rag 916 / agent 588 / semantic_layer 265 / sql_engine 148 / semantic 133 / llm 126） |
| `app/api/` + `app/core/` + `app/main.py` | 691 | 服务层与基础设施 |
| `app/frontend/` | 474 | 前端 |
| `tests/` | 510 | 36 个测试函数 / 65 项用例 |
| `scripts/` | 1759 | 数据初始化、评测、鲁棒性测试、性能基准、多模态验证 |

工程保障清单：

- **契约冻结**：`docs/contract.md` + `tests/test_contract.py` 自动守卫；
- **异常不外抛**：子模块失败返回结构化降级结果（`error` 字段 + 置信度下调）；
- **可复现**：`scripts/init_data.py` 一键重建数据层（库 + 语义层 + 文档 + 评测集），`scripts/run_eval.py` 一键评测并落盘报告，`scripts/bench_perf.py` 一键复现性能数字；
- **索引自动重建**：语料变更后按 chunk 指纹自动重建向量索引；
- **数据保护**：`init_data.py` 对已存在的评测集拒绝覆盖（防止把人工维护的 30 题砍回内置 15 题模板）。

---

# 第二章 NL2SQL 模块技术实现

> 实现文件：`app/services/nl2sql.py`（1040 行）+ `app/services/sql_engine.py`（148 行）

## 2.1 总体流程

```mermaid
flowchart TB
    Q["用户问题"] --> SL["① Schema Linking<br/>_linking_by_rules / _linking_by_llm"]
    SL --> DEC{"metric 是否命中？"}
    DEC -->|否| CL["澄清反问<br/>_clarify_payload"]
    DEC -->|是| GEN["② SQL 生成<br/>LLM 优先 → 模板兜底"]
    GEN --> VAL["③ 本地校验<br/>_validate_sql"]
    VAL --> EXE["④ 只读执行<br/>sql_engine.execute"]
    EXE --> ERR{"执行出错？"}
    ERR -->|是，且配了 LLM，且未超次数| REP["⑤ 自修复一次<br/>_repair_sql"]
    REP --> EXE
    ERR -->|否| ANS["⑥ 自然语言答案<br/>LLM 优先 → 模板兜底"]
    ANS --> OUT["契约响应字典"]
```

模块内部有一条**双路径**设计，贯穿每一层：

| 层 | LLM 路径（配 Key 时优先） | 规则路径（兜底，MOCK 模式下的唯一路径） |
|---|---|---|
| Schema Linking | `_linking_by_llm`：把表结构 + 问题交给模型输出 JSON 意图 | `_linking_by_rules`：语义层匹配 + 取值过滤 + 规则推断 |
| SQL 生成 | `_generate_sql_by_llm` | `_generate_sql_by_template`：五分支模板 |
| 出错修复 | `_repair_sql`（最多 1 次） | 无（规则模板不产生语法错误） |
| 答案表述 | `_answer_by_llm` | `_answer_by_template`：按 `linking.kind` 分支组织话术 |

**这条双路径是"永远可用"的关键**：规则路径不依赖任何外部服务，因此在 MOCK 模式、断网、模型超时的任何情况下，问数能力都不会消失。

## 2.2 Schema Linking

Schema Linking 的任务是：把自然语言问题映射为 `{指标, 维度, 过滤条件, 关联表}` 四元组。我们的实现是**语义层精确匹配 + 库内真实取值过滤 + 规则化 JOIN/时间推断**。

### 2.2.1 第一步：语义层归一化

语义层 JSON 的原始字段名在历史演进中变过（`table_name` / `name`、`chinese_name` / `alias`），且业务指标 `business_metrics` 是**顶层数组**，并未挂在表下面。因此模块启动时先做一次归一化：

```python
def _normalize_schema(desc) -> dict:
    """归一化为 {tables: [{name, alias, description, columns[], metrics[]}]}"""

@lru_cache(maxsize=1)
def _schema_desc() -> dict:
    """读取并缓存语义层（进程内只解析一次）"""
```

这一步带来的两个好处：

1. **下游代码只认一套字段名**，不用到处写 `col.get("alias") or col.get("chinese_name")`；
2. `business_metrics` 被折叠进所属表的 `metrics` 列表，于是 `_all_metrics()` 可以无差别遍历"所有指标"，无需关心它登记在顶层还是表内。

### 2.2.2 第二步：指标匹配（最长匹配优先）

```python
def _match_metric(question) -> dict | None:
    # 第一轮：语义层登记的业务指标（name + synonyms）
    # 第二轮：数值列的中文名/别名（兜底，支持语义层未登记的数值列）
    # 采用"最长匹配优先"，避免"销售数量"被"数量"截胡
```

两轮匹配的设计动因来自一个真实缺陷：语义层只登记了 `销售额`、`销售冠军`、`增长率` 三个业务指标，但 `quantity`（销售数量）是个合法的数值列。如果只做业务指标匹配，"查询2024年3月的销售数量"会因"没有这个指标"被误判为需要澄清。第二轮以**列类型为 REAL/INTEGER 的中文名与别名**兜底，把这类问题救回来。

匹配到指标后，还要判定它的"SQL 形态"：

```python
formula_upper = str(best.get("formula") or "").strip().upper()
is_statement_metric = formula_upper.startswith("SELECT")
if is_statement_metric or <命中冠军词>:
    best["kind"] = "champion"       # 走专门的 SQL 形态
elif not _metric_expr(best.get("formula") or ""):
    best["kind"] = "unsupported"    # 如"增长率"：需要两个期间，模板无法表达
```

**这里有一个重要的设计演进。** 早期版本只用一份写死的 `_CHAMPION_WORDS = ("冠军", "销冠", "业绩冠军", "销售第一")` 来判定。当语义层新增口语别名"老大"后，指标能被匹配到，但 `kind` 仍是 `unsupported`，整条链路退化成澄清反问 —— 即"语义层认识、且匹配成功，却因为词表里没有它而答不出来"。修复方式是**让判据回归语义层本身**：`formula` 是一整条 SELECT 语句，就说明这个指标需要专门的 SQL 形态。这样以后新增同类指标（如"末位销售员"）只要在语义层写好公式即可。

### 2.2.3 第三步：维度识别（必须有显式分组意图）

```python
_GROUP_MARKERS = ("按", "各", "分", "每", "排名", "排行", "对比", "top", "最高", "最低")

def _match_dimension(question):
    if not any(m in question for m in _GROUP_MARKERS):
        return None                                # 无分组意图，不做 GROUP BY
    for col in <TEXT 类型的列>:
        for label in semantic.dimension_labels(col.name):
            if label in question: return {column, label}
```

这条路挡住了两类错误：

- **"线上渠道的订单数"不是分组。** 只说"渠道"而没有"按/各"，说明它是一个**过滤条件**，不是 `GROUP BY`。
- **"华东地区的销售额"不是分组。** 说具体地区名是要过滤，因此后置了一条消歧规则：

```python
# 具体过滤值优先于分组：说"华东地区的销售额"是要过滤，而非按地区拆开
if dimension and not any(m in question for m in ("按", "各", "分", "每")):
    if any(w.startswith(f"{column} ") for w in where):
        dimension = None
```

### 2.2.4 第四步：过滤条件（时间 + 库内真实取值）

过滤条件分两支：

**（1）时间过滤**，由四条正则推导：

| 表达式 | 模式 | 生成条件 |
|---|---|---|
| 月份 | `2024年1月` | `month = '2024-01'` |
| 季度 | `2024年第一季度` / `2024Q1` | `month BETWEEN '2024-01' AND '2024-03'` |
| 整年 | `2024年` | `substr(month, 1, 4) = '2024'` |
| 环比 | 含"环比" + 月份 | 走专门的 CTE + `LAG` 分支 |

年份匹配统一使用 `(?<!\d)(\d{4})(?!\d)\s*年`，其中**两次修正**值得记录：

- **放宽**：原为写死的 `20\d{2}`，导致"1999年""2030年"这类非 20xx 年份的时间条件被**静默丢弃**，SQL 退化成不带过滤的全量聚合 —— 用户问 1999 年，系统返回 2024 年的总量且置信度 0.85。这是本模块发现的最严重缺陷，已修复。
- **加边界**：放宽成 `\d{4}` 后，"12345年"会被截取后四位识别成 2345 年，因此补上 `(?<!\d)…(?!\d)` 数字边界保护。

**（2）取值过滤**，直接查库内真实值：

```python
for key, values in semantic.values().items():     # {表.列: [distinct 值...]}
    for value in values:
        if value and value in question:
            where.append(f"{column} = '{value}'")
```

**为什么不维护同义词表？** 因为同义词表会随数据漂移而过期，而"库里有哪些人名/地区/产品"是**能够实时查询的事实**。`semantic.values()` 对每个文本列执行 `SELECT DISTINCT col ... LIMIT 50` 并缓存在进程内，于是：

- 新增一个销售员，过滤能力自动生效，无需改代码；
- 不会出现"同义词表里有、库里其实没有"的幽灵条件。

补充一点：`month` 与 `hire_date` 被显式排除在取值索引之外（`_SKIP_VALUE_COLUMNS`），因为时间由正则处理，放进取值表会污染匹配。

### 2.2.5 第五步：跨表 JOIN 推断

```python
_JOIN_RULES = {
    ("sales", "employees"): "{sales}.salesperson = {employees}.name",
}

def _match_join(question, base_table):
    # ① 另一张表上的取值过滤：如 employees.department = '销售部'
    # ② 另一张表被点名的列：如 问"职位" → e.position
```

判定逻辑是"**问句点名了另一张表的列或取值**"。例如"查询销售部各销售员的职位与销售额"：

- 底表 = `sales`（由指标 `销售额` 决定）；
- 命中 `employees` 的取值 `销售部` → 生成 `WHERE e.department = '销售部'`；
- 命中 `employees` 的列 `职位` → 生成 `SELECT e.position`；
- 由此推断需要 JOIN，连接条件取自 `_JOIN_RULES`。

> **诚实说明**：`_JOIN_RULES` 目前只登记了一条规则，即 `sales.salesperson = employees.name`。它是一处显式登记的配置项，能力范围仅限于已登记的表间关系；新增关系需要在这里补一行。

### 2.2.6 Schema Linking 的可解释性输出

每一次 Linking 都会写入 Trace，`output` 字段包含：

```json
{
  "mode": "rules",
  "metric": "销售额",
  "metric_kind": "agg",
  "dimension": "地区",
  "filters": ["month = '2024-01'"],
  "table": "sales",
  "join": "employees"
}
```

并在 `schema_used` 中给出 `reason`（如"语义层命中指标「销售额」"），前端直接展示为"用到的表与字段"，评委可以逐条核对。

## 2.3 要素识别小结

| 要素 | 识别方式 | 数据来源 | 失败时的行为 |
|---|---|---|---|
| 指标 | 语义层指标名/别名（最长匹配）→ 数值列中文名兜底 | 语义层 + 列类型 | `metric = None` → 澄清反问 |
| 维度 | 需显式分组意图（按/各/分/每/排名…）+ 列标签命中 | 语义层 + `DIMENSION_HINTS` | 不做 GROUP BY（降级为整体聚合） |
| 时间 | 四条正则（月/季/年/环比） | 问题文本 | 无时间条件 → 视同"未给口径"，触发澄清 |
| 过滤取值 | 库内 `DISTINCT` 真实值精确包含 | 运行时查库 | 无匹配则不生成条件 |
| 关联表 | 另一张表的列或取值被点名 | `_JOIN_RULES` + 语义层 | 不 JOIN（单表查询） |

## 2.4 SQL 生成

### 2.4.1 模板五分支

规则路径的 SQL 生成是一棵显式的分支树，每个分支对应一类查询形态，并在 `linking["kind"]` 中回写形态标记（供答案模板复用）：

```mermaid
flowchart TB
    A["metric.kind == 'champion'?"] -->|是| B["① 冠军分支<br/>GROUP BY salesperson<br/>ORDER BY 销售额 DESC LIMIT 1<br/>口径来自 default_where"]
    A -->|否| C["含『环比』?"]
    C -->|是| D["② 环比分支<br/>CTE 物化 → LAG 窗口 → 外层过滤"]
    C -->|否| E["命中跨表 JOIN?"]
    E -->|是| F["③ JOIN 分支<br/>s./e. 别名 + ON 条件 + GROUP BY 双列"]
    E -->|否| G["时间过滤且未指定维度?"]
    G -->|是| H["④ 隐式维度分支<br/>默认按产品拆分 + 标记 implicit_dimension"]
    G -->|否| I["⑤ 聚合分支<br/>GROUP BY（可选）+ ORDER BY + LIMIT N（Top-N）"]
```

**① 冠军分支 —— 口径必须来自语义层**

```sql
SELECT salesperson AS 销售员, SUM(amount) AS 销售额
FROM sales
WHERE status = '已完成'
GROUP BY salesperson
ORDER BY 销售额 DESC
LIMIT 1
```

这个分支的讲解价值最高：如果直接按 `SUM(amount)` 排名，冠军会变成**李娜 3,680,000**（因为 2024-04 有两笔状态为"进行中"的未成交订单）；加上 `WHERE status = '已完成'` 之后，冠军才是**张伟 3,520,000**。而这个 `status = '已完成'` **不是写在代码里的**，它来自语义层 `business_metrics[销售冠军].default_where` —— 这正是"精准问数"与"随便生成 SQL"的分界线。

**② 环比分支 —— 为什么必须用 CTE**

```sql
WITH monthly AS (
  SELECT month, SUM(amount) AS 月销售额 FROM sales GROUP BY month
), with_prev AS (
  SELECT month, 月销售额, LAG(月销售额) OVER (ORDER BY month) AS 上月销售额 FROM monthly
)
SELECT month AS 月份, 月销售额, 上月销售额,
       ROUND((月销售额 - 上月销售额) * 100.0 / 上月销售额, 2) AS 环比增长率
FROM with_prev
WHERE month = '2024-02'
```

如果直接把 `WHERE month = '2024-02'` 和窗口函数放在同一层，上一行会被 `WHERE` 裁掉，`LAG` 返回 `NULL`，环比无法计算。**必须先物化窗口再在外层过滤** —— 这是本模块实现过程中实际踩过的坑。

**③ JOIN 分支**：给主表起别名 `s`，关联表起别名 `e`，`WHERE` 中的过滤条件统一加前缀：

```python
aliased = [w if w.startswith(("s.", "e.")) else f"s.{w}" for w in where + extra]
```

（早期版本无条件加前缀，导致已经是 `e.department` 的条件被二次加别名成 `s.e.department` 而报错。）

**④ 隐式维度分支 —— 一个口径决策**

当问题给了时间范围（月/季）但没说要按什么拆分时，系统**默认按产品拆分，并额外给出合计**：

```
销售额（按产品）：智能终端A 1,250,000、智能终端B 980,000（合计 2,230,000）。
```

这个决策的原因是业务上"月度销售额"既要能回答"总共多少"，也要能回答"谁贡献的"；只给合计则丢失了结构，只给明细则回答不了"总共多少"。因此答案模板对 `implicit_dimension = True` 的情况自动追加「（合计 X）」。

**⑤ 聚合分支**：`GROUP BY`（若识别到维度）+ `ORDER BY 2 DESC`（数值列降序）+ Top-N 的 `LIMIT N`。

### 2.4.2 LLM 路径与自修复

配了 Key 时，SQL 由模型生成，并把规则路径识别出的意图作为结构化提示注入：

```python
intent = {"table": ..., "metric": ..., "metric_expr": ..., "dimension": ..., "where": [...]}
```

**这样做的意义是"约束模型"而非"让模型自由发挥"**：表名、指标表达式、时间条件都已由语义层确定，模型只负责把这些要素组装成合法的 SQL 方言。

执行报错时，把错误信息与出错 SQL 一起喂回模型修复，最多修复 `MAX_REPAIR_ATTEMPTS = 1` 次：

```python
if not sql_result.get("error") or not use_llm or attempts >= MAX_REPAIR_ATTEMPTS:
    break
```

> **诚实说明**：自修复**仅在配置 LLM 时生效**。MOCK 模式下走规则模板，模板不产生语法错误，因此该分支不会触发。

## 2.5 SQL 校验与只读安全执行

### 2.5.1 两级校验

```python
def _validate_sql(sql) -> (bool, reason):
    sql_engine.guard_sql(sql)                    # ① 写操作白名单
    referenced = re.findall(r"\b(?:from|join)\s+(\w+)", sql)
    unknown = referenced - set(sql_engine.list_tables())   # ② 表名存在性
```

**为什么要"在连数据库之前把明显错的挡掉"？** 因为校验结论本身就是可解释性的证据：Trace 中 `sql_validate` 步骤会记录 `{valid, reason}`，演示时可以指着它说"这条 SQL 在落库之前已经过两道检查"。

### 2.5.2 只读执行的四道防护

`sql_engine.execute()` 是整个系统唯一的数据库入口，它内置四道防护：

| 防护 | 实现 | 作用 |
|---|---|---|
| **只允许读** | `_WRITE_PATTERN` 拒绝 INSERT/UPDATE/DELETE/DROP/ALTER/TRUNCATE 等；并先剥离字符串字面量再匹配，避免误杀含关键字的字面量 | 写操作在语法层被拒 |
| **物理只读** | `sqlite3.connect(f"file:{path}?mode=ro", uri=True)` | 即使前一道被绕过，文件也物理写不进去 |
| **自动 LIMIT** | 无 `LIMIT` 时包一层 `SELECT * FROM (sql) LIMIT n+1` | 防止 `SELECT *` 拉爆内存导致演示卡死 |
| **超时** | `timeout_s = 5.0` + `PRAGMA busy_timeout` | 避免慢查询挂死请求 |

行数上限 `sql_max_rows = 200`。用 `LIMIT n+1` 而非 `LIMIT n` 是为了**准确判断截断**：取回 `n+1` 行说明结果被截断，返回 `truncated = true`，前端据此显示"是否截断"。

### 2.5.3 错误处理

执行失败时**不抛异常**，而是返回带 `error` 字段的完整结构：

```python
{
  "columns": [], "rows": [], "row_count": 0,
  "truncated": False, "execution_ms": 3,
  "error": "OperationalError: no such column: xxx"
}
```

这样 Agent 仍能拿到结构化结果，走证据校验与降级提示，前端也不会黑屏。

## 2.6 多表 JOIN 与 Top-N 支持

### 多表 JOIN

以评测集第 26 题"查询销售部各销售员的职位与销售额"为例，实际生成的 SQL：

```sql
SELECT s.salesperson AS 销售员, e.position AS 职位, SUM(amount) AS 销售额
FROM sales s
JOIN employees e ON s.salesperson = e.name
WHERE e.department = '销售部'
GROUP BY s.salesperson, e.position
ORDER BY 3 DESC
```

执行结果：

| 销售员 | 职位 | 销售额 |
|---|---|---|
| 李娜 | 高级销售经理 | 3,680,000 |
| 张伟 | 销售总监 | 3,520,000 |
| 王强 | 销售经理 | 2,240,000 |

**这条链路同时验证了三件事**：跨表关联条件正确、另一张表的取值过滤（销售部）生效、`ORDER BY` 序号引用第三列（聚合列）有效。

### Top-N

```python
_TOP_N_PATTERN = re.compile(r"(?:前|top)\s*([0-9一二三四五]+)\s*(?:名|位|个)?", re.I)
_TOP_N_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5}
```

支持"前 3 名""排名前 2""top3"三种写法（含阿拉伯数字与中文数字）。生成 `LIMIT N` 并回写 `linking["kind"] = "top_n"`，答案模板据此输出"（按销售员排名前 3）"的措辞。

评测集第 27 题"按销售额排名前 3 的销售员是谁？"实测输出 `李娜 3,680,000、张伟 3,520,000、王强 2,240,000`。

### JOIN 的性能边界

多表 JOIN 是全系统唯一的性能拐点。实测（合成 sales 表，无索引）：

| 行数 | 无索引 | 连接键建索引 | 加速 |
|---|---|---|---|
| 10,000 | 15.65 ms | 6.18 ms | 2.5× |
| 100,000 | 360.86 ms | 129.29 ms | 2.8× |
| 500,000 | **11,875 ms** | **539.41 ms** | **22.0×** |

根因：`ON s.salesperson = e.name` 两边都没有索引，SQLite 只能做嵌套循环，复杂度从 O(N) 退化为接近 O(N²)。修复手段明确（为等值连接键建索引），但**不建议给聚合维度盲目加索引** —— 实测在 10,000 行下给 `month`/`product_name` 加索引，8 条聚合查询里有 7 条反而变慢（0.47×–1.57×），因为聚合本就需要全表扫描。

## 2.7 能力边界与已知局限

| 局限 | 现状 | 影响 |
|---|---|---|
| 指标名错别字 | 只做精确子串匹配，"销售客"（销售额）无法识别 | 落入文档问答兜底，回答"未找到" |
| 人名错别字 | 依赖库内真实取值精确匹配，"张玮"≠"张伟" | 路由到澄清反问（未真正纠正） |
| 跨表关系 | `_JOIN_RULES` 仅登记 1 条 | 新表间关系需补配置 |
| 冠军 SQL 形态 | 分支内写死 `salesperson` / `SUM(amount)` | 泛化到其他"极值类"指标需改代码 |
| 跨期对比 | 仅支持环比（`_MOM_WORDS`），同比已定义但未实现 | 同比问题需澄清 |
| 多轮改写 | `rewritten_question` 已输出，但未用于改写后重查 | 追问依赖 session history 上下文 |
| 并发 | 未做并发压测 | 不应声称支持高并发 |

---

# 第三章 RAG 问答模块技术实现

> 实现文件：`app/services/rag.py`（916 行）

## 3.1 语料构成

| 项 | 值 |
|---|---|
| 文档数 | **7 份**（6×Markdown + 1×PDF） |
| 切片数 | **30 个语义块** |
| 支持格式 | `.md` / `.markdown` / `.txt` / `.pdf` |
| 扫描方式 | 递归遍历 `data/docs`（支持任意子目录层级） |

语料刻意设计为**异构**：既有结构化条款式的制度文件（`差旅费报销制度.md`，带"第X条"），也有叙述式的总结文档（`2024年销售工作总结.md`，带 Markdown 多级标题），还有一份 PDF（`travel_policy.pdf`，排版复杂、需要按字号判断层级）。**这样做的目的是让"不标准目录结构鲁棒识别"成为真实需求而非演示噱头。**

## 3.2 文档解析

### 3.2.1 Markdown：标题既是元数据也是切块边界

```python
for block in re.split(r"\n\s*\n", text):      # 先按空行切段
    if block.lstrip().startswith("#"):
        title = block.lstrip("#").strip() or title   # ① 更新当前章节标题
        flush()                                       # ② 同时作为新的分块边界
        continue
    # 普通段落累积进当前块
```

两个设计要点：

1. **标题作为分块边界**：如果只在标题处更新 `title` 而不切块，一块里就会混入两个章节的内容，引用溯源时说不出"这段话到底出自哪一节"。
2. **标题进入检索文本**：向量化时拼成 `f"{title}\n{content}"`，因此"报销标准"这个标题本身就参与相似度计算 —— 用户问"报销标准是什么"时，即使正文表述不含这几个字，标题命中也能把它拉起来。

### 3.2.2 PDF：字号层级识别 + 标题栈

PDF 没有 Markdown 那样的显式标题标记，只能从**排版特征**反推结构：

```python
for block in page["blocks"]:
    for line in block.get("lines", []):
        max_size = max(span["size"] for span in line["spans"])
        if max_size > body_size:          # body_size = 全文出现最多的字号
            body_size = max_size          # 动态估计正文字号
for block in page["blocks"]:
    text = <block 文本>
    size = <block 最大字号>
    is_heading = len(text) <= 80 and size > body_size * 1.15      # ① 判定标题
    if is_heading:
        while headings and headings[-1][0] <= size:   # ② 维护层级栈
            headings.pop()
        headings.append((size, text))
    else:
        title = " / ".join(text for _, text in headings) or path.stem   # ③ 章节路径
```

三个关键点：

- **① 标题判据**：`字号显著大于正文` **且** `文本长度 ≤ 80 字`。只判字号会把大号加粗的正文误判成标题，只判长度则几乎所有短段都会被误判。
- **② 标题栈**：遇到更高级（字号更大）的标题时弹出所有层级不高于它的标题。这样"1. 总则 → 1.1 适用范围 → 正文"会得到路径 `1. 总则 / 1.1 适用范围`，而不是平铺的标题串。
- **③ 章节路径作为 title**：引用溯源时能显示 `差旅费管理制度 / 报销标准`，比只显示文件名信息量大得多。

实测产物（`travel_policy.pdf`，单页）：

| chunk_id | title | page |
|---|---|---|
| `travel_policy#p1#c1` | 差旅费管理制度 / 适用范围 | 1 |
| `travel_policy#p1#c2` | 差旅费管理制度 / 报销标准 | 1 |
| `travel_policy#p1#c3` | 差旅费管理制度 / 报销流程 | 1 |

**真实页码被保留**，因此前端引用可以显示"第 1 页"，评委能直接翻原文核对。

## 3.3 切片策略

一段好的切片要同时满足三个互相冲突的目标：**语义完整**（不能把"引子"和"答案"切散）、**粒度适中**（太长则相似度被稀释）、**元数据准确**（页码/章节不能错位）。

### 3.3.1 短段合并（`_PARAGRAPH_MERGE_MAX = 300`）

```python
# 段落合并上限：仍以空行切段，但把过短的相邻段落并到一起
# 为什么需要：像"……其成功方法论包括：" 与紧随其后的条目列表之间有空行，
# 严格一段一块会把"引子"和"答案"切进两个块 —— 检索命中了引子却拿不到内容
```

这个策略来自一个真实的评测失败：第 8 题"张伟的成功方法论是什么？"与第 11 题（混合题）都栽在这里 —— 检索命中了"其成功方法论包括："这一句，但列表内容在下一块里，答案拿不到。合并到约 300 字后问题消失。

**合并时遵守一条硬约束：不跨章节合并。** 即合并只在同一个标题下进行，遇到新标题必须 flush。

### 3.3.2 超长切分（`_split_long(text, size=320)`）

对超过上限的段落，按**句子边界**切分（`(?<=[。！？；\n])`）而不是按字符数硬切，避免把一个句子劈成两半。

### 3.3.3 PDF 不跨页合并

PDF 路径下 `flush()` 在换页时强制调用，保证每块的 `page` 元数据准确 —— **宁可多切一块，不可让引用指向错误页码。**

## 3.4 向量检索

### 3.4.1 引擎与模型

| 项 | 值 |
|---|---|
| 向量库 | ChromaDB `PersistentClient`，持久化目录 `data/vector_store` |
| 集合名 | `rag_docs_day1_bge_zh` |
| 相似度空间 | HNSW + `cosine` |
| 嵌入模型 | fastembed `BAAI/bge-small-zh-v1.5`（本地推理，无需联网） |
| 批大小 | 32 |

选择 fastembed + 小模型的理由是**可离线**：演示现场不依赖外网，模型权重随依赖本地化，冷启动加载一次约 2.7 秒后进程内复用。

### 3.4.2 索引与语料的一致性保障

```python
def _index_fingerprint(chunks) -> str:
    """语料指纹：块 id 集合 + 向量模型名。语料一变，指纹就变，索引会自动重建。"""
    payload = "|".join(sorted(c["chunk_id"] for c in chunks)) + "|" + _EMBEDDING_MODEL
    return sha1(payload).hexdigest()[:16]
```

指纹机制解决了两个运维问题：

- **语料变更自动重建**：新增文档、修改章节都会改变块 id 集合，指纹不匹配即触发重建，无需人工干预；
- **增量清理**：重建时 `collection.delete(stale_ids)` 清掉已不存在的块，避免"删了的文档还在被检索到"。

同时 `_INDEX_STATE` 保证每进程只校验一次，应用启动时即完成索引检查（启动日志`向量索引: 已建`），**避免把建索引成本摊到第一个用户请求上**。

### 3.4.3 向量分数下限（`_VECTOR_MIN_SCORE = 0.5`）

```python
# 0.5 是实测标定出来的：中文 BGE 对**无关**文本也会给到 0.40~0.50 的 cosine 相似度
# （这正是"问年终奖却返回差旅制度"的原因），而真正的命中在 0.69~0.89。
# 定得太低（原来 0.3）等于这道兜底永远不触发。
```

这个阈值是**用真实数据标定**出来的，而不是拍脑袋定的。它同时是"回退关键词"的触发条件之一。

## 3.5 关键词回退与拒答判据

### 3.5.1 为什么要有回退

向量检索依赖模型加载、依赖 chromadb 可用性、依赖索引状态。**任何一环出问题，用户都不应该看到"系统不可用"。** 因此我们用纯本地、零依赖的 bigram 关键词检索作为兜底 —— 它同时也是"语料到底覆没覆盖这个问题"的判据。

### 3.5.2 打分公式

```
score = |query_bigrams ∩ chunk_bigrams| / |query_bigrams|
score = min(1.0, score + 0.1 × |query_bigrams ∩ title_bigrams|)     # 标题命中加权
```

**为什么用 bigram 而不是分词？** 中文里"年终奖""个月工资"这类关键搭配，分词器偶尔会切偏（"多少个月工资" → `多少 / 个 / 月 / 工资`）。bigram 只依赖字面，不受分词质量影响，也不需要额外依赖。当 jieba 可用时用于**拒答判据的覆盖率计算**，而非打分。

#### 一个真实的教训：`set("字符串")` 不是词表

早期实现写成：

```python
_STOPWORDS = set("的了吗呢什么怎么多少...")     # ❌ 这是**字符集合**
```

`set(字符串)` 得到的是单字集合 `{'的','了','吗','什','么',...}`，于是"什么""多少""怎么"这些**整词**根本不会被过滤 —— 它们既不在文档里出现，又会撑大打分分母，让不相关的片段也拿到能过关的分数。修复方式是改用真正的词表，并额外把指令类动词（"查询""统计""帮我"）也加进去，因为它们是"让你干什么"而不是"问什么"。

### 3.5.3 回退与拒答的完整判定流程

```mermaid
flowchart TB
    A["问题"] --> KW["关键词检索（永远先跑）<br/>便宜 · 纯本地 · 可解释"]
    A --> VEC{"向量可用？<br/>_VECTOR_DISABLED_REASON"}
    VEC -->|进程内已标记不可用| FB["跳过向量，避免重复等待超时"]
    VEC -->|可用| V["向量检索 Top-K"]
    V --> BEST{"最高分 ≥ 0.5？"}
    BEST -->|否| FB
    BEST -->|是| OK["返回 vector 结果"]

    FB --> AB{"关键词无命中<br/>且 向量最高分 < 0.65？"}
    KW --> AB
    AB -->|是| ABS["拒答：abstain<br/>trace: rag_fallback<br/>'关键词与向量均判定知识库未覆盖'"]
    AB -->|否| KWF["回退 keyword-fallback<br/>trace 记录 fallback_reason 与 top_scores"]
```

关键设计：**拒答需要两个信号同时成立**。

```python
_ABSTAIN_ABSENT_RATIO = 0.4     # ① 问题里 ≥40% 的词在语料中根本不存在
_ABSTAIN_MAX_SCORE   = 0.6      # ② 且 最高分也很低
_VECTOR_STRONG_SCORE = 0.65     # 例外：向量分数足够强时仍然采信
```

为什么不能只看①？反例是"紧急出差无法事前审批，应在出差开始后多久补交申请？"—— 其中最稀少的词是「多久 / 补交」，但主题词（紧急出差 / 审批 / 申请）都在语料里，最高分高达 0.82。**此时不该拒答。** 两个信号联合判定既避免了"拿不相关内容硬凑"，也避免了"误杀有效问题"。

拒答时 `mode = "abstain"`，回答固定为：

> 知识库里未找到与该问题相关的内容（现有文档没有覆盖这个主题，请补充资料或换个问法）。

评测集第 15 题"公司2025年的战略规划是什么"就是这条链路的验证用例 —— 系统明确说找不到，而不是拿几段含"公司/年"的无关内容硬答。

### 3.5.4 进程内可用性记忆

```python
_VECTOR_DISABLED_REASON: str | None = None
```

向量检索一旦失败，就把原因记在进程内变量里，**后续请求直接走关键词，不再重试、不再等待超时**。这条优化来自一次真实的性能事故：首次失败后，每个请求都要白等数秒才回退。

## 3.6 重排与生成

### 3.6.1 重排

`retrieval.rerank_model` 的值为 `rule-{method}-keyword`，即**规则重排**：在召回集合上叠加关键词覆盖率打分后重新排序。这是无外部依赖的确定性重排，与向量分数形成互补 —— 向量管语义相近，关键词管字面命中。

### 3.6.2 答案组织：上下文窗口 vs 精炼片段

```python
# 答案主体用"上下文窗口"（步骤列表/问答对要完整），引用溯源用"精炼片段"
```

这个区分很重要：**给模型/拼答案用的文本要完整**（否则"成功方法论包括："后面缺了列表），**给用户看的引用要精炼**（否则引用一段三百字的原文，面板无法阅读）。因此同一块内容会以两种粒度分别进入 `retrieved_docs`（完整内容）与 `citations`（`quote` 字段为精炼片段）。

### 3.6.3 生成

- **LLM 路径**：把 Top-K 片段组织成编号上下文，要求模型"只依据以下资料回答，并标注引用编号"；
- **规则路径（MOCK）**：按检索顺序拼接片段并保留编号前缀。

> **诚实说明**：MOCK 模式下正文的引用编号顺序可能呈逆序（模板拼接所致），此时应**以「引用来源」面板为准**（那里严格按相关度排序）。配 Key 后由模型生成，顺序正常。

## 3.7 引用溯源

`citations` 的每个元素包含 6 个字段，构成完整的取证链：

| 字段 | 示例 | 作用 |
|---|---|---|
| `id` | `1` | 与正文中的 `[1]` 对应 |
| `doc_id` | `travel_policy` | 文档标识 |
| `title` | `差旅费管理制度 / 报销标准` | **章节路径**（PDF 由字号栈生成） |
| `source` | `travel_policy.pdf` | 源文件名 |
| `page` | `1` | **真实页码**（PDF 专有，Markdown 为 null） |
| `quote` | `单次差旅费报销总额上限为 5000 元。…` | 精炼引用原文 |

前端"知识依据"面板按此渲染为 `[1] 差旅费管理制度 / 报销标准 第 1 页：<原文>`，用户可点开片段 expander 查看完整内容与相关度。实测一次问答的引用示例（相关度降序）：

| # | 来源 | 页码 | 相关度 |
|---|---|---|---|
| 1 | 差旅费管理制度 / 报销标准（`travel_policy.pdf`） | 1 | 0.853 |
| 2 | 差旅与费用制度要点（`经营管理制度汇编.md`） | — | 0.852 |
| 3 | 报销标准（`差旅费管理制度.md`） | — | 0.848 |
| 4 | 差旅费管理制度 / 常见问题（`travel_policy.pdf`） | 1 | 0.743 |
| 5 | 第三章 报销流程（`差旅费报销制度.md`） | — | 0.705 |

## 3.8 能力边界与已知局限

| 局限 | 现状 | 影响 |
|---|---|---|
| 关键词检索无缓存 | 每次提问都重新遍历 `data/docs`、读盘、切块；实测 18.38 ms 中有 16.99 ms（92%）耗在这里 | 语料越大浪费越多（1,500 块时 198 ms） |
| 查询改写未实现 | `rag_rewrite` 步骤**只做分词**（输出 `{tokens, has_jieba}`），`query_rewritten` 直接回填原问题 | 召回质量未做同义词扩展优化 |
| PDF 解析成本 | 3.6 MB 的 PDF 单次解析约 13–17 ms，且每次提问都重做 | 与上一条同源，可由缓存解决 |
| 表格类内容 | 未做表格结构还原 | 表格型文档的检索质量下降 |
| OCR | 不支持扫描件 | 纯图片 PDF 无法解析 |

---

# 第四章 多源异构数据融合推理策略

> 实现文件：`app/services/agent.py`（588 行）

## 4.1 意图路由

路由是整条链路的第一个决策点，它必须回答：**这个问题该走数据库、走文档、两者都走，还是根本问不清楚？**

```mermaid
flowchart TB
    Q["问题"] --> SIG["信号提取<br/>SQL 关键词 / RAG 关键词 / 政策词 / 澄清词<br/>指标词 / 时间表达 / 数据范围"]
    SIG --> R1{"① 命中政策制度词<br/>且 无具体数据范围？"}
    R1 -->|是| RAG["route = rag"]
    R1 -->|否| R2{"② 命中模糊词<br/>且 未同时给出时间+指标<br/>且 无强取数信号？"}
    R2 -->|是| CL["route = clarify"]
    R2 -->|否| R3{"③ 命中指标<br/>但 无范围<br/>且 非自带口径指标？"}
    R3 -->|是| CL
    R3 -->|否| R4{"④ 同时命中 SQL 与 RAG 关键词？"}
    R4 -->|是| HY["route = hybrid"]
    R4 -->|否| R5{"⑤ 命中强 SQL 信号<br/>或 命中语义层登记的指标？"}
    R5 -->|是| SQL["route = sql"]
    R5 -->|否| RAG2["route = rag（兜底）"]
```

### 4.1.1 规则 1：政策制度优先

```python
POLICY_TERMS = ["制度","规定","规范","手册","流程","标准","政策","要求","报销","差旅",
                "住宿","年终奖","奖金","福利","迟到","考勤","请假","加班","上限","方法论","经验"]

if matched_policy and not scope:
    return "rag", {...}
```

**"无具体数据范围"是必要条件。** 因为"差旅费报销上限是多少"在语义上属于文档问答，但"华东地区2024年1月的差旅费"就是取数了。`scope` 由 `semantic.has_data_scope()` 判定：命中年份正则、命中库内真实取值、或命中维度提示词，任一成立即为"给了范围"。

这条规则的价值是挡住一类典型误判：**制度文件里天然包含大量数字**（"上限 5000 元""5 个工作日""600 元"），如果只看数字就判问数，会把制度问答全部误判成取数。

### 4.1.2 规则 2 与规则 3：什么该澄清

```python
CLARIFY_KEYWORDS = ["增长","变化","情况","怎么样","好不好","表现","趋势","如何看"]

# ② 模糊问题先澄清，但保留例外
strong_sql_signal = bool(strong_sql) and (has_time or bool(matched_metric))
if matched_clarify and not (has_time and matched_metric) and not strong_sql_signal:
    return "clarify", {...}

# ③ 提了指标却没给范围 → 澄清
if matched_metric and not scope and not any(k in q for k in _self_contained_terms()):
    return "clarify", {...}
```

两条规则合起来回答"哪些问题必须反问"：

| 问题 | 判定 | 理由 |
|---|---|---|
| `业绩增长怎么样` | clarify | 缺时间范围与对比基准 |
| `销售额是多少` | clarify | 有指标，无任何时间/维度口径 |
| `销售冠军是谁` | sql | **自带口径**（只算已完成订单），无需补充信息 |
| `2024年1月销售额`（带时间但未说拆分） | sql | 有明确取数条件，下游可自行决定拆分 |
| `业绩怎么样` | clarify | 模糊词 + 缺口径 |
| `数据查一下` | ⚠️ 落 rag | **零信息问句未识别**（已知缺口，见 6.3 与 7.5） |

### 4.1.3 弱关键词机制

```python
SQL_KEYWORDS = [... "是谁"]
_WEAK_SQL_KEYWORDS = {"是谁"}
strong_sql = [k for k in matched_sql if k not in _WEAK_SQL_KEYWORDS]
```

"是谁"是一个**弱信号**：在"销售冠军是谁"里它是取数意图，但在"报销负责人是谁"里它明显是文档问答。因此单独出现不构成取数意图，必须与其他 SQL 关键词同时出现才算。这个机制修的是一个真实副作用：早期把"是谁"当强关键词后，"报销负责人是谁"从文档问答变成了问数。

### 4.1.4 指标词表由语义层驱动

```python
@lru_cache(maxsize=1)
def _metric_terms() -> Tuple[str, ...]:
    """路由用的指标词表 = 内置 METRIC_TERMS + 语义层登记的指标名与别名。"""

@lru_cache(maxsize=1)
def _self_contained_terms() -> Tuple[str, ...]:
    """自带完整口径的指标词（公式是整条 SELECT 或带 default_where）。"""
```

这是本项目**最重要的架构性修复之一**。原始实现里，路由用的是一份写死的 `METRIC_TERMS`，而语义层只驱动 NL2SQL。结果是：在语义层给"销售冠军"补一个口语别名"老大"之后，**NL2SQL 能解析、路由却解析不了** —— 问题被当作文档问答丢给 RAG，回答"知识库里未找到"。即"语义层认识、路由不认"。

修复后，路由的指标识别也读语义层，于是**加一个别名即可全链路生效**；`_self_contained_terms()` 则让"哪些指标不需要补充口径"这个判据同样从语义层派生（公式是一整条 SELECT 语句、或带 `default_where`），而不是再维护一份名单。

## 4.2 语义层解析节点

```python
with trace.step("semantic_resolve", {"question": question}) as step:
    step["output"] = resolve_semantics(question)
```

该节点**不改变路由结果，只做记录与解释**，输出 `{matched_metric, matched_alias, time_range, ...}`。它存在的意义是：当路由此后发生分歧时，可以对照 Trace 判断"系统到底有没有听懂这句话"。

解析能力覆盖（`semantic_layer.py`）：

| 表达 | 归一化结果 |
|---|---|
| `2024年第一季度` / `2024Q1` / `2024 年 2 季度` | `('2024-01-01','2024-03-31')` |
| `2024年1月-3月` | `('2024-01-01','2024-03-31')` |
| `2024年上半年` | `('2024-01-01','2024-06-30')` |
| `上个月` / `本月` / `下个月` | 相对偏移 -1 / 0 / +1 |
| `去年` / `今年` / `明年` | 年度偏移 |
| `最近 7 天` / `最近一周` | 滚动窗口 |
| 任意四位年份 | 年份区间（含数字边界保护） |

该节点包了 `try/except`：**语义解析失败不影响主流程**，只记空值与错误原因。

## 4.3 混合查询并行执行

### 4.3.1 为什么并行

混合类问题（如"查询张伟的销售额，并总结他的成功方法论"）同时需要数据库与文档。串行执行意味着两个独立的 I/O 等待相加；并行则取两者较大值。

```python
sql_result, rag_result = await asyncio.gather(
    _safe_nl2sql(question, trace),
    _safe_rag(question, trace),
    return_exceptions=True,          # 一路炸掉不拖垮另一路
)
parallel_wall_ms = int((time.time() - started) * 1000)
```

### 4.3.2 实测收益

| 场景 | 实测 |
|---|---|
| 单跑问数 | 约 7 ms |
| 单跑问答 | 约 40 ms |
| **混合（并行）** | **41 ms** |

即 **41 ms ≈ 较慢的那一路（40 ms），而不是两路之和（47 ms）**。当前规模下绝对收益只有毫秒级，但这个优化的价值随 RAG 变慢而线性放大 —— 配置真实 LLM 后 RAG 生成会显著变慢，并行收益随之体现。

`fusion` 步骤中记录 `parallel_wall_ms`，可解释性上能直接看到并行墙钟时间。

### 4.3.3 单路失败隔离

`return_exceptions=True` 保证某一分支抛异常时，另一分支的结果仍然可用：

```python
def _failed_branch(name, exc) -> dict:
    return {
        "answer": f"{name} 环节未成功（{type(exc).__name__}），其余环节结果仍可参考，详见推理链路。",
        "error": f"{name}: {type(exc).__name__}: {exc}",
        "confidence": 0.0,
    }
```

失败信息会进入响应的 `error` 字段与 `fusion` 步骤的 `branch_errors`，前端显示为黄色提示条 —— **用户看到的是"部分环节失败但仍有结果"，而不是整页报错。**

## 4.4 结果融合

```python
def _fuse(question, sql_payload, rag_payload, debug):
    if settings.is_mock_llm:
        # LLM 不可用（含 MOCK）时降级为模板拼接，保证演示里仍有真实数字
        return _template_merge(sql_payload, rag_payload), confidence, None
    # 否则由 LLM 基于两路证据生成连贯回答
```

模板融合的输出形态：

```
【数据查询结果】根据数据库查询，销售额为 3,520,000。

【知识库依据】根据知识库检索：
[1] 张伟同志连续多个季度获得销售冠军，其成功方法论包括：
1. 客户关系维护：坚持每月回访重点客户… 2. 产品知识深耕：…
```

**分节标注来源**是刻意的设计：融合回答里每个数字、每段表述都能立刻看出"它来自哪里"。合并没有抹掉证据边界，而是把边界显式化。

## 4.5 程序化证据校验

这是本系统可信性的**最后一道闸门**，也是最核心的创新点之一：**回答给出之后，用代码再问一遍"这句话有证据吗"。**

### 4.5.1 校验维度

| 分支 | 校验项 | 判据 |
|---|---|---|
| SQL | 是否生成了 SQL | `sql` 为空 → `nl2sql_error` |
| SQL | 执行是否出错 | `sql_result.error` 非空 → `sql_execution_error` |
| SQL | 结果是否为空 | `row_count == 0` → `zero_rows` |
| SQL | **答案里的数字有无数据支撑** | 抽取答案中的数字（≥2 位），逐个到 `sql_result.rows` 中查找 |
| RAG | 是否召回了片段 | `retrieved_docs` 为空 → `no_retrieved_docs`（高危） |
| RAG | 引用编号是否越界 | 正文 `[n]` 中的 `n` 超出引用总数 |
| RAG | 答案里的数字有无出处 | 逐个到召回片段文本中查找 |

```python
_NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
_SQL_HIGH_ISSUES = ("nl2sql_error", "sql_execution_error", "empty_result", "zero_rows")
_RAG_HIGH_ISSUES = ("no_retrieved_docs",)

def _numbers_in(text, min_digits=2) -> set:
    """抽出文本里的数字（去掉千分位）。位数下限用于过滤"1 个""3 类"这类噪音。"""
```

**"回答里出现了数据里没有的数字"是幻觉最直接的信号。** 例如模型若把 3,520,000 说成 3,250,000，校验会立刻发现这个数字在 `rows` 中不存在。

### 4.5.2 严重度与降级

```python
def _severity(issues, scope) -> str:
    # 命中高危项 → "high"；仅有轻微问题 → "low"；无问题 → "none"
```

降级动作（`_apply_evidence_downgrade`）：

```python
if check.get("severity") != "high":
    return payload                      # 轻微问题不打扰用户
if any(word in answer for word in _HONEST_PATTERNS):
    return payload                      # 回答已经承认查不到，不再叠一句
note = f"\n\n（⚠️ 证据校验未通过：本次回答缺少数据支撑，请核实后再使用。原因：{reason}）"
return {**payload, "answer": answer + note,
        "confidence": min(float(payload.get("confidence") or 0.0), 0.3)}
```

三个细节值得说明：

1. **只有严重缺失才降级。** 轻微问题（如某个 3 位数字未找到出处）不打扰用户，否则提示会变成噪音。
2. **回答本身已诚实说明查不到时不再叠加。** `_HONEST_PATTERNS` 包含"未找到/没有找到/没有覆盖/无数据/未成功/失败/无法"，避免同一件事被说两遍。
3. **不删原文、不改路由。** 降级只做两件事：追加一句提示、压低置信度。原文与路由保持不变 —— 这样证据仍然可查，用户也能看到"系统自己知道这次不稳"。

### 4.5.3 多路校验合并

```python
def _combine_checks(*checks) -> dict:
    """mixed 场景：只有所有路都缺证据才算 high。"""
    all_high = all(c.get("severity") == "high" for c in checks)
    severity = "high" if all_high else ("low" if issues else "none")
```

**混合场景的判据是"两路都缺证据"才算严重。** 只要有一路证据充分，另一路的缺失就不至于让整个回答不可信 —— 否则"数字有、文档没找到"这种情况会被误判为严重缺失。

## 4.6 降级与兜底策略

系统在五个层次上都准备了兜底，形成"纵深防御"：

| 层次 | 兜底机制 | 用户可见结果 |
|---|---|---|
| 路由 | 无任何信号 → 兜底 `rag` | 走文档问答而不是报错 |
| Schema Linking | 指标未命中 → 澄清反问 | 反问口径，不猜 |
| SQL 生成 | LLM 不可用/失败 → 规则模板 | 仍有真实 SQL 与数字 |
| SQL 执行 | 出错 → 自修复一次（配 Key 时）→ 仍失败则返回 `error` 字段 | 显示部分失败提示 + 推理链路 |
| 检索 | 向量不可用/低分 → 关键词检索 → 仍不行则拒答 | 明确说"知识库未覆盖" |
| 答案 | 证据缺失 → 追加提示 + 压低置信度 | 回答附警示与低置信度 |
| 全链路 | Agent 最外层 `try/except` | 结构化错误响应，绝不 500 |

**"绝不 500"是可验证的。** `scripts/robustness_test.py` 专门对此做了断言：20 条含空串、600 字超长、纯符号、纯空格的用例，实测 **无任何 5xx**。

---

# 第五章 可解释性实现方案

> 实现文件：`app/core/trace.py`（120 行）+ 前端「推理链路」页签

可解释性在本项目中被当作设计约束，从第一次提交起就写进契约：每一次工具调用都必须留下可回放的证据。

## 5.1 Trace 数据结构

```python
class Trace:
    def __init__(self, trace_id=None, question=""):
        self.trace_id = trace_id or str(uuid.uuid4())
        self.question = question
        self.steps: List[Dict[str, Any]] = []
        self.start_time = time.time()
        self.finished: Optional[float] = None
```

单个步骤的字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `step` | int | 步骤序号（从 1 开始） |
| `tool` | str | 工具名（见 5.6 白名单） |
| `input` | any | 输入（结构化） |
| `output` | any | 输出（结构化） |
| `start` / `start_iso` | float / str | 开始时间（时间戳 + ISO 双格式） |
| `end` / `end_iso` | float / str | 结束时间 |
| `elapsed_ms` | int | 本步耗时 |
| `status` | str | `ok` / `warning` / `error` |
| `error` | str \| null | 异常信息 |
| `meta` | dict | 可选：模型元信息（模型名、token 数） |

## 5.2 全链路落盘

### 5.2.1 上下文管理器写法

```python
@contextmanager
def step(self, tool: str, input_data: Any = None):
    record = {"step": -1, "tool": tool, "input": input_data, "status": "ok", "error": None, ...}
    try:
        yield record
    except Exception as e:
        record["status"] = "error"
        record["error"] = f"{type(e).__name__}: {e}"
        raise                        # 继续向上抛，让 agent/routes 兜底，但痕迹必须留下
    finally:
        record["step"] = len(self.steps) + 1     # 序号在"追加时"分配
        self.steps.append(record)
```

调用方必须写成 `with trace.step(...) as s: s["output"] = ...`。**这里有一个真实事故**：早期代码写成

```python
if debug:
    trace.step("debug_mode", {...})      # ❌ 只是创建了上下文管理器，从未进入
```

结果这一步**永远不落痕**，静默失效。改用 `with` 后修复。

### 5.2.2 步骤编号为什么在 append 时分配

```python
# 序号在追加时分配：并发分支（asyncio.gather）里若在进入时就编号，
# 内层步骤会与外层步骤撞号，导致链路出现两个 "step: 3"
```

混合场景下 SQL 路与 RAG 路并行执行。如果进入上下文时就占用序号，两条并行分支会各自编号并发生碰撞，Trace 里出现两个 `step: 3`，回放时无法确定顺序。改为 append 时编号后，序号严格等于"记录顺序"，**在并行场景下依然单调递增且无重复**。

`tests/test_trace.py` 中有 7 线程并发断言，校验 `trace_id` 唯一、步骤编号连续不交叉。

### 5.2.3 落盘与生命周期

```python
def save(self, trace_dir=None) -> Optional[str]:
    """写入 data/traces/{trace_id}.json"""
```

- 由路由层在响应返回前调用（`settings.save_traces = True` 时）；
- 路径通过响应的 `trace_path` 字段回传前端，界面底部显示"已落盘 …"，用户可点「下载推理链路」导出完整 JSON；
- 落盘内容即响应中的 `steps` 数组，**前端展示与磁盘存档是同一份数据**，不存在"页面好看、存档缺失"的情况。

## 5.3 工具调用链可视化

前端「推理链路」页签按时间轴渲染全部步骤：

- 页签标题即摘要：`推理链路 8 步 7 ms`；
- 存在 `status = error` 的步骤时标题转为警示态；
- 每个步骤展示 `工具名`、`耗时`、`状态`，可展开查看 `input` / `output` / `meta`；
- 有 `meta` 的步骤额外显示"模型元信息（可解释性：用了哪个模型 / 多少 token）"。

同时消息头部用三个 `st.metric` 给出**一眼可读的质量指标**：

| 指标 | 含义 |
|---|---|
| 置信度 | 本次回答的把握（0~1） |
| 总耗时 | 后端 `total_ms` |
| 推理步数 | `len(steps)` |

**"推理步数"是一个低成本但高信息量的指标**：问数问题通常 8 步，澄清问题只有 4 步 —— 评委扫一眼就能看出"这次系统到底做了多少事"。

## 5.4 证据校验节点

证据校验作为**独立步骤**写入 Trace，而不是藏在代码里的隐式判断：

```python
with trace.step("evidence_check", {"scope": "sql", "answer_digits": [...],
                                   "row_count": n}) as step:
    step["output"] = {"severity": "high", "issues": ["zero_rows"], ...}
```

这样做有三个好处：

1. **可审计**：评委能看到"系统自己检查了什么、结论是什么"；
2. **可回归**：测试可以直接断言某类问题必须产生某个 issue；
3. **可统计**：批量评测时可以统计 `evidence_status` 的分布。

混合场景下会有**两个** `evidence_check` 步骤（分别校验 SQL 路与 RAG 路），`fusion` 步骤再汇总为 `evidence_status`。

## 5.5 Trace 回放接口

```
GET /api/trace/{trace_id}
```

返回完整 Trace 文档（含 `steps`、`question`、时间戳）。用途：

- **现场举证**：任意一条历史回答都可以原样回放，逐步骤复盘；
- **离线分析**：落盘的 JSON 可批量读取，用于统计工具调用分布、耗时瓶颈；
- **故障复现**：出问题的请求可以把 Trace 直接发给队友，无需重演环境。

**"回放"意味着不需要重新执行任何模型或查询** —— 这是可解释性与"再跑一次"的本质区别。

## 5.6 工具名清单与契约约束

契约规定工具名只能取以下白名单内的值：

| 阶段 | 工具名 |
|---|---|
| 入口 | `receive` |
| 多模态 | `mm_parse` |
| 理解 | `intent`、`semantic_resolve` |
| 问数 | `schema_linking`、`nl2sql_generate`、`sql_validate`、`sql_execute`、`sql_repair` |
| 问答 | `rag_rewrite`、`rag_retrieve`、`rag_rerank`、`rag_generate`、`rag_fallback` |
| 融合与校验 | `evidence_check`、`fusion`、`clarify` |
| 其他 | `debug_mode` |

**为什么要有白名单？** 因为工具名是前端做时间轴分组、评测脚本做统计、契约测试做断言的共同依据。若各处随意命名（`sql_exec` / `execute_sql` / `run_sql`），可解释性数据的下游消费会立刻失效。

一次典型的纯问数请求，Trace 形态如下：

```
1.receive(0ms,ok) → 2.intent(0ms,ok) → 3.semantic_resolve(0ms,ok)
→ 4.schema_linking(4ms,ok) → 5.nl2sql_generate(0ms,ok) → 6.sql_validate(0ms,ok)
→ 7.sql_execute(0ms,ok) → 8.evidence_check(0ms,ok)
```

---

# 第六章 中级任务攻克方案详述

> 本章逐项说明各中级任务的实现方案、关键取舍、验证方式与剩余边界。
> **说明**：各节标题沿用赛题任务书措辞；其中"智能"等表述在本项目中的落地方式是**确定性代码**而非模型自由判断，理由在各节中说明。

## 6.1 中级 1：要素精准识别与问题改写

### 任务理解

用户不会按数据库字段名提问。"营收""业绩""营业额"都是同一个指标；"一季度""Q1""前三个月"都是同一个时间区间。这一关要解决的是**口语表达与结构化查询之间的语义鸿沟**。

### 实现方案

| 能力 | 实现位置 | 说明 |
|---|---|---|
| **别名归一** | 语义层 `business_metrics[].aliases` + `_match_metric()` | 指标名与别名同权参与最长匹配 |
| **时间口语标准化** | `_MONTH_PATTERN` / `_QUARTER_PATTERN` / `_YEAR_PATTERN` + `semantic_layer.parse_time_range()` | 四种时间表达 → 结构化区间 |
| **问题改写中间态** | `_rewrite()` → 响应字段 `rewritten_question` | 输出"自然语言 → 结构化意图"的显式映射 |
| **零信息问句识别** | ⚠️ **未实现**（见边界） | 待补 |
| **错别字纠错** | ⚠️ **未实现**（见边界） | 待补 |

### 别名归一

语义层当前登记的别名：

| 标准指标 | 别名 | 验证用例 |
|---|---|---|
| 销售额 | 营收、销售收入、业绩、金额 | `查询2024年1月的营收` → `2,230,000` ✅ |
| 销售冠军 | 销冠、业绩冠军、销售第一、老大 | `销冠是谁` / `老大是谁` → `张伟` ✅ |
| 销售数量 | 销量、件数 | `查询2024年3月的销售数量` → `990` ✅ |
| 地区 / 产品 / 销售员 | 区域、大区 / 商品、品类 / 业务员、销售人 | `统计各地区的销售额` ✅ |

`老大是谁` 这条用例特别值得关注：它是**纯口语别名**，靠"语义层登记别名"即可全链路生效，无需改代码。验证时它同时穿过了三个层次 —— 路由的指标识别、Schema Linking 的指标匹配、冠军形态判定（详见 6.4）。

### 时间口语标准化

| 用户表达 | 结构化结果 | 生成条件 |
|---|---|---|
| `2024年1月` | 2024-01 | `month = '2024-01'` |
| `2024年第一季度` | 2024-01 ~ 2024-03 | `month BETWEEN '2024-01' AND '2024-03'` |
| `2024Q1` / `2024 年 2 季度` | 同上 | 同上 |
| `2024年` | 全年 | `substr(month, 1, 4) = '2024'` |
| `2024年1月-3月` | 2024-01 ~ 2024-03 | 区间 |
| `2024年上半年` | 2024-01 ~ 2024-06 | 半年 |

### 问题改写中间态

`rewritten_question` 是"系统到底听懂了什么"的显式答案：

```
用户输入：查询2024年1月的销售额
rewritten_question: 指标=销售额；维度=产品；筛选=month = '2024-01'；表=sales
```

这一字段在前端「数据依据」页签顶部以 caption 形式展示。它的价值在于**把中间态暴露给用户核对**：如果改写结果与用户意图不符，用户在看到 SQL 之前就能发现问题。

### 边界与剩余缺口（如实说明）

| 缺口 | 表现 | 实测 |
|---|---|---|
| 指标名错别字 | `销售客是多少`（销售额）| 路由落 `rag`，回答"知识库里未找到"。根因是 `_match_metric` 只做精确子串匹配 |
| 人名错别字 | `张玮的业绩`（张伟）| 路由落 `clarify`（识别到"业绩"是指标、但无法确认人名），**未真正纠正人名** |
| 零信息问句 | `数据查一下` | 落 `rag` 兜底而非澄清 |

这三条是鲁棒性专项测试中**仅剩的两个未通过项**（对应第 7 章 18/20 中的 2 项）。修复方向明确（编辑距离/字面重叠模糊匹配、零信息判据），已列入 7.5 的改进清单。

## 6.2 中级 2：可扩展要素提取（语义层驱动）

### 任务理解

"可扩展"意味着：**新增业务要素时，改动应集中在配置而非代码。** 这既是为了降低维护成本，也是三人并行开发能零冲突合并的前提。

### 实现方案：单一事实来源

```mermaid
flowchart TB
    CFG["data/schema_description.json<br/>（唯一事实来源）<br/>tables[] + business_metrics[]"]
    CFG --> NORM["运行时归一化 _normalize_schema()<br/>兼容历史字段名<br/>business_metrics 折叠进所属表"]
    NORM --> CACHE["@lru_cache 进程内缓存"]
    CACHE --> A1["NL2SQL：指标/别名/维度/公式/口径"]
    CACHE --> A2["路由：指标词表 _metric_terms()<br/>自带口径判定 _self_contained_terms()"]
    CACHE --> A3["澄清话术：可选指标与维度<br/>_available_metrics() / _available_dimensions()"]
    CACHE --> A4["Schema Linking：维度标签 dimension_labels()"]
    DB[("运行时查库")] --> A5["取值过滤：semantic.values()<br/>各文本列 DISTINCT 真实值"]
    A5 --> A1
```

**六个消费点全部从配置派生**，其中第四、第五个还结合了运行时数据的事实：

- 维度触发词来自语义层列的中文名与别名（`dimension_labels()`）；
- **可枚举取值不来自配置，而来自实时查库**（`semantic.values()`），因此"库里新增了一个销售员"这种数据侧变化会自动生效。

### 攻克过程中的三次"去硬编码"

这一关的实现经历了三次具体缺陷的倒逼：

| 轮次 | 问题 | 修复 |
|---|---|---|
| 第一次 | 换数据域（`sales_orders` → `sales`）后，硬编码的指标词表与字段名让 NL2SQL 与路由集体失效 | NL2SQL 的指标/维度/取值全部改为读语义层 |
| 第二次 | 路由仍用写死的 `METRIC_TERMS`，导致"语义层加了别名、路由不认识" | 新增 `_metric_terms()`，路由的指标词表也读语义层 |
| 第三次 | 冠军形态判定用写死的 `_CHAMPION_WORDS`，导致新别名匹配到指标却被判 `unsupported` | 改为按语义层 `formula` 是否是一整条 SELECT 语句判定 |

第三次修复的意义超出了"修 bug"本身：它把"这个指标需要专门的 SQL 形态吗"从一个**代码事实**变成了一个**配置事实**。以后新增"末位销售员""同比增长最快的地区"这类指标，只要在语义层写好公式，就能被正确分类。

### 澄清话术的动态生成

```python
def _available_metrics() -> List[str]:
    """语义层里登记的指标名（用于动态生成澄清话术，避免写死业务词）。"""

text = "为了给你准确的数字，需要先明确查询口径 —— 请补充：① 时间范围（例如 2024年1月，或某个月份/季度）；"
text += f"② 指标（{' / '.join(metrics[:5])}）；" if metrics else "② 指标；"
text += f"③ 拆分维度（{' / '.join(dimensions[:5])}）。" if dimensions else "③ 拆分维度。"
```

实测输出的澄清话术：

> 为了给你准确的数字，需要先明确查询口径 —— 请补充：① 时间范围（例如 2024年1月，或某个月份/季度）；② 指标（销售额 / 销售数量 / 销售冠军）；③ 拆分维度（按地区 / 按产品名称 / 按销售员）。

**话术里的业务词全部来自语义层**。这一点在"换数据域"时价值最明显：语义层换成"设备表 / 工单表"之后，澄清话术会自动变成新领域的词汇，不需要改任何代码。

### 配置层的数据保护

语义层由 `scripts/init_data.py` 生成。该脚本原本会**无条件覆盖** `data/eval/questions.jsonl`，把人工维护的 30 题评测集砍回内置的 15 题模板。现已加入护栏：

```python
if eval_path.exists() and eval_path.stat().st_size > 0:
    print(f"[跳过] 评测集已存在（{count} 条），未覆盖：{eval_path}")
    return
```

实测验证：跑完整 `init_data.py` 后，评测集 SHA256 **字节级完全一致**，且语义层中的"老大"别名未被冲掉。

## 6.3 中级 3：智能语义校验与澄清

### 任务理解

"校验与澄清"是一体两面：**口径不全时要问清楚（澄清），口径齐全但要检查结果是否可信（校验）。**

> **关于"智能"的说明**：本模块的校验与澄清**刻意采用确定性代码实现，而非让模型自由判断**。理由是可审计性 —— 模型可以自由生成表述，但不应该能自行决定"我说的算不算证据"。这一取舍是 6.x 各节中最重要的设计立场。

### 6.3.1 澄清：不猜口径

触发条件（详见 4.1.2）：

```python
# 规则 2：模糊词 + 未同时给出时间与指标 + 无强取数信号
# 规则 3：命中指标 但 未给范围 且 非自带口径指标
```

四条实测用例：

| 输入 | 路由 | 澄清话术要点 |
|---|---|---|
| `业绩怎么样` | clarify | 缺时间范围与拆分维度 |
| `业绩增长怎么样` | clarify | 缺时间范围与对比基准 |
| `看看情况` | clarify | 完全没说查什么 |
| `销售额是多少` | clarify | 有指标、无口径 |

`销售额是多少` 是最能说明问题的一条：**同一个"销售额"，口径不同数字完全不同**（2024年1月是 2,230,000，全年是 9,440,000，已完成订单是 7,070,000）。不澄清就等于给出错误答案。

澄清响应同时满足契约：

```json
{"route": "clarify", "need_clarification": true,
 "clarification_question": "为了给你准确的数字，需要先明确查询口径 —— …",
 "confidence": 0.3}
```

前端用 `st.warning` 渲染为橙色提示框，推断链路只走到 `clarify` 就停止（实测 4 步，**没有 `sql_execute`**）—— 这本身就是"系统没有硬凑数字"的证据。

### 6.3.2 校验：程序化证据核对

四个校验维度的实现详见 4.5。这里补充两个工程细节。

**细节一：数字抽取的位数下限。**

```python
def _numbers_in(text, min_digits=2) -> set:
    """位数下限用于过滤"1 个""3 类"这类噪音。"""
```

如果不过滤，答案里"共 3 组"的"3"会被当成待核验数字，产生大量假警报。设下限为 2 位后，校验只关注真正的业务数字（千级以上）。

**细节二：回答已经承认查不到时不再叠加提示。**

```python
_HONEST_PATTERNS = ("未找到","没有找到","没有覆盖","无数据","未成功","失败","无法")
if any(word in answer for word in _HONEST_PATTERNS):
    return payload
```

否则会出现"系统已说找不到 + 系统再补一句证据不足"的重复提示，反而降低可信度观感。

### 6.3.3 校验结论的可解释性

校验结论作为独立步骤落盘，可被前端展示、被测试断言、被评测统计：

```json
{"tool": "evidence_check",
 "input": {"scope": "sql", "row_count": 0, "answer_digits": ["1999"]},
 "output": {"severity": "high", "issues": ["zero_rows"], "ok": false}}
```

混合场景下会有两个 `evidence_check`，`fusion` 步骤汇总 `evidence_status`（`ok` / `warning` / `insufficient`）。

## 6.4 中级 4：精准 Schema Linking

### 任务理解

Schema Linking 是 Text-to-SQL 的第一道也是决定性的一道关卡：把自然语言映射到"用哪张表、哪些列、什么条件"。**映射错了，后面 SQL 写得再漂亮也是错的。**

### 实现方案

本项目的实现是：**语义层精确匹配 + 库内真实取值过滤 + 规则化 JOIN/时间推断**。

| 步骤 | 方法 | 关键取舍 |
|---|---|---|
| 指标 | 语义层指标名/别名最长匹配 → 数值列中文名兜底 | 最长匹配优先，避免"销售数量"被"数量"截胡 |
| 维度 | 需显式分组意图（按/各/分/每/排名/对比/top/最高/最低） | 宁可漏分组，不可误分组 |
| 时间 | 四条正则（月/季/年/环比） | 数字边界保护，避免长数字被截取 |
| 过滤取值 | 运行时查库 `DISTINCT` 真实值 | 不维护同义词表，避免配置漂移 |
| 关联表 | 另一张表的列或取值被点名 → `_JOIN_RULES` | 显式配置一处收口，不做通用外键推断 |

### 三条设计原则

**原则一：禁用"看起来像分组"的词。**

```python
if dimension and not any(m in question for m in ("按","各","分","每")):
    if any(w.startswith(f"{column} ") for w in where):
        dimension = None      # "华东地区的销售额"是过滤，不是按地区分组
```

**原则二：区分"有指标的裸问题"与"给了范围的问题"。** 这由 `has_data_scope()` 判定，且它**刻意不把指标列的中文名算作范围**：

```python
# 注意：不能把语义层里指标列的中文名/同义词算进来 —— 例如 salesperson 的同义词含"销售"，
# 而"销售额是多少"里恰好有"销售"，若一并匹配就会把"没给口径"误判成"给了范围"。
```

这是一个非常隐蔽的陷阱：`salesperson` 的别名包含"销售"，而"销**售**额是多少"里恰好也有"销售"两个字。如果不做这层隔离，"销售额是多少"会被判定为"已给出数据范围"，从而跳过澄清、直接返回一个口径不明的数字。

**原则三：判据尽量取自语义层，而非代码里的词表。** 见 6.2 的三次去硬编码。

### 日期/年份正则的两次修正

| 修正 | 原因 | 影响 |
|---|---|---|
| `20\d{2}` → `\d{4}` | 非 20xx 年份的时间条件被**静默丢弃**，SQL 退化成全量聚合 | 用户问 1999 年，返回 2024 年总量且置信度 0.85 —— **答错而非拒答**，本模块最严重缺陷 |
| 补 `(?<!\d)…(?!\d)` 数字边界 | 放宽后"12345年"会被截取后四位识别为 2345 年 | 实测 `12345年` / `订单号98765年` 由误匹配变为 `None` |

两次修正共涉及 9 处正则（`nl2sql` 3 处、`semantic` 1 处、`semantic_layer` 5 处）—— 之所以要全部对齐，是为了避免出现"SQL 按 1999 年过滤、Trace 却显示 `time_range=None`"的自相矛盾。

### 验证

| 验证项 | 结果 |
|---|---|
| 主评测集 10 道问数题 SQL 生成命中 | **10/10** |
| 主评测集 10 道问数题答案关键词命中 | **10/10** |
| Schema Linking 耗时中位数 | **0.030 ms**（与表行数无关） |
| Trace 可解释性 | 每步记录 `metric / dimension / filters / join / reason` |

## 6.5 中级 5：高质量多表关联 NL2SQL

### 任务理解

多表关联是问数从"单表统计"走向"业务分析"的分水岭。本项目的典型场景是"销售业绩"与"员工组织信息"两张表的关联。

### 实现方案

**关联推断**：`_match_join()` 判断问句是否点名了**另一张表**的列或取值。

```python
_JOIN_RULES = {("sales", "employees"): "{sales}.salesperson = {employees}.name"}
```

**要素补齐**：在底表列之外，额外 `SELECT` 关联表的被点名列，并把关联表上的取值过滤加入 `WHERE`。

```python
extra_where                 # 如 e.department = '销售部'
aliased = [w if w.startswith(("s.", "e.")) else f"s.{w}" for w in where + extra]
```

**别名前缀的坑**：早期版本无条件给所有条件加 `s.` 前缀，导致已经是 `e.department` 的条件被二次加前缀成 `s.e.department` 而报错。修复方式是**先判断是否已有前缀**。

**生成结果**（评测集第 26 题"查询销售部各销售员的职位与销售额"）：

```sql
SELECT s.salesperson AS 销售员, e.position AS 职位, SUM(amount) AS 销售额
FROM sales s
JOIN employees e ON s.salesperson = e.name
WHERE e.department = '销售部'
GROUP BY s.salesperson, e.position
ORDER BY 3 DESC
```

实测结果：

| 销售员 | 职位 | 销售额 |
|---|---|---|
| 李娜 | 高级销售经理 | 3,680,000 |
| 张伟 | 销售总监 | 3,520,000 |
| 王强 | 销售经理 | 2,240,000 |

**这条 SQL 同时验证了四项能力**：跨表连接条件正确、关联表取值过滤生效、`GROUP BY` 双列（防止同名销售员被合并）、`ORDER BY` 序号引用聚合列有效。

### 答案表述与 SQL 同源

答案模板按 `linking["kind"] = "join"` 分支组织，保证表述与 SQL 口径一致：

> 销售额（按销售员，含职位）：李娜（高级销售经理）3,680,000、张伟（销售总监）3,520,000、王强（销售经理）2,240,000。

**"答案数字与 SQL 结果同源"是一个刻意的工程约束**：规则的答案模板直接消费 `sql_result.rows`，模型版本则由 `evidence_check` 反向核对，两条路径都无法"编数字"。

### Top-N 与排序

```python
_TOP_N_PATTERN = re.compile(r"(?:前|top)\s*([0-9一二三四五]+)\s*(?:名|位|个)?", re.I)
```

支持"前 3 名""排名前 2""top3"。实测第 27 题"按销售额排名前 3 的销售员是谁？"输出 `李娜 3,680,000、张伟 3,520,000、王强 2,240,000`。

### 性能与索引结论

多表 JOIN 是全系统唯一的性能拐点（详见 2.6）。实测结论有两条，其中第二条与直觉相反：

1. **连接键必须建索引**：50 万行时无索引 11,875 ms → 加索引 539 ms（**22.0×**）。根因是连接键两边都无索引，SQLite 只能嵌套循环，复杂度接近 O(N²)。
2. **不要给聚合维度盲目加索引**：10,000 行下给 `month`/`product_name` 加索引后，8 条聚合查询有 7 条**变慢**（0.47×–1.57×），因为聚合本就需要全表扫描，索引只增加了查询规划开销。

### 边界

| 边界 | 现状 |
|---|---|
| 关联规则覆盖 | 仅登记 1 条（`sales ↔ employees`），新增表间关系需补配置 |
| 多跳关联（3 表以上） | 不支持 |
| 冠军 SQL 形态 | 分支内写死 `salesperson` / `SUM(amount)`，泛化到其他极值指标需改代码 |
| 歧义列名 | 当前数据域无同名列冲突，未做显式限定符消歧 |

## 6.6 中级 7：不标准目录结构鲁棒识别

### 任务理解

"不标准"在本项目中具体体现为三层：

| 层面 | 不标准表现 | 应对 |
|---|---|---|
| **目录层** | 文档散落在任意子目录，命名无规律 | 递归遍历 `rglob("*")`，按**后缀**而非路径判断类型 |
| **格式层** | Markdown 与 PDF 混排，同一主题跨多个文件 | 统一解析为同一 chunk 结构（`doc_id/content/source/page/title/chunk_id`） |
| **结构层** | Markdown 用 `#` 标记层级；PDF **没有**任何显式标记 | MD 走标题切块；PDF 走**字号层级识别 + 标题栈** |

### 实现方案

**Markdown**：标题既是元数据也是切块边界，且不跨章节合并。

**PDF**：从排版特征反推结构（实现细节见 3.2.2）：

```python
is_heading = len(text) <= 80 and size > body_size * 1.15     # 字号显著大 + 文本短
if is_heading:
    while headings and headings[-1][0] <= size:
        headings.pop()                                        # 维护层级栈
    headings.append((size, text))
title = " / ".join(text for _, text in headings)              # 生成章节路径
```

### 实测产物

| 指标 | 值 |
|---|---|
| 文档数 | **7 份**（6×Markdown + 1×PDF） |
| 语义块数 | **30 个** |
| PDF 章节路径示例 | `差旅费管理制度 / 报销标准` |
| PDF 块 ID | `travel_policy#p1#c1`（含页码与块序） |
| 页码保留 | ✅ 引用可显示"第 1 页" |

### 切片策略应对的两个真实失败

| 失败现象 | 根因 | 修复 |
|---|---|---|
| 第 8/11 题（成功方法论）检索命中"引子"却拿不到内容 | 严格一段一块，把"其成功方法论包括："与紧随其后的条目列表切成了两块 | 短段合并（`_PARAGRAPH_MERGE_MAX = 300`），**且不跨章节合并** |
| PDF 引用页码错位 | 切块跨越了页边界 | 换页强制 `flush()`，**宁可多切一块，不可让引用指向错误页码** |

### 与检索链路的衔接

切片产物同时被两条检索链路消费：

- **向量检索**：`f"{title}\n{content}"` 参与嵌入，标题命中可提升召回；
- **关键词检索**：`score = |query∩content| / |query| + 0.1×|query∩title|`，标题同样加权。

**元数据（`title` / `page` / `source`）在两个索引中都被完整保留**，这是引用溯源能够精确到页与章节的基础。

---

# 第七章 系统测试与性能评估

## 7.1 测试数据集

本项目的评测体系由四个部分组成，覆盖"功能正确性"与"非理想输入鲁棒性"两类目标。

| 数据集 | 规模 | 文件 | 用途 |
|---|---|---|---|
| **主评测集** | 30 题 | `data/eval/questions.jsonl` | 路由、SQL、RAG、澄清的功能回归 |
| **鲁棒性用例集** | 5 类 × 4 = 20 条 | 内置于 `scripts/robustness_test.py` | 非理想输入容错 |
| **历史数据集** | 20 题 | `data/eval/legacy_day1.jsonl` | Day1 旧数据层（`sales_orders`）用例，已隔离不参与评分 |
| **自动化测试** | 36 个测试函数 / 65 项用例 | `tests/` | 契约守卫、路由回归、Trace 完整性、前端渲染 |

### 7.1.1 主评测集构成

| 类别 | 题数 | 覆盖能力 | 示例 |
|---|---|---|---|
| 问数（`sql`） | 10 | 聚合、分组、时间过滤、状态过滤、Top-N、季度、环比、多表 JOIN、冠军口径 | `查询2024年1月的销售额`、`销售冠军是谁`、`2024年2月销售额相比1月环比增长了多少？` |
| 文档问答（`rag`） | 16 | 单文档事实、跨文档一致、知识库外拒答 | `差旅费报销上限是多少？`、`二线城市住宿费每晚最多报销多少？`、`公司2025年的战略规划是什么` |
| 混合（`hybrid`） | 2 | 双源融合 | `查询张伟的销售额，并总结他的成功方法论` |
| 澄清（`clarify`） | 2 | 口径不全反问 | `业绩增长怎么样`、`销售额是多少` |

题目字段包括 `id` / `question` / `expected_route` / `expected_answer_contains`，部分题目带 `origin_id` / `source` / `difficulty` 便于溯源。

**为什么要设计"答案关键词命中"这一列？** 因为只统计路由会漏掉"**路由对但答错**"这种情况 —— 例如路由正确落到 `sql`，但 SQL 漏掉了 `status='已完成'` 条件，冠军算成了李娜。关键词命中率专门用来抓这类**假绿灯**，历史上正是它抓出了销冠口径算错的问题。

### 7.1.2 鲁棒性用例集构成

| 类别 | 题数 | 考察点 | 示例 |
|---|---|---|---|
| 错别字 | 4 | 指标名/人名/制度词写错能否容错 | `销售客是多少`、`张玮的业绩`、`报销上现是多少` |
| 别名 | 4 | 口语别名能否归一 | `营收`、`业绩`、`销冠`、`老大` |
| 模糊输入 | 4 | 缺口径时能否澄清而非瞎猜 | `业绩怎么样`、`数据查一下`、`看看情况` |
| 空结果 | 4 | 越界/无覆盖时能否结构化拒答 | `查询1999年的销售额`、`公司的碳排放目标是多少` |
| 异常输入 | 4 | 不崩且返回结构化响应 | 空字符串、600 字超长、`!@#$%^&*()`、纯空格 |

**数据集的自我纠错**：最初拟用"公司有没有海外业务"作为空结果用例，实测发现 `2024年销售工作总结.md` 中确有"公司计划进一步拓展海外市场"，属于**已覆盖内容**。因此该条被移至"反向校验"（语料已覆盖时不得拒答），改用真正无覆盖的"公司的碳排放目标是多少"。

## 7.2 评估指标定义

### 7.2.1 功能指标

| 指标 | 定义 | 判定方式 |
|---|---|---|
| 路由命中率 | `route == expected_route` | 30 题全量统计（`expected_route` 为空者不计分） |
| SQL 生成命中 | `expected_route = sql` 且 `sql` 字段非空 | 10 题 |
| RAG 召回命中 | `expected_route = rag` 且 `retrieved_docs` 非空 | 16 题 |
| 澄清命中 | `expected_route = clarify` 且 `need_clarification = true` | 2 题 |
| 答案关键词命中 | `expected_answer_contains` 全部出现在答案中（比对时忽略千分位逗号） | 30 题 |

### 7.2.2 鲁棒性指标

| 类别 | 通过判据 |
|---|---|
| 错别字 / 别名 | `route` 落在该条声明的可接受集合内，且答案包含 `must_include` 词 |
| 模糊输入 | `route == clarify` 且 `need_clarification = true` 且澄清话术非空 |
| 空结果 | **按路由分别判定**：SQL 要求 `row_count == 0`；RAG 要求无召回或含精确拒答措辞 |
| 异常输入 | HTTP < 500 且响应体是 JSON（2xx 需含 `route`；4xx 需含 `detail`） |
| 通用 | 返回业务响应者要求 `steps` 非空（证据链完整性） |

**这里有一个必须记录的"假绿灯"教训。** 判定器最初写成"没有 `retrieved_docs` 就算空结果"，于是 SQL 路由（本来就没有检索结果）下"返回了 1 行错误数据"也被判成"正确拒答"。修正后改为按路由分别判定，两条用例的判定结果随之从"通过"翻转为"不通过"，也正因如此才发现并修复了年份正则丢弃时间条件这一严重缺陷。**评测器本身也需要被怀疑。**

### 7.2.3 性能指标

| 指标 | 口径 |
|---|---|
| 平均耗时 | 后端 `total_ms` 平均值（服务端处理时间，**不含客户端连接开销**） |
| 中位数 / 最长 | 同上的中位数与最大值 |
| 端到端总耗时 | 评测脚本墙钟时间（**含连接开销**，用于暴露网络层问题） |
| SQL 执行时延 | `sql_result.execution_ms` |
| 规则链路时延 | 意图路由 + Schema Linking + SQL 生成的进程内耗时 |

## 7.3 测试结果与分析

> **口径声明（避免误读）**：以下数据均在 **MOCK 模式（未配置 `LLM_API_KEY`）** 下实测 —— 问数走**语义层驱动的规则基线**，问答走本地向量库 + 规则重排。配置 LLM Key 后 NL2SQL 与融合改由模型生成，**时延将由模型响应时间主导，本表的毫秒级数字与命中率不再直接适用**。因此"SQL 生成命中 10/10"应理解为**规则基线在自建评测集上的数值正确率**，而非通用 NL2SQL 准确率。

### 7.3.1 主评测集结果（30 题）

| 指标 | 结果 |
|---|---|
| **路由命中率** | **30 / 30 = 100.0%** |
| **答案关键词命中率** | **30 / 30 = 100.0%** |
| SQL 生成命中 | **10 / 10** |
| RAG 召回命中 | **15 / 16** |
| 澄清命中 | **2 / 2** |
| 平均耗时 | **19 ms**（中位数 28 ms，最长 43 ms） |

**关于 RAG 15/16**：未命中的第 15 题"公司2025年的战略规划是什么"`retrieved_docs` 为空，属**设计上的正确拒答**（知识库确实没有 2025 年规划），只是被指标口径计为"未命中"。实测行为符合预期，对外表述建议为"15/16 命中 + 1 次正确拒答"。

### 7.3.2 鲁棒性测试结果（20 条）

| 类别 | 通过 | 通过率 |
|---|---|---|
| 错别字 | 3 / 4 | 75% |
| 别名 | **4 / 4** | **100%** |
| 模糊输入 | 3 / 4 | 75% |
| 空结果 | **4 / 4** | **100%** |
| 异常输入 | **4 / 4** | **100%** |
| **总计** | **18 / 20** | **90.0%** |

补充检查（不计入通过率）：

| 检查 | 结果 | 意义 |
|---|---|---|
| A. 服务存活性 | ✅ 异常输入跑完后 `/health` 仍正常 | 进程未被打挂 |
| B. 业务层穿透 | ✅ 4/4，直接调 `run_agent` 喂异常输入均正常返回、无异常外抛 | 区分"边界挡住了"与"业务层其实会扛不住" |
| C. 反向校验 | ✅ 语料已覆盖的主题不被误拒答 | 防止把"该拒答时拒答"优化成"什么都拒答" |

**未通过的 2 条**：`销售客是多少`（指标名错别字）、`数据查一下`（零信息问句）。两者根因明确，属 7.5 的待办项。

**改进轨迹**：本项测试首轮结果为 **15/20**，经两轮修复（年份正则放宽 + 数字边界、语义层补"老大"别名并让路由/形态判定读语义层）后提升至 **18/20**。修复过程中发现的一个更深层问题是：**"冠军"这个概念曾在三个层次被分别硬编码**（路由的关键词表、SQL 形态判定、SQL 模板），语义层只驱动了其中一层 —— 现已统一改为从语义层派生。

### 7.3.3 自动化测试

| 项 | 结果 |
|---|---|
| 测试函数 | 36 个 |
| 用例数 | **65 项全部通过** |
| 覆盖范围 | 契约守卫（9）、前端渲染（4）、路由回归（按 30 题参数化）、Trace 完整性（6）、冒烟链路（12） |

> **环境提示**：`tests/test_frontend.py` 有 3 个端到端用例以"后端是否监听 `:8000`"为跳过条件。后端未启动时会出现 `62 passed + 3 skipped`，这是**环境依赖而非缺陷**；启动后端后为 `65 passed / 0 skipped`。

## 7.4 性能评估

### 7.4.1 复杂度分析与实测验证

| 环节 | 理论复杂度 | 实测证据 | 结论 |
|---|---|---|---|
| 意图解析 `detect_route` | **O(1)** | 12 类问题 × 200 次：中位数 **0.011 ms** | ✅ 与数据规模无关 |
| Schema Linking + SQL 生成 | **O(表数)** | 10 题 × 20 次：0.030 + 0.004 = **0.046 ms** | ✅ 只遍历元数据 |
| SQL 执行 | **O(行数)** | 1,000 → 100,000 行（100×）：全表聚合 0.06 → 14.26 ms（**238×**） | ✅ 近线性 |
| RAG 检索 | **O(块数)** | 25 → 1,500 块（60×）：4.36 → 198 ms（**46×**），单块均摊 132–174 µs | ✅ 严格线性 |

**前两项是纯常数项**（合计 0.046 ms，占端到端不到 0.2%），因此系统时延实际由后两项决定 —— 优化火力应集中在 SQL 执行与检索上。

### 7.4.2 两种数据规模对比

**小规模（当前上线形态，13 行 + 7 篇文档）**

| 路由 | 实测端到端 |
|---|---|
| 纯问数 | 1 – 7 ms |
| 纯问答 | 约 40 ms（首次含模型加载约 2.7 s） |
| 混合（并行） | 41 ms |
| 澄清 | 0 ms |
| **全量 30 题** | **平均 19–26 ms** |

**中规模（合成 10,000 行，实测 SQL 执行）**

| 查询类型 | 1,000 行 | **10,000 行** | 100,000 行 |
|---|---|---|---|
| 聚合 + 时间过滤 | 0.09 | **0.80** | 16.78 |
| 全表聚合 | 0.06 | **0.46** | 14.26 |
| 分组聚合（按地区） | 0.24 | **2.48** | 72.34 |
| Top-N | 0.22 | **2.61** | 72.95 |
| 环比（CTE+窗口） | 0.30 | **2.96** | 74.34 |
| 多表 JOIN（最重） | 0.79 | **9.85** | **304.15** |

**端到端推算**（= SQL 执行实测 + 规则链路实测 0.046 ms + 固定开销实测 ≈2 ms）：

| 场景 | 1 万行 | 结论 |
|---|---|---|
| 纯问数 · 典型 | 约 3 – 5 ms | ✅ 远低于 100 ms |
| 纯问数 · 最重（JOIN） | 约 12 ms | ✅ |
| 纯问答 | 约 40 ms（与库行数无关） | ✅ |
| 混合 | 约 45 ms | ✅ |

从 13 行扩到 1 万行（约 **770 倍**），最重查询从 0.07 ms 涨到 9.85 ms —— **响应时间仍在两位数毫秒量级**。

### 7.4.3 瓶颈定位与优化实证

| 优化项 | 状态 | 实测依据 |
|---|---|---|
| **混合并行**（`asyncio.gather`） | ✅ 已实现 | 混合 41 ms ≈ 较慢一路 40 ms，而非两路之和 47 ms |
| **向量库预加载 + 可用性记忆** | ✅ 已实现 | 启动即建索引；失败后进程内标记，避免重复等待超时 |
| **检索结果缓存** | ❌ 建议（性价比最高） | `_keyword_retrieve` 每次重新读盘切块：18.38 ms 中 **16.99 ms（92%）** 耗在候选块构建，只有 1.39 ms 是打分。缓存后预计降至约 1.4 ms（**约 13 倍**） |
| **连接键索引** | ❌ 建议（大规模必需） | 50 万行 JOIN：无索引 11,875 ms → 加索引 539 ms（**22.0×**） |
| **聚合维度索引** | ⚠️ 反例 | 10,000 行下 8 条聚合查询有 7 条变慢（0.47×–1.57×）—— **不应盲目加索引** |
| **查询改写** | ❌ 建议 | `rag_rewrite` 目前只做分词，未实现真正的问句改写 |

### 7.4.4 一次真实的网络层性能事故

评测脚本的默认后端地址原为 `http://localhost:8000`。在 Windows 上 `localhost` 会**优先解析为 IPv6 `::1`**（实测 `getaddrinfo` 返回顺序为 `['AF_INET6/::1', 'AF_INET/127.0.0.1']`），而后端监听 IPv4，于是每个请求都要先等 IPv6 连接失败再回退：

| 目标 | 建连中位数 | HTTP 中位数 |
|---|---|---|
| `localhost` | **2056.55 ms** | **2059.13 ms** |
| `127.0.0.1` | 14.29 ms | 8.32 ms |

治理动作与结果：

| 动作 | 效果 |
|---|---|
| 所有脚本与前端默认地址改为 `127.0.0.1` | 30 题评测脚本墙钟时间从 **62.4 秒 → 1.2 秒** |
| 绑定地址统一为 `0.0.0.0`（5 处配置对齐） | 与全部 `127.0.0.1` 客户端匹配 |
| 记录 `--host ::` 在 Windows 上为 **IPv6 单栈**（`IPV6_V6ONLY` 默认 1） | 已实测：`--host ::` 会让所有 `127.0.0.1` 客户端 `ConnectionRefused`；如需双栈须显式 `setsockopt(IPPROTO_IPV6, IPV6_V6ONLY, 0)` 后再绑 `::`（实测三种地址均可连） |

值得注意的一点：**这个 2 秒惩罚不会体现在「平均耗时」列里**，因为该列用的是后端上报的 `total_ms`（服务端耗时，不含客户端建连）。它只体现在脚本墙钟时间上 —— 这也是为什么评测报告同时记录"本次耗时"。

## 7.5 局限与改进方向

### 7.5.1 能力局限（如实说明）

| 序号 | 局限 | 严重度 | 现状 |
|---|---|---|---|
| 1 | 指标名错别字无法容错（`销售客`） | 中 | 落文档问答兜底 |
| 2 | 人名错别字未真正纠正（`张玮`） | 中 | 落澄清反问 |
| 3 | 零信息问句未识别（`数据查一下`） | 中 | 落 `rag` 兜底而非澄清 |
| 4 | 多模态仅占位：`mm_parse` 不提取文字 | 高（对赛题） | 链路/契约/前端/可解释性四层已就位，未接 OCR |
| 5 | 检索无缓存，语料变大后重复读盘开销放大 | 中 | 已定位，方案明确 |
| 6 | `_JOIN_RULES` 仅 1 条，多跳关联不支持 | 中 | 需补配置 |
| 7 | 冠军 SQL 形态写死 `salesperson`/`SUM(amount)` | 低 | 泛化到其他极值指标需改代码 |
| 8 | 未做并发压测 | 中 | **不应声称支持高并发** |
| 9 | 真实 LLM 路径未测 | 中 | 需配置 Key 后重新标定 |
| 10 | 同比（`_YOY_WORDS`）已定义未实现 | 低 | 缺口径时澄清 |

### 7.5.2 改进路线（按性价比排序）

| 优先级 | 改进项 | 预期收益 | 工作量 |
|---|---|---|---|
| **P0** | 检索结果缓存（进程内缓存语料切片） | RAG 检索约 **13 倍**提速，且随语料规模放大 | 小（复用现有 fingerprint 机制） |
| **P1** | 指标名 / 库内取值的模糊匹配（编辑距离 + 字面重叠 + 阈值） | 补齐鲁棒性缺口 1、2 | 中（需谨慎设阈值，仅在无精确命中时启用） |
| **P1** | 零信息问句判据（很短 + 无任何关键词/范围 + 含泛动词） | 补齐缺口 3，鲁棒性 18/20 → 20/20 | 小（注意不可与"无关键词即澄清"混同，否则会破坏知识库外拒答） |
| **P2** | 连接键索引（仅在规模化部署时） | 大规模 JOIN 22 倍提速 | 极小 |
| **P2** | 真实 OCR / 视觉模型接入 | 兑现"多模态"赛题要求 | 大 |
| **P2** | 并发压测与 SQLite 读写策略评估 | 支撑"可支撑并发"的声明 | 中 |
| **P3** | 查询改写（同义词扩展 / 检索友好改写） | 召回质量提升 | 中（建议条件触发，避免无谓时延） |
| **P3** | PDF 表格结构还原 | 表格型文档检索质量 | 大 |

### 7.5.3 工程运维待办

| 项 | 现状 | 建议 |
|---|---|---|
| Trace 累积 | `data/traces/` 已累积 2175 个 JSON 文件 | 增加保留策略（按时间/数量滚动清理） |
| `jieba.cache` | 分词时自动生成，会出现在 `git status` | 加入 `.gitignore` |
| 评测集保护 | `init_data.py` 已加护栏（不覆盖已有评测集） | 保持 |
| 绑定地址一致性 | 5 处配置已统一为 `0.0.0.0` | 保持；如需 IPv6 请用双栈方案而非 `--host ::` |

---

# 附录

## 附录 A 代码目录结构

```
ecloud-agent/
├── app/
│   ├── main.py                     FastAPI 装配 + /health /ready + 启动自检
│   ├── api/
│   │   ├── routes.py               POST /api/ask · GET /api/trace/{id} · GET /api/schema
│   │   └── schemas.py              Pydantic 契约模型（AskRequest / AskResponse / TraceStep）
│   ├── core/
│   │   ├── config.py               Settings（LLM / 服务 / 数据 / 检索 四组配置）
│   │   ├── trace.py                Trace 步骤记录与落盘
│   │   └── logging_setup.py        统一日志
│   ├── services/
│   │   ├── agent.py                编排：路由 / 并行 / 证据校验 / 融合
│   │   ├── nl2sql.py               Schema Linking / SQL 生成 / 校验 / 自修复
│   │   ├── rag.py                  语料解析 / 切片 / 检索 / 回退 / 引用
│   │   ├── sql_engine.py           只读执行 + 写操作防护 + 自动 LIMIT
│   │   ├── semantic.py             语义层运行时视图（values / dimension_labels / has_data_scope）
│   │   ├── semantic_layer.py       指标与时间解析
│   │   └── llm.py                  LLM 客户端（OpenAI 兼容）
│   └── frontend/
│       └── streamlit_app.py        会话式前端（表格 / 引用 / 置信度 / 澄清 / 附件）
├── data/
│   ├── db/demo.sqlite              sales 8 行 + employees 5 行
│   ├── docs/                       7 份语料（6×Markdown + 1×PDF）
│   ├── schema_description.json     语义层（唯一事实来源）
│   ├── eval/                       questions.jsonl(30) / report.md / robustness_report.md
│   ├── traces/                     逐请求 Trace（可回放）
│   └── vector_store/               ChromaDB 持久化集合
├── docs/                           contract.md / demo_script.md / tech_spec.md / performance_analysis.md / report_preview.md
├── scripts/
│   ├── init_data.py                一键重建数据层（含评测集防覆盖护栏）
│   ├── run_eval.py                 一键评测 → data/eval/report.md
│   ├── robustness_test.py          鲁棒性专项测试 → data/eval/robustness_report.md
│   ├── bench_perf.py               性能基准（可复现全文性能数字）
│   ├── verify_multimodal.py        多模态占位链路验证
│   └── start_api.bat/.sh, start_ui.bat/.sh, prepare_demo.sh
└── tests/                          36 个测试函数 / 65 项用例
```

## 附录 B 关键常量速查

| 常量 | 值 | 位置 | 含义 |
|---|---|---|---|
| `MAX_REPAIR_ATTEMPTS` | 1 | nl2sql | SQL 出错自修复最大次数 |
| `_JOIN_RULES` | 1 条 | nl2sql | 跨表关联规则 |
| `_TOP_N_NUM` | 一~五 | nl2sql | 中文数字 Top-N |
| `_MOM_WORDS` / `_YOY_WORDS` | 环比 / 同比 | nl2sql | 周期对比触发词（同比未实现） |
| `_GROUP_MARKERS` | 按/各/分/每/排名/排行/对比/top/最高/最低 | nl2sql · semantic | 分组意图标记 |
| `sql_max_rows` | 200 | config | SQL 返回行数上限 |
| `timeout_s` | 5.0 | sql_engine | SQL 执行超时 |
| `_PARAGRAPH_MERGE_MAX` | 300 | rag | 短段合并上限 |
| `_split_long(size)` | 320 | rag | 超长段落切分尺寸 |
| `_EMBEDDING_MODEL` | `BAAI/bge-small-zh-v1.5` | rag | 嵌入模型 |
| `_VECTOR_MIN_SCORE` | 0.5 | rag | 向量分数下限（低于则回退） |
| `_VECTOR_STRONG_SCORE` | 0.65 | rag | 向量强分数（可覆盖关键词拒答） |
| `_KEYWORD_MIN_SCORE` | 0.1 | rag | 关键词分数下限 |
| `_ABSTAIN_ABSENT_RATIO` | 0.4 | rag | 拒答判据①：语料缺失词占比 |
| `_ABSTAIN_MAX_SCORE` | 0.6 | rag | 拒答判据②：最高分上限 |
| `top_k` | 5 | config | 检索返回条数 |
| `_SQL_HIGH_ISSUES` | 4 项 | agent | 高危证据缺失项 |
| `_NUMBERS_MIN_DIGITS` | 2 | agent | 证据校验数字位数下限 |
| `_WEAK_SQL_KEYWORDS` | `{是谁}` | agent | 弱 SQL 关键词 |

## 附录 C 一键命令速查

```powershell
# 数据层重建（评测集已存在时不会覆盖）
python scripts\init_data.py

# 启动后端 / 前端
scripts\start_api.bat                 # 0.0.0.0:8000
scripts\start_ui.bat                  # http://127.0.0.1:8501

# 健康检查
curl.exe http://127.0.0.1:8000/health
curl.exe http://127.0.0.1:8000/ready

# 主评测（30 题）→ data/eval/report.md
.venv\Scripts\python.exe scripts\run_eval.py

# 鲁棒性专项（20 条）→ data/eval/robustness_report.md
.venv\Scripts\python.exe scripts\robustness_test.py

# 性能基准（复现全部性能数字）
.venv\Scripts\python.exe scripts\bench_perf.py

# 多模态占位链路验证
.venv\Scripts\python.exe scripts\verify_multimodal.py http://127.0.0.1:8000

# 自动化测试（需后端在 :8000 才能跑满 65 项）
.venv\Scripts\python.exe -m pytest -q
```

> Windows 中文控制台如出现 `UnicodeEncodeError`，先执行 `$env:PYTHONIOENCODING="utf-8"`。


