@echo off
rem 启动后端 API（Windows 双击/命令行均可）
setlocal
cd /d "%~dp0.."
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

if exist ".venv\Scripts\python.exe" (set "PY=.venv\Scripts\python.exe") else (set "PY=python")
if "%API_PORT%"=="" set API_PORT=8000
if "%API_HOST%"=="" set API_HOST=0.0.0.0

echo ------------------------------------------------------------
echo  后端启动中  http://127.0.0.1:%API_PORT%
echo  接口文档    http://127.0.0.1:%API_PORT%/docs
echo ------------------------------------------------------------
%PY% -m uvicorn app.main:app --host %API_HOST% --port %API_PORT%
endlocal
