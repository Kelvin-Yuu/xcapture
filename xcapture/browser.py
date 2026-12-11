"""浏览器启动：复用持久化登录态，保持真实 Chrome 指纹。"""

import os
import subprocess
from typing import Optional

CHROME_CANDIDATES = [
    os.path.join(os.environ.get("ProgramFiles", ""), "Google", "Chrome", "Application", "chrome.exe"),
    os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Google", "Chrome", "Application", "chrome.exe"),
    os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
    os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
    os.path.join(os.environ.get("ProgramFiles", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
]


def log(message: str) -> None:
    print(message, flush=True)


def find_browser_executable() -> Optional[str]:
    for path in CHROME_CANDIDATES:
        if path and os.path.isfile(path):
            return path
    return None


def launch_manual_login(cfg):
    """用系统真实 Chrome 打开登录页，完全不经由自动化驱动，避免触发 X 的安全校验。"""
    exe = find_browser_executable()
    if not exe:
        raise RuntimeError("未找到 Chrome 或 Edge，请先安装 Chrome 后重试")

    os.makedirs(cfg.profile_dir, exist_ok=True)
    args = [
        exe,
        "--user-data-dir=" + cfg.profile_dir,
        "--profile-directory=Default",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-mode",
        "--hide-crash-restore-bubble",
    ]
    if cfg.proxy:
        args.append("--proxy-server=" + cfg.proxy)
    args.append("https://x.com/home")
    return subprocess.Popen(args)


def launch_context(playwright, cfg, headless: bool):
    """启动持久化上下文。优先使用本机真实 Chrome，失败则回退内置 Chromium。"""
    os.makedirs(cfg.profile_dir, exist_ok=True)
    common = dict(
        user_data_dir=cfg.profile_dir,
        headless=headless,
        locale=cfg.locale,
        timezone_id=cfg.timezone_id,
        viewport=None,
        service_workers="block",
        ignore_default_args=["--enable-automation"],
        args=["--start-maximized", "--disable-blink-features=AutomationControlled"],
    )
    if cfg.proxy:
        common["proxy"] = {"server": cfg.proxy}
    try:
        return playwright.chromium.launch_persistent_context(channel="chrome", **common)
    except Exception as exc:  # Chrome 未安装或版本不匹配
        log("  [提示] 本机 Chrome 启动失败，回退到 Playwright Chromium: %s" % str(exc).splitlines()[0])
        return playwright.chromium.launch_persistent_context(**common)


def pick_page(context):
    page = context.pages[0] if context.pages else context.new_page()
    page.set_default_timeout(30000)
    return page


def is_logged_in(context) -> bool:
    for cookie in context.cookies():
        if cookie.get("name") == "auth_token" and cookie.get("value"):
            return True
    return False


def ensure_login(context, page) -> None:
    if is_logged_in(context):
        return
    log("")
    log("!! 未检测到 X 登录态。")
    log("!! 请先运行:  run.cmd login")
    log("!! 它会用本机真实 Chrome 打开页面，你登录完关闭窗口即可。")
    log("")
    raise SystemExit(2)
