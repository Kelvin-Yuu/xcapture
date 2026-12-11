@echo off
chcp 65001 >nul
cd /d "%~dp0"

set PIP_ARGS=-i https://pypi.tuna.tsinghua.edu.cn/simple

rem 首次运行时准备好虚拟环境与 Chromium（这一步需要命令行窗口显示进度）
if not exist ".venv\Scripts\pythonw.exe" (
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

rem 用 pythonw 启动桌面窗口：不开命令行窗口，只有「登录 X」时才弹出浏览器
start "" ".venv\Scripts\pythonw.exe" -m xcapture app
