# 多模态可解释问数/问答智能体

「中国电子杯」ICT 大赛参赛作品。通过自然语言查询数据库与文档知识库，提供答案及可核对的数据、文档来源和执行记录。

## 已实现的功能

- **自然语言问数**：将问题转为只读 SQL，支持当前演示业务的统计、分组、排名和关联查询，展示结果表格与适用的图表。
- **文档问答**：从已配置的 PDF、Markdown 和 TXT 知识库中查找依据，回答问题并展示引用来源。
- **混合查询**：结合数据库结果与文档内容，回答同时涉及数据和知识的问题。
- **澄清交互**：条件不明确时提示补充指标、时间范围或查询维度。
- **过程可追溯**：展示 SQL、使用的表字段、检索片段及工具执行记录。
- **双模式运行**：支持真实模型调用；未配置模型时，可用规则与本地资料完成基础演示。

目前已完成上述主要路径和前后端集成。图片 / PDF 上传入口已接入，上传内容识别仍为占位；文档问答使用已配置的知识库。

## 快速开始

以下以 **Windows PowerShell、Python 3.12** 为例。

### 1. 下载项目并安装依赖

```powershell
git clone https://github.com/xiaoxiaoxu13/ecloud-agent.git
cd ecloud-agent
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install PyMuPDF==1.28.2 chromadb==1.5.9 fastembed==0.8.1
```

### 2. 配置模型

首次运行时，将 `.env.example` 复制为 `.env`：

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

在 `.env` 中填写 `LLM_API_KEY`，按所用服务设置 `LLM_BASE_URL` 和 `LLM_MODEL`。密钥仅保存在本地，不提交到仓库。

不填写密钥也可运行基础演示，页面会显示 MOCK 提示。真实模型模式需保持 `MOCK_LLM=false`。首次文档检索可能需要下载本地检索模型，请预留联网与加载时间。

### 3. 启动后端与前端

在项目根目录打开两个 PowerShell 窗口，分别执行：

```powershell
# 窗口 1：启动后端
.\scripts\start_api.bat
```

```powershell
# 窗口 2：启动前端
.\scripts\start_ui.bat
```

保持两个窗口运行，随后在浏览器打开 **`http://127.0.0.1:8501`**。

仓库已附带演示数据库和知识库，可直接使用。若页面无法连接，先查看启动窗口是否报错。

## 如何使用

在页面输入问题，点击发送，查看答案与对应依据。可用以下问题体验不同功能：

- 问数：**查询2024年1月的销售额**
- 文档问答：**差旅费报销上限是多少？**
- 混合查询：**查询张伟的销售额，并总结他的成功方法论**
- 澄清：**销售额是多少**

需要澄清时，在页面补充时间或维度后提交。需要核对答案时，查看结果表格、生成的 SQL、引用来源及执行步骤。

### 使用自己的文档

将含可提取文字的 PDF、Markdown 或 TXT 文件放入 `data/docs/`。新增、修改或删除文档后，先在后端窗口按 `Ctrl+C` 停止服务，在项目根目录执行以下命令重建索引，再运行 `.\scripts\start_api.bat` 启动后端：

```powershell
.\.venv\Scripts\python.exe -c "from app.services.rag import _build_pdf_index; print(_build_pdf_index())"
```

## 接口使用

启动后端后，`http://127.0.0.1:8000/docs` 提供交互式接口文档，主入口为 `POST /api/ask`；`http://127.0.0.1:8000/health` 可查看服务与模型配置状态。
