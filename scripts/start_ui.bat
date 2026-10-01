@echo off
rem 启动 Streamlit 前端（Windows 双击/命令行均可）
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
