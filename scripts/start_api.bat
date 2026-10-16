@echo off
rem 启动后端 API（Windows 双击/命令行均可）
rem
rem 【必须保留下面这行 chcp】本文件是 UTF-8 编码且含中文，而 cmd.exe 默认按 GBK
rem 解析批处理：不切到 65001 时 echo 的中文会乱码。
rem 另外**本文件必须以 CRLF 换行保存** —— 纯 LF 会让 cmd 解析错乱成
rem "xxx 不是内部或外部命令"（已实测，见 .gitattributes 里 `*.bat text eol=crlf`）。
chcp 65001 >nul
setlocal
cd /d "%~dp0.."
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
rem HuggingFace 镜像：fastembed 首次运行需下载 BGE-small-zh-v1.5（约 95MB），
rem 国内直连 hf.co 会失败并静默降级为关键词检索 —— 这里统一走国内镜像。
rem 已有自建镜像/代理时，可在启动前先 set HF_ENDPOINT=你的地址 覆盖。
if "%HF_ENDPOINT%"=="" set HF_ENDPOINT=https://hf-mirror.com

if exist ".venv\Scripts\python.exe" (set "PY=.venv\Scripts\python.exe") else (set "PY=python")
if "%API_PORT%"=="" set API_PORT=8000
if "%API_HOST%"=="" set API_HOST=0.0.0.0

echo ------------------------------------------------------------
echo  后端启动中  http://127.0.0.1:%API_PORT%
echo  接口文档    http://127.0.0.1:%API_PORT%/docs
echo ------------------------------------------------------------
%PY% -m uvicorn app.main:app --host %API_HOST% --port %API_PORT%
endlocal
