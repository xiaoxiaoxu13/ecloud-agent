@echo off
rem 启动 Streamlit 前端（Windows 双击/命令行均可）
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

if exist ".venv\Scripts\python.exe" (set "PY=.venv\Scripts\python.exe") else (set "PY=python")
if "%UI_PORT%"=="" set UI_PORT=8501
if "%API_BASE%"=="" set API_BASE=http://127.0.0.1:8000

echo ------------------------------------------------------------
echo  前端启动中  http://127.0.0.1:%UI_PORT%
echo  后端地址    %API_BASE%
echo ------------------------------------------------------------
%PY% -m streamlit run app\frontend\streamlit_app.py --server.port %UI_PORT% --server.headless true
endlocal
