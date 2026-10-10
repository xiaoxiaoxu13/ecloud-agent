# 接口契约 v1（冻结版）

> 维护人：A（队长）。**B/C 不要直接改本文件**；需要新增字段先在群里说，由 A 改 `app/api/schemas.py` 并通知后再动手。
> 对应代码：`app/api/schemas.py`（契约模型）、`tests/test_contract.py`（自动校验）。
> 每天提交前必须跑通：`python -m pytest tests/test_contract.py -v`

---

## 0. 一句话原则

**各自在文件内部随便实现，只要 `query()` 返回的字典字段名/类型对得上，Agent、API、前端一行都不用改。**

做不到的两种典型后果（都真实发生过）：

1. 字段名不一致 → 数据被 Pydantic 静默丢弃 → 你写的东西在页面上看不见，还以为是自己没实现。
2. 抛异常给上层 → 整个回答变成"系统异常"页 → 你的功能白做，演示还会当场黑屏。

---

## 1. 文件边界（违反会导致合并冲突）

| 谁 | 只能改 | 禁止改 |
|---|---|---|
| **B** | `app/services/nl2sql.py`（或拆成 `app/services/nl2sql/**`）、`app/prompts/nl2sql_*.txt`、`data/db/*`、`tests/test_nl2sql.py` | `agent.py`、`routes.py`、`schemas.py`、`main.py`、`frontend/` |
| **C** | `app/services/rag.py`（或拆成 `app/services/rag/**`）、`app/prompts/rag_*.txt`、`data/docs/*`、`data/vector_store/*`、`tests/test_rag.py` | 同上 |
| **A** | 其余全部（契约、编排、前端、评测、数据种子） | — |

拆子包时，必须在 `__init__.py` 里继续导出 `query`，保证 `from app.services.nl2sql import query` 可用。

---

## 2. 函数签名（保持现有形状，只加"带默认值的"可选参数）

```python
# app/services/nl2sql.py   —— B 的地盘
async def query(
    question: str,
    trace,                                  # app.core.trace.Trace 实例
    *,
    session_id: str = "default",
    history: list[dict] | None = None,
    top_k: int = 5,                          # B 可忽略，仅保持签名兼容
) -> dict: ...

# app/services/rag.py      —— C 的地盘
async def query(
    question: str,
    trace,
    *,
    session_id: str = "default",
    history: list[dict] | None = None,
    top_k: int = 5,
) -> dict: ...
```

### 三条铁律

1. **绝不抛异常给上层**：任何失败都用返回值里的 `error` 字段表达（`error=None` 表示成功）。
   内部可以 try/except，可以用 `logger.exception(...)`，但不能 `raise` 出去。
2. **返回值必须 JSON 可序列化**：禁止 `datetime`、`Decimal`、`numpy`、`pandas.DataFrame`、自定义对象。
   日期转 ISO 字符串，数字转 `int/float`，表格转 `list[dict]` 或 `{columns, rows}`。
3. **不许 `print`**：要留痕就用 `trace.step(...)`，要记日志用 `app.core.logging_setup.get_logger(__name__)`。
   （Windows 控制台是 gbk，print emoji 会直接 `UnicodeEncodeError` 把脚本搞崩。）

---

## 3. 返回字段契约

### 3.1 B（NL2SQL）

| 字段 | 类型 | 必填 | 说明 / 示例 |
|---|---|---|---|
| `answer` | `str` | ✅ | 自然语言答案（含具体数字），如 `"销售额（按地区）：华东 3,680,000、华北 3,520,000…"` |
| `sql` | `str \| None` | ✅ | 最终执行的 SQL，**要展示给评委看**：格式化 + 可读别名 |
| `sql_result` | `object \| None` | ✅ | 见下方结构；也接受 `list[dict]`（会自动转 columns/rows） |
| `schema_used` | `list[object]` | ✅ | `[{"table":"sales","columns":["amount","region"],"reason":"问句命中指标「销售额」"}]` |
| `rewritten_question` | `str` | ✅ | 改写后的规范问句，如 `"指标=销售额；维度=地区；表=sales"` |
| `confidence` | `float` | ✅ | 0~1，对本次生成的把握 |
| `need_clarification` | `bool` | ✅ | 需要用户补充口径时置 `true`（会触发 `clarify` 路由） |
| `clarification_question` | `str \| None` | ✅ | 澄清话术，如 `"请问要查询哪个指标？"` |
| `error` | `str \| None` | ✅ | 失败原因；成功必须是 `None` |
| 扩展字段 | `Any` | ➖ | 想加 `candidate_sqls`/`validation` 等，**先跟 A 说**，A 会加进 `AskResponse` |

`sql_result` 推荐形态：

```json
{"columns": ["地区", "销售额"], "rows": [["华东", 3680000.0], ["华北", 3520000.0]],
 "row_count": 2, "truncated": false, "execution_ms": 12, "error": null}
```

> 执行 SQL 请直接用 `app/services/sql_engine.execute(sql)`：
> 它已内建**只读校验**（拒绝 INSERT/UPDATE/DELETE/DROP…）、**自动 LIMIT**、**耗时统计**，
> 并返回上面这个结构。你自己写 sqlite3 连接容易忘掉安全与限流。
>
> **指标口径请从 `app/services/semantic.py` 读**（`load()` 返回表/列/同义词/枚举/`business_metrics`）：
> 例如「销售冠军」的口径是"只统计 `status='已完成'` 的订单"，
> 不加这个过滤条件会算出**李娜**（3,680,000）而不是正确答案**张伟**（3,520,000）——
> 因为 2024-04 有两笔「进行中」订单。口径写在语义层的 `default_where` 里，别硬编码。

### 3.2 C（RAG）

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `answer` | `str` | ✅ | 基于片段生成，**必须带引用编号**，如 `"报销上限为 5000 元[1]"` |
| `retrieved_docs` | `list[object]` | ✅ | 见下方结构，**按最终排序**，长度 ≤ `top_k`；查不到就返回 `[]`（不要报错） |
| `citations` | `list[object]` | ✅ | `[{"id":1,"doc_id":"...","title":"...","page":3,"quote":"原文片段"}]` |
| `retrieval` | `object` | ✅ | `{"query_rewritten":"...","mode":"vector","top_k":5,"rerank_model":"...","took_ms":320}` |
| `confidence` | `float` | ✅ | 0~1 |
| `need_clarification` | `bool` | ✅ | 同 B |
| `clarification_question` | `str \| None` | ✅ | 同 B |
| `error` | `str \| None` | ✅ | 同 B |

`retrieved_docs` 每一项（**字段名固定，前端已按这些 key 渲染**）：

```json
{"doc_id": "差旅费报销制度", "chunk_id": "差旅费报销制度#2-0",
 "title": "报销标准", "source": "差旅费报销制度.md", "page": 3,
 "score": 0.71, "rerank_score": null,
 "content": "……单次差旅费报销总额上限为 5000 元……",
 "highlight": ["单次差旅费报销总额上限为 5000 元。"]}
```

- `content` 必填且非空（**空正文的片段会被 A 的转换层丢弃**，UI 上只会显示空白，不如不要）
- `score` 归一化到 0~1（当前基线用 **IDF 加权的覆盖率**，不是简单的命中词数 —— 后者会被
  "公司/年/月"这类常见词稀释，导致"知识库里没有的问题"也能蒙混过关）
- `page` 无页码给 `null`；`source` 给相对路径
- **查不到就返回 `[]` + 明确的"未找到"话术**，不要拿低相关片段硬凑：
  当前基线有两道拒答判据（分数下限 `settings.rag_min_score` + 关键信息词是否在语料中出现），
  见 `app/services/rag.py::_key_token_supported`。这条对应评测集第 15 题。

---

## 4. `trace.step` 工具名表（统一命名，不许自创）

| 阶段 | tool 名 | 谁开 |
|---|---|---|
| 收题 | `receive` | A |
| 意图路由 | `intent` | A |
| 表/字段链接 | `schema_linking` | B |
| SQL 生成 | `nl2sql_generate` | B |
| SQL 校验 | `sql_validate` | B |
| SQL 执行 | `sql_execute` | B |
| SQL 自修复 | `sql_repair` | B |
| 查询改写 | `rag_rewrite` | C |
| 召回 | `rag_retrieve` | C |
| 重排 | `rag_rerank` | C |
| 生成 | `rag_generate` | C |
| 多模态解析 | `mm_parse` | C（有图/表时） |
| 融合 | `fusion` | A |

用法（**必须用 `with`**）：

```python
with trace.step("nl2sql_generate", {"question": question, "schema": table_names}) as s:
    sql = await _generate(...)
    s["output"] = {"sql": sql, "model": settings.llm_model, "attempt": 1}
```

> `output` 里尽量放**能上评委屏幕的东西**：第几版 SQL、命中的表字段、召回分数、重排前后对比。
> 我们赛题叫"可解释"，这条 trace 就是打分依据。

---

## 5. 自测（交代码前必须自己跑）

```bash
# 1) 契约测试（最重要，红 = 你的返回值漂移了）
python -m pytest tests/test_contract.py -v

# 2) 直接调自己的模块看返回
python -c "import asyncio,json;from app.core.trace import Trace;from app.services.nl2sql import query;t=Trace();print(json.dumps(asyncio.run(query('2024年1月销售额是多少',t)),ensure_ascii=False,default=str))"
# C 换成 app.services.rag

# 3) 全链路（需后端已启动）
python -m pytest -q
```

---

## 6. 开发节奏（Day2 起）

- **09:30 前**：先按契约返回 **mock 数据**（字段齐、类型对、`error=None`），让前端立刻能全链路渲染；
  然后再慢慢填真实现 —— **"契约先行、mock 优先"是这周最重要的开发纪律**。
- **18:00 前**：push 到自己分支（`feat/nl2sql`、`feat/rag`），附 `pytest` 通过记录 + 一条真实问题的手工验证
  （问句 / SQL 或召回片段 / 结果 / 耗时）。
- **随时**：卡在依赖安装或模型下载立刻喊 A，别自己耗到晚上。

---

## 7. 当前基线说明（别被它误导）

`app/services/nl2sql.py` 与 `rag.py` 现在是 **A 写的契约完整基线**：
- NL2SQL：规则版 Schema Linking + 模板 SQL + 真实执行 `data/db/demo.sqlite`（真数据，不是假数据）
- RAG：读 `data/docs/*.md` 切块 + 关键词打分（jieba 可用则用）+ 引用溯源

它们的作用是：① 让 Day1 全链路能真跑；② 用代码演示"返回值必须长什么样"。
B/C 替换内部实现时，**保持返回值形状不变**即可。
