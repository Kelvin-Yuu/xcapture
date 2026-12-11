# 统一入口（Windows 下需要 make，例如: winget install GnuWin32.Make）
# 打包逻辑在 build.ps1 里，这里只做包装，避免 make 默认 shell 与 cmd 的差异

PY ?= .venv\Scripts\python.exe
EXE ?= XCapture.exe
PS ?= powershell -NoProfile -ExecutionPolicy Bypass -File

.DEFAULT_GOAL := help

.PHONY: help deps build clean app login run release

help:
	@echo make deps                        安装依赖（含 PyInstaller）
	@echo make build                       打包 exe 到 $(EXE)
	@echo make clean                       清理 build\ dist\ *.spec
	@echo make app                         启动图形界面
	@echo make login                       打开真实浏览器登录 X
	@echo make run                         命令行抓取
	@echo make release VERSION=v1.0.1      打包并上传 GitHub Release（需要 GITHUB_TOKEN）

deps:
	$(PY) -m pip install -r requirements-dev.txt

build:
	$(PS) build.ps1

clean:
	$(PS) build.ps1 -Clean

app:
	$(PY) -m xcapture app

login:
	$(PY) -m xcapture login

run:
	$(PY) -m xcapture run

release: build
	$(PY) release.py $(VERSION)
