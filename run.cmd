@echo off
chcp 65001 >nul
cd /d "%~dp0"

set PIP_ARGS=-i https://pypi.tuna.tsinghua.edu.cn/simple

if not exist ".venv\Scripts\python.exe" (
    echo [初始化] 创建虚拟环境...
    py -3 -m venv .venv 2>nul || python -m venv .venv
    if errorlevel 1 (
        echo [错误] 未找到 Python 3，请先安装 Python 3.9+。
        pause
        exit /b 1
    )
    echo [初始化] 安装依赖（首次较慢）...
    ".venv\Scripts\python.exe" -m pip install -q %PIP_ARGS% -U pip
    ".venv\Scripts\python.exe" -m pip install -q %PIP_ARGS% -r requirements.txt
    echo [初始化] 下载 Chromium...
    ".venv\Scripts\python.exe" -m playwright install chromium
)

if "%~1"=="" (
    ".venv\Scripts\python.exe" -m xcapture run
) else (
    ".venv\Scripts\python.exe" -m xcapture %*
)
pause
