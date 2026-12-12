"""本地桌面图形界面（Tkinter + ttkbootstrap）。

窗口内完成全部操作：编辑名单与时间、开始抓取、整理媒体、看进度和日志。
只有「登录 X」会启动系统真实浏览器窗口，其余时间不出现任何网页。
"""

import json
import math
import os
import queue
import re
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox
from types import SimpleNamespace

import ttkbootstrap as tb

from . import cli
from .clean import clean_cache
from .config import Config, _clean_tags, clean_handle
from .defaults import ensure_config

FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:
    # 打包后，配置、登录态、输出都放在 exe 旁边
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CONFIG_PATH = os.path.join(BASE_DIR, "config.yaml")
USERS_PATH = os.path.join(BASE_DIR, ".state", "users.txt")
LEGACY_USERS_PATH = os.path.join(BASE_DIR, "x_ids.txt")
UI_STATE_PATH = os.path.join(BASE_DIR, ".state", "ui.json")

_JOB_RE = re.compile(r"^==== \[(\d+)/(\d+)\] @(.+?) ====$")
_PROFILE_LABELS = {"conservative": "保守", "balanced": "均衡", "aggressive": "激进"}
_QUALITY_LABELS = {"orig": "原图最高画质", "large": "large（较小）"}
_VIDEO_LABELS = {"max_mp4": "最高码率 MP4", "hls_remux": "HLS 最高档（需 ffmpeg）",
                 "skip": "只记链接不下载"}

_LIGHT_THEME = "flatly"
_DARK_THEME = "darkly"

# 深色主题下这些控件默认几乎看不到边框，统一补一圈
_DARK_BORDER = "#4b5d73"
_DARK_BORDER_STYLES = (
    "TEntry", "TCombobox", "TSpinbox",
    "primary.TButton", "secondary.TButton", "success.TButton",
    "info.TButton", "warning.TButton", "danger.TButton",
    "primary.Outline.TButton", "secondary.Outline.TButton",
    "success.Outline.TButton", "info.Outline.TButton",
    "warning.Outline.TButton", "danger.Outline.TButton",
)


# ---------------------------------------------------------------- 配置读写

def _format_scalar(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return "[%s]" % ", ".join(_format_scalar(item) for item in value)
    if isinstance(value, (int, float)):
        return str(value)
    return '"%s"' % str(value).replace("\\", "\\\\").replace('"', '\\"')


def _set_scalar(text: str, section: str, key: str, value) -> str:
    """只替换目标行的值，保留配置文件里的注释与排版。"""
    rendered = _format_scalar(value)
    lines = text.splitlines()
    key_re = re.compile(
        r"^(?P<indent>\s*)%s\s*:\s*(?P<value>[^#]*?)\s*(?P<comment>#.*)?$" % re.escape(key)
    )
    start, end = 0, len(lines)

    if section:
        header = re.compile(r"^%s\s*:" % re.escape(section))
        for index, line in enumerate(lines):
            if header.match(line):
                start = index + 1
                end = len(lines)
                for follow in range(start, len(lines)):
                    candidate = lines[follow]
                    if candidate.strip() and not candidate[0].isspace() and not candidate.startswith("#"):
                        end = follow
                        break
                break
        else:
            lines.extend(["", "%s:" % section])
            start = end = len(lines)

    for index in range(start, end):
        match = key_re.match(lines[index])
        if not match:
            continue
        if section and not lines[index][:1].isspace():
            continue
        comment = match.group("comment") or ""
        line = "%s%s: %s" % (match.group("indent"), key, rendered)
        if comment:
            line += "  " + comment
        lines[index] = line
        return "\n".join(lines) + "\n"

    lines.insert(end, ("  " if section else "") + "%s: %s" % (key, rendered))
    return "\n".join(lines) + "\n"


def load_settings() -> dict:
    cfg = Config.load(CONFIG_PATH, require_users=False)
    users = ""
    # 名单存在 .state/users.txt；老版本留在 x_ids.txt 的内容首次自动带过来
    users_path = USERS_PATH if os.path.exists(USERS_PATH) else LEGACY_USERS_PATH
    if os.path.exists(users_path):
        with open(users_path, "r", encoding="utf-8-sig") as fh:
            users = fh.read()
    return {
        "users": users,
        "since": cfg.since.strftime("%Y-%m-%d"),
        "until": cfg.until.strftime("%Y-%m-%d"),
        "include_replies": cfg.include_replies,
        "include_retweets": cfg.include_retweets,
        "hashtags": "\n".join("#" + tag for tag in cfg.filter_hashtags),
        "filter_mode": cfg.filter_mode,
        "media_download": cfg.media_download,
        "image_quality": cfg.media_image_quality,
        "video": cfg.media_video,
        "skip_done": cfg.skip_done,
        "safety_profile": cfg.safety_profile,
        "proxy": cfg.proxy,
        "headful": cfg.headful,
        "output_dir": cfg.output_dir,
    }


def save_settings(data: dict) -> int:
    """写回 config.yaml 与 .state/users.txt，返回保存的用户数。"""
    handles = []
    seen = set()
    for raw in (data.get("users") or "").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        handle = clean_handle(line)
        if handle and handle.lower() not in seen:
            seen.add(handle.lower())
            handles.append(handle)

    text = ""
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            text = fh.read()

    updates = []
    if data.get("since"):
        updates.append((None, "since", data["since"]))
    if data.get("until"):
        updates.append((None, "until", data["until"]))
    updates += [
        (None, "include_replies", bool(data.get("include_replies"))),
        (None, "include_retweets", bool(data.get("include_retweets"))),
        ("filter", "hashtags", _clean_tags(data.get("hashtags"))),
        ("filter", "mode", "all" if data.get("filter_mode") == "all" else "any"),
        ("media", "download", bool(data.get("media_download"))),
        ("media", "image_quality", str(data.get("image_quality") or "orig")),
        ("media", "video", str(data.get("video") or "max_mp4")),
        ("scroll", "skip_done", bool(data.get("skip_done"))),
        ("safety", "profile", str(data.get("safety_profile") or "balanced")),
        (None, "proxy", str(data.get("proxy") or "")),
        (None, "headful", bool(data.get("headful"))),
    ]
    for section, key, value in updates:
        text = _set_scalar(text, section, key, value)

    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    try:
        Config.load(tmp, require_users=False)  # 日期等写错时在这里报错，不落盘
    except Exception:
        os.remove(tmp)
        raise
    os.replace(tmp, CONFIG_PATH)

    os.makedirs(os.path.dirname(USERS_PATH), exist_ok=True)
    with open(USERS_PATH, "w", encoding="utf-8") as fh:
        fh.write("\n".join("@" + handle for handle in handles))
        if handles:
            fh.write("\n")
    return len(handles)


def _ensure_defaults() -> None:
    """配置文件不存在时按内置默认模板生成（仓库里不提交个人配置）。"""
    try:
        ensure_config(CONFIG_PATH)
    except Exception:
        pass


def _chromium_ready() -> bool:
    base = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if not base:
        base = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "ms-playwright")
    return os.path.isdir(base) and any(name.startswith("chromium") for name in os.listdir(base))


def _theme_icon(kind: str, color: str, size: int = 18):
    """画一个小太阳/月亮图标，避免依赖字体里的 emoji。"""
    from PIL import Image, ImageDraw, ImageTk

    scale = 4
    px = size * scale
    img = Image.new("RGBA", (px, px), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    mid = px / 2.0

    if kind == "sun":
        radius = px * 0.20
        draw.ellipse([mid - radius, mid - radius, mid + radius, mid + radius], fill=color)
        width = max(2, int(px * 0.06))
        for step in range(8):
            angle = step * math.pi / 4
            x1 = mid + px * 0.32 * math.cos(angle)
            y1 = mid + px * 0.32 * math.sin(angle)
            x2 = mid + px * 0.46 * math.cos(angle)
            y2 = mid + px * 0.46 * math.sin(angle)
            draw.line([x1, y1, x2, y2], fill=color, width=width)
    else:
        radius = px * 0.40
        draw.ellipse([mid - radius, mid - radius, mid + radius, mid + radius], fill=color)
        cut = px * 0.34
        cx, cy = mid + px * 0.24, mid - px * 0.16
        draw.ellipse([cx - cut, cy - cut, cx + cut, cy + cut], fill=(0, 0, 0, 0))

    return ImageTk.PhotoImage(img.resize((size, size), Image.LANCZOS))


def _printwindow_grab(hwnd: int):
    """用 PrintWindow 抓取窗口自身的画面，即使被别的窗口挡住也不会抓错。

    返回 (PIL.Image, x, y)，坐标为窗口左上角；失败返回 None。
    """
    if os.name != "nt" or not hwnd:
        return None
    try:
        import ctypes
        from ctypes import wintypes
        from PIL import Image
    except Exception:
        return None

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetDC.restype = wintypes.HDC
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    user32.PrintWindow.restype = wintypes.BOOL
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT,
                                wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p,
                                wintypes.UINT]
    gdi32.GetDIBits.restype = ctypes.c_int
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]

    class _BitmapInfoHeader(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    root_hwnd = user32.GetAncestor(hwnd, 2)  # GA_ROOT：拿到带标题栏的顶层窗口
    if not root_hwnd:
        return None
    rect = wintypes.RECT()
    if not user32.GetWindowRect(root_hwnd, ctypes.byref(rect)):
        return None
    width = rect.right - rect.left
    height = rect.bottom - rect.top
    if width <= 1 or height <= 1:
        return None

    hdc_screen = user32.GetDC(None)
    if not hdc_screen:
        return None
    hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
    hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, width, height)
    try:
        if not hdc_mem or not hbmp:
            return None
        previous = gdi32.SelectObject(hdc_mem, hbmp)
        # 2 = PW_RENDERFULLCONTENT，交给 DWM 渲染，Tk 窗口也能抓到
        painted = user32.PrintWindow(root_hwnd, hdc_mem, 2)
        gdi32.SelectObject(hdc_mem, previous)
        if not painted:
            return None

        header = _BitmapInfoHeader()
        header.biSize = ctypes.sizeof(_BitmapInfoHeader)
        header.biWidth = width
        header.biHeight = -height  # 负值表示自上而下
        header.biPlanes = 1
        header.biBitCount = 32
        header.biCompression = 0

        buffer = ctypes.create_string_buffer(width * height * 4)
        if not gdi32.GetDIBits(hdc_mem, hbmp, 0, height, buffer,
                               ctypes.byref(header), 0):
            return None
        image = Image.frombuffer("RGB", (width, height), buffer,
                                 "raw", "BGRX", 0, 1).copy()
        return image, rect.left, rect.top
    except Exception:
        return None
    finally:
        if hbmp:
            gdi32.DeleteObject(hbmp)
        if hdc_mem:
            gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(None, hdc_screen)


_WM_DROPFILES = 0x0233
_GWLP_WNDPROC = -4
_DROP_HOOKS = {}  # hwnd -> (wndproc 引用, 旧窗口过程, 回调)，防止回调被回收


def enable_file_drop(hwnd: int, sink: list) -> bool:
    """让窗口能接收「把文件拖进来」：结果 (paths, x, y) 追加到 sink 里。

    注意：这里只在窗口过程里做纯 Python 的入队，不碰 Tk——在 Tcl 事件循环
    内部回调 Tk 会破坏 Tcl/GIL 状态，界面那边用 after 轮询取走。
    """
    if os.name != "nt" or not hwnd:
        return False
    try:
        import ctypes
        from ctypes import WINFUNCTYPE, wintypes
    except Exception:
        return False

    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32
    set_long = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
    get_long = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
    set_long.restype = ctypes.c_ssize_t
    set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    get_long.restype = ctypes.c_ssize_t
    get_long.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.CallWindowProcW.restype = ctypes.c_ssize_t
    user32.CallWindowProcW.argtypes = [ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                                       wintypes.WPARAM, wintypes.LPARAM]
    shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
    user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    shell32.DragQueryFileW.restype = wintypes.UINT
    shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT,
                                       wintypes.LPWSTR, wintypes.UINT]
    shell32.DragQueryPoint.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.POINT)]
    shell32.DragFinish.argtypes = [wintypes.HANDLE]
    wndproc_type = WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                               wintypes.WPARAM, wintypes.LPARAM)

    target = user32.GetAncestor(hwnd, 2) or hwnd  # GA_ROOT：带标题栏的顶层窗口
    old_proc = get_long(target, _GWLP_WNDPROC)

    def handler(h, msg, wparam, lparam):
        if msg != _WM_DROPFILES:
            return user32.CallWindowProcW(old_proc, h, msg, wparam, lparam)
        paths = []
        x = y = 0
        try:
            count = shell32.DragQueryFileW(wparam, 0xFFFFFFFF, None, 0)
            for index in range(count):
                length = shell32.DragQueryFileW(wparam, index, None, 0)
                buffer = ctypes.create_unicode_buffer(length + 1)
                shell32.DragQueryFileW(wparam, index, buffer, length + 1)
                paths.append(buffer.value)
            point = wintypes.POINT()
            if shell32.DragQueryPoint(wparam, ctypes.byref(point)):
                user32.ClientToScreen(h, ctypes.byref(point))
            else:
                user32.GetCursorPos(ctypes.byref(point))
            x, y = point.x, point.y
        except Exception:
            pass
        try:
            shell32.DragFinish(wparam)
        except Exception:
            pass
        if paths:
            try:
                sink.append((paths, x, y))
            except Exception:
                pass
        return 0

    proc = wndproc_type(handler)
    try:
        set_long(target, _GWLP_WNDPROC, ctypes.cast(proc, ctypes.c_void_p).value)
        shell32.DragAcceptFiles(target, True)
    except Exception:
        return False
    _DROP_HOOKS[target] = (proc, old_proc, sink)
    return True


def _load_dark_pref() -> bool:
    try:
        with open(UI_STATE_PATH, "r", encoding="utf-8-sig") as fh:
            return bool(json.load(fh).get("dark"))
    except Exception:
        return False


def _save_dark_pref(dark: bool) -> None:
    try:
        os.makedirs(os.path.dirname(UI_STATE_PATH), exist_ok=True)
        with open(UI_STATE_PATH, "w", encoding="utf-8") as fh:
            json.dump({"dark": dark}, fh)
    except Exception:
        pass


# ---------------------------------------------------------------- 界面

class App:
    def __init__(self, root: tb.Window):
        self.root = root
        self.queue: "queue.Queue" = queue.Queue()
        self.running = False
        self._log_auto = True
        self._fade_top = None
        self._switching = False
        self._dark = _load_dark_pref()

        root.title("X 推文抓取")
        root.option_add("*Font", ("Microsoft YaHei UI", 9))
        if self._dark:
            root.style.theme_use(_DARK_THEME)

        self._build()
        self._ensure_files()
        self._load_form()
        self._apply_text_theme()
        self._enable_drop()

        cli.set_log_sink(self.queue.put)
        root.after(120, self._drain)
        root.protocol("WM_DELETE_WINDOW", self._on_close)

        self._log("程序目录: %s" % BASE_DIR)
        self._log("配置文件: %s" % CONFIG_PATH)
        self._log("用户名单: %s" % USERS_PATH)
        self._log("")
        if not _chromium_ready():
            self._log("[警告] 没检测到 Chromium 组件，抓取会失败。")
            self._log("        请先在命令行运行一次:  playwright install chromium")
        self._log("准备就绪：填好名单与日期后点「开始抓取」。")

    # ---------------- 布局 ----------------

    def _build(self) -> None:
        header = tb.Frame(self.root, padding=(24, 14, 24, 8))
        header.pack(fill="x")
        tb.Label(header, text="X 推文抓取",
                 font=("Microsoft YaHei UI", 19, "bold")).pack(side="left")
        tb.Label(header, text="最高画质 · 增量抓取 · 本地运行",
                 bootstyle="secondary").pack(side="left", padx=(16, 0), pady=(6, 0))

        self._icons = {}
        self.theme_btn = tb.Button(header, image=self._theme_image(), padding=(8, 4),
                                   bootstyle="secondary-outline",
                                   command=self._toggle_theme)
        self.theme_btn.pack(side="right")
        try:
            from ttkbootstrap.widgets import ToolTip
            ToolTip(self.theme_btn, text="切换深色 / 浅色模式", delay=400)
        except Exception:
            pass
        self.status_var = tk.StringVar(value="就绪")
        self.status_label = tb.Label(header, textvariable=self.status_var,
                                     bootstyle="secondary")
        self.status_label.pack(side="right", padx=(0, 14), pady=(2, 0))

        tb.Separator(self.root).pack(fill="x", padx=24)

        body = tb.Frame(self.root, padding=(24, 12, 24, 10))
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=0)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        self._build_form(body)
        self._build_run(body)

        tb.Label(self.root,
                 text="提示：首次使用请先点「登录 X」，在打开的浏览器里用专用小号登录一次并关闭窗口。",
                 bootstyle="secondary").pack(fill="x", padx=26, pady=(0, 10))

    def _build_form(self, parent) -> None:
        frame = tb.Labelframe(parent, text="抓取设置", padding=(18, 14))
        frame.grid(row=0, column=0, sticky="nsw", padx=(0, 16))
        frame.columnconfigure(0, weight=1)

        tb.Label(frame, text="用户名单（一行一个，@名字 / 主页链接，可拖入 txt）",
                 bootstyle="secondary").grid(row=0, column=0, sticky="w")
        users_wrap = tb.Frame(frame)
        users_wrap.grid(row=1, column=0, sticky="ew", pady=(6, 4))
        users_wrap.columnconfigure(0, weight=1)
        self.users_text = tk.Text(users_wrap, width=44, height=6, wrap="none",
                                  font=("Consolas", 9), relief="flat",
                                  highlightthickness=1, padx=8, pady=6, undo=True)
        self.users_text.grid(row=0, column=0, sticky="nsew")
        users_bar = tb.Scrollbar(users_wrap, orient="vertical", bootstyle="round",
                                 command=self.users_text.yview)
        users_bar.grid(row=0, column=1, sticky="ns")
        self.users_text.configure(yscrollcommand=users_bar.set)
        self.users_text.bind("<KeyRelease>", lambda _event: self._update_user_count())
        self.user_count = tb.Label(frame, text="0 个用户", bootstyle="secondary")
        self.user_count.grid(row=2, column=0, sticky="w")

        dates = tb.Frame(frame)
        dates.grid(row=3, column=0, sticky="ew", pady=(12, 0))
        dates.columnconfigure(1, weight=1)
        dates.columnconfigure(3, weight=1)
        tb.Label(dates, text="起始日期").grid(row=0, column=0, sticky="w")
        self.since_var = tk.StringVar()
        tb.Entry(dates, textvariable=self.since_var).grid(row=0, column=1, sticky="ew", padx=(8, 14))
        tb.Label(dates, text="结束日期").grid(row=0, column=2, sticky="w")
        self.until_var = tk.StringVar()
        tb.Entry(dates, textvariable=self.until_var).grid(row=0, column=3, sticky="ew", padx=(8, 0))

        self.replies_var = tk.BooleanVar()
        self.retweets_var = tk.BooleanVar()
        checks = tb.Frame(frame)
        checks.grid(row=4, column=0, sticky="w", pady=(12, 0))
        tb.Checkbutton(checks, text="包含回复", variable=self.replies_var,
                       bootstyle="round-toggle").pack(side="left")
        tb.Checkbutton(checks, text="包含转推", variable=self.retweets_var,
                       bootstyle="round-toggle").pack(side="left", padx=(18, 0))

        tags_head = tb.Frame(frame)
        tags_head.grid(row=5, column=0, sticky="ew", pady=(14, 0))
        tags_head.columnconfigure(0, weight=1)
        tb.Label(tags_head, text="话题标签（一行一个，可拖入 txt；留空则不过滤）",
                 bootstyle="secondary").grid(row=0, column=0, sticky="w")
        self.filter_mode = tb.Combobox(tags_head, state="readonly", width=9,
                                       values=["任意一个", "全部包含"])
        self.filter_mode.grid(row=0, column=1, sticky="e")

        tags_wrap = tb.Frame(frame)
        tags_wrap.grid(row=6, column=0, sticky="ew", pady=(6, 0))
        tags_wrap.columnconfigure(0, weight=1)
        self.hashtags_text = tk.Text(tags_wrap, width=44, height=3, wrap="none",
                                     font=("Consolas", 9), relief="flat",
                                     highlightthickness=1, padx=8, pady=6, undo=True)
        self.hashtags_text.grid(row=0, column=0, sticky="nsew")
        tags_bar = tb.Scrollbar(tags_wrap, orient="vertical", bootstyle="round",
                                command=self.hashtags_text.yview)
        tags_bar.grid(row=0, column=1, sticky="ns")
        self.hashtags_text.configure(yscrollcommand=tags_bar.set)
        tb.Label(frame, text="命中任一标签即可；「全部包含」需全部出现（不区分大小写）",
                 bootstyle="secondary", wraplength=430,
                 justify="left").grid(row=7, column=0, sticky="w", pady=(4, 0))

        media = tb.Frame(frame)
        media.grid(row=8, column=0, sticky="ew", pady=(16, 0))
        media.columnconfigure(1, weight=1)
        media.columnconfigure(3, weight=1)
        tb.Label(media, text="图片").grid(row=0, column=0, sticky="w")
        self.quality = tb.Combobox(media, state="readonly",
                                   values=[_QUALITY_LABELS["orig"], _QUALITY_LABELS["large"]])
        self.quality.grid(row=0, column=1, sticky="ew", padx=(8, 14))
        tb.Label(media, text="视频").grid(row=0, column=2, sticky="w")
        self.video = tb.Combobox(media, state="readonly",
                                 values=[_VIDEO_LABELS["max_mp4"], _VIDEO_LABELS["hls_remux"],
                                         _VIDEO_LABELS["skip"]])
        self.video.grid(row=0, column=3, sticky="ew", padx=(8, 0))

        self.download_var = tk.BooleanVar()
        self.skip_done_var = tk.BooleanVar()
        self.headful_var = tk.BooleanVar()
        options = tb.Frame(frame)
        options.grid(row=9, column=0, sticky="w", pady=(16, 0))
        tb.Checkbutton(options, text="下载媒体", variable=self.download_var,
                       bootstyle="round-toggle").pack(side="left")
        tb.Checkbutton(options, text="跳过已完成用户", variable=self.skip_done_var,
                       bootstyle="round-toggle").pack(side="left", padx=(18, 0))
        tb.Checkbutton(options, text="显示浏览器窗口", variable=self.headful_var,
                       bootstyle="round-toggle").pack(side="left", padx=(18, 0))

        safety = tb.Frame(frame)
        safety.grid(row=10, column=0, sticky="ew", pady=(16, 0))
        safety.columnconfigure(3, weight=1)
        tb.Label(safety, text="安全档位").grid(row=0, column=0, sticky="w")
        self.profile = tb.Combobox(safety, state="readonly", width=8,
                                   values=[_PROFILE_LABELS["conservative"],
                                           _PROFILE_LABELS["balanced"],
                                           _PROFILE_LABELS["aggressive"]])
        self.profile.grid(row=0, column=1, sticky="w", padx=(8, 14))
        tb.Label(safety, text="代理").grid(row=0, column=2, sticky="w")
        self.proxy_var = tk.StringVar()
        tb.Entry(safety, textvariable=self.proxy_var).grid(row=0, column=3, sticky="ew", padx=(8, 0))

        self.save_btn = tb.Button(frame, text="保存配置", bootstyle="primary",
                                  command=self._on_save)
        self.save_btn.grid(row=11, column=0, sticky="ew", pady=(16, 0), ipady=2)

    def _build_run(self, parent) -> None:
        panel = tb.Frame(parent)
        panel.grid(row=0, column=1, sticky="nsew")
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(2, weight=1)

        run = tb.Labelframe(panel, text="运行", padding=(18, 14))
        run.grid(row=0, column=0, sticky="ew")
        run.columnconfigure(0, weight=1)

        buttons = tb.Frame(run)
        buttons.grid(row=0, column=0, sticky="w")
        self.run_btn = tb.Button(buttons, text="开始抓取", bootstyle="success",
                                 command=lambda: self._start("run"))
        self.run_btn.pack(side="left")
        self.login_btn = tb.Button(buttons, text="登录 X", bootstyle="info-outline",
                                   command=lambda: self._start("login"))
        self.login_btn.pack(side="left", padx=(10, 0))
        self.stop_btn = tb.Button(buttons, text="停止", bootstyle="danger-outline",
                                  command=self._on_stop, state="disabled")
        self.stop_btn.pack(side="left", padx=(10, 0))
        self.open_btn = tb.Button(buttons, text="打开输出目录", bootstyle="secondary-outline",
                                  command=self._on_open_output)
        self.open_btn.pack(side="left", padx=(10, 0))
        self.clean_btn = tb.Button(buttons, text="清理缓存", bootstyle="secondary-outline",
                                   command=self._on_clean)
        self.clean_btn.pack(side="left", padx=(10, 0))

        progress = tb.Frame(run)
        progress.grid(row=1, column=0, sticky="ew", pady=(16, 0))
        progress.columnconfigure(0, weight=1)
        self.progress = tb.Progressbar(progress, mode="determinate", maximum=100,
                                       bootstyle="success-striped")
        self.progress.grid(row=0, column=0, sticky="ew")
        self.progress_var = tk.StringVar(value="等待开始")
        tb.Label(progress, textvariable=self.progress_var,
                 bootstyle="secondary").grid(row=1, column=0, sticky="w", pady=(6, 0))

        collect = tb.Labelframe(panel, text="整理媒体到目录（按「推特名/日期」分层，可重复运行增量更新）",
                                padding=(18, 14))
        collect.grid(row=1, column=0, sticky="ew", pady=(14, 0))
        collect.columnconfigure(0, weight=1)
        self.dest_var = tk.StringVar(value="ll_fes2_1114_1117")
        tb.Entry(collect, textvariable=self.dest_var).grid(row=0, column=0, sticky="ew")
        self.browse_btn = tb.Button(collect, text="浏览…", width=7, bootstyle="secondary-outline",
                                    command=self._on_browse)
        self.browse_btn.grid(row=0, column=1, padx=(10, 0))
        self.collect_btn = tb.Button(collect, text="开始整理", bootstyle="info",
                                     command=lambda: self._start("collect"))
        self.collect_btn.grid(row=0, column=2, padx=(10, 0))

        log_frame = tb.Labelframe(panel, text="运行日志", padding=(10, 10))
        log_frame.grid(row=2, column=0, sticky="nsew", pady=(14, 0))
        log_frame.rowconfigure(0, weight=1)
        log_frame.columnconfigure(0, weight=1)
        self.log = tk.Text(log_frame, wrap="word", state="disabled", relief="flat",
                           bg="#0e1117", fg="#c9d1d9", insertbackground="#c9d1d9",
                           font=("Consolas", 9), padx=10, pady=8,
                           highlightthickness=0, borderwidth=0)
        self.log.grid(row=0, column=0, sticky="nsew")
        scrollbar = tb.Scrollbar(log_frame, orient="vertical", bootstyle="round",
                                 command=self.log.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.log.configure(yscrollcommand=scrollbar.set)
        for name, color in (("err", "#ff7b72"), ("warn", "#e3b341"),
                            ("title", "#79c0ff"), ("dim", "#8b949e")):
            self.log.tag_configure(name, foreground=color)

    # ---------------- 表单 ----------------

    def _ensure_files(self) -> None:
        _ensure_defaults()
        if not os.path.exists(CONFIG_PATH):
            messagebox.showerror("缺少配置", "找不到 config.yaml：%s" % CONFIG_PATH)
            raise SystemExit(1)

    def _load_form(self) -> None:
        data = load_settings()
        self.users_text.delete("1.0", "end")
        self.users_text.insert("1.0", (data["users"] or "").replace("\r", ""))
        self._update_user_count()
        self.since_var.set(data["since"])
        self.until_var.set(data["until"])
        self.replies_var.set(bool(data["include_replies"]))
        self.retweets_var.set(bool(data["include_retweets"]))
        self.hashtags_text.delete("1.0", "end")
        self.hashtags_text.insert("1.0", (data["hashtags"] or "").replace("\r", ""))
        self.filter_mode.set("全部包含" if data["filter_mode"] == "all" else "任意一个")
        self.download_var.set(bool(data["media_download"]))
        self.quality.set(_QUALITY_LABELS.get(data["image_quality"], _QUALITY_LABELS["orig"]))
        self.video.set(_VIDEO_LABELS.get(data["video"], _VIDEO_LABELS["max_mp4"]))
        self.skip_done_var.set(bool(data["skip_done"]))
        self.headful_var.set(bool(data["headful"]))
        self.profile.set(_PROFILE_LABELS.get(data["safety_profile"], _PROFILE_LABELS["balanced"]))
        self.proxy_var.set(data["proxy"] or "")

    def _collect_form(self) -> dict:
        quality = {v: k for k, v in _QUALITY_LABELS.items()}
        video = {v: k for k, v in _VIDEO_LABELS.items()}
        profile = {v: k for k, v in _PROFILE_LABELS.items()}
        return {
            "users": self.users_text.get("1.0", "end"),
            "since": self.since_var.get().strip(),
            "until": self.until_var.get().strip(),
            "include_replies": self.replies_var.get(),
            "include_retweets": self.retweets_var.get(),
            "hashtags": self.hashtags_text.get("1.0", "end"),
            "filter_mode": "all" if self.filter_mode.get() == "全部包含" else "any",
            "media_download": self.download_var.get(),
            "image_quality": quality.get(self.quality.get(), "orig"),
            "video": video.get(self.video.get(), "max_mp4"),
            "skip_done": self.skip_done_var.get(),
            "safety_profile": profile.get(self.profile.get(), "balanced"),
            "proxy": self.proxy_var.get().strip(),
            "headful": self.headful_var.get(),
        }

    def _save(self) -> int:
        count = save_settings(self._collect_form())
        self._update_user_count()
        return count

    def _on_save(self) -> None:
        try:
            count = self._save()
        except Exception as exc:
            messagebox.showerror("配置有误", str(exc))
            self._log("[错误] 配置未保存: %s" % exc, "err")
            return
        self.status_var.set("配置已保存")
        self._log("配置已保存（%d 个用户）" % count)

    def _update_user_count(self) -> None:
        lines = [line for line in self.users_text.get("1.0", "end").splitlines()
                 if line.split("#")[0].strip()]
        self.user_count.configure(text="%d 个用户" % len(lines))

    def _on_browse(self) -> None:
        path = filedialog.askdirectory(initialdir=BASE_DIR, title="选择整理目标目录")
        if path:
            self.dest_var.set(os.path.abspath(path))

    # ---------------- 拖入 txt 导入 ----------------

    def _enable_drop(self) -> None:
        self._drops = []
        try:
            hwnd = int(self.root.winfo_id())
        except Exception:
            return
        if enable_file_drop(hwnd, self._drops):
            self.root.after(150, self._poll_drops)
            self._log("[提示] 可以把 .txt 文件直接拖到「用户名单」或「话题标签」列表里导入。")

    def _poll_drops(self) -> None:
        while self._drops:
            paths, x, y = self._drops.pop(0)
            try:
                self._on_files_dropped(paths, x, y)
            except Exception as exc:
                self._log("[错误] 导入失败: %s" % exc, "err")
        self.root.after(150, self._poll_drops)

    @staticmethod
    def _read_text(path: str) -> str:
        for encoding in ("utf-8-sig", "utf-8", "gbk"):
            try:
                with open(path, "r", encoding=encoding) as fh:
                    return fh.read()
            except UnicodeDecodeError:
                continue
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            return fh.read()

    def _drop_target(self, x: int, y: int):
        """判断拖放落点在哪一个列表上。"""
        try:
            widget = self.root.winfo_containing(x, y)
        except Exception:
            widget = None
        while widget is not None:
            if widget is self.users_text:
                return "users"
            if widget is self.hashtags_text:
                return "tags"
            widget = getattr(widget, "master", None)
        return None

    def _on_files_dropped(self, paths, x: int, y: int) -> None:
        target = self._drop_target(x, y)
        if target is None:
            return
        files = [p for p in paths if p.lower().endswith(".txt") and os.path.isfile(p)]
        if not files:
            self._log("[提示] 只支持把 .txt 文件拖到名单或标签列表里。", "err")
            return

        added = skipped = 0
        names = []
        for path in files:
            try:
                text = self._read_text(path)
            except Exception as exc:
                self._log("[错误] 读取 %s 失败: %s" % (os.path.basename(path), exc), "err")
                continue
            names.append(os.path.basename(path))
            if target == "users":
                got, dup = self._merge_users(text)
            else:
                got, dup = self._merge_tags(text)
            added += got
            skipped += dup

        if not names:
            return
        if target == "users":
            self._update_user_count()
            self._log("[导入] %s → 新增 %d 个用户，跳过重复 %d 个。"
                      % ("、".join(names), added, skipped))
            self.status_var.set("已导入 %d 个用户" % added)
        else:
            self._log("[导入] %s → 新增 %d 个标签，跳过重复 %d 个。"
                      % ("、".join(names), added, skipped))
            self.status_var.set("已导入 %d 个标签" % added)

    def _merge_users(self, text: str):
        """把文本里的用户名合并进名单，返回（新增数, 跳过数）。"""
        existing = []
        seen = set()
        for line in self.users_text.get("1.0", "end").splitlines():
            raw = line.split("#", 1)[0].strip()
            if not raw:
                continue
            existing.append(line.rstrip())
            try:
                handle = clean_handle(raw)
            except Exception:
                handle = None
            if handle:
                seen.add(handle.lower())

        added = skipped = 0
        for line in text.splitlines():
            raw = line.split("#", 1)[0].strip()
            if not raw:
                continue
            try:
                handle = clean_handle(raw)
            except Exception:
                skipped += 1
                continue
            if not handle:
                continue
            if handle.lower() in seen:
                skipped += 1
                continue
            seen.add(handle.lower())
            existing.append("@" + handle)
            added += 1

        if added:
            self.users_text.delete("1.0", "end")
            self.users_text.insert("1.0", "\n".join(existing))
        return added, skipped

    def _merge_tags(self, text: str):
        """把文本里的标签合并进标签列表，返回（新增数, 跳过数）。"""
        existing = []
        seen = set()
        for line in self.hashtags_text.get("1.0", "end").splitlines():
            tag = line.strip().lstrip("#").strip().lower()
            if not tag:
                continue
            existing.append("#" + tag)
            seen.add(tag)

        added = skipped = 0
        for tag in _clean_tags(text):
            if tag in seen:
                skipped += 1
                continue
            seen.add(tag)
            existing.append("#" + tag)
            added += 1

        if added:
            self.hashtags_text.delete("1.0", "end")
            self.hashtags_text.insert("1.0", "\n".join(existing))
        return added, skipped

    # ---------------- 主题 ----------------

    def _theme_image(self):
        kind = "sun" if self._dark else "moon"
        color = "#e6edf3" if self._dark else "#33414f"
        key = (kind, color)
        if key not in self._icons:
            self._icons[key] = _theme_icon(kind, color)
        return self._icons[key]

    def _toggle_theme(self) -> None:
        """切换主题：先用旧画面盖住窗口，再换主题，最后让覆盖层渐隐。"""
        if self._switching:
            return
        self._switching = True
        try:
            snapshot = self._snapshot_window()
            overlay = self._show_overlay(snapshot)

            self._dark = not self._dark
            self.root.style.theme_use(_DARK_THEME if self._dark else _LIGHT_THEME)
            self.theme_btn.configure(image=self._theme_image())
            self._apply_text_theme()
            _save_dark_pref(self._dark)
        finally:
            self._switching = False
        self._fade_out(overlay)

    def _snapshot_window(self):
        """切换前给窗口拍张快照，返回 (PhotoImage, x, y)；拍不到时返回 None。"""
        if self.root.state() != "normal":
            return None
        try:
            from PIL import ImageTk
        except Exception:
            return None

        grabbed = _printwindow_grab(int(self.root.winfo_id()))
        if grabbed is None:
            grabbed = self._grab_by_imagegrab()
        if grabbed is None:
            return None
        image, x, y = grabbed
        try:
            return ImageTk.PhotoImage(image, master=self.root), x, y
        except Exception:
            return None

    def _grab_by_imagegrab(self):
        """PrintWindow 失败时退回截屏（窗口在前台时才准确）。"""
        try:
            from PIL import ImageGrab
            self.root.update_idletasks()
            x, y = self.root.winfo_rootx(), self.root.winfo_rooty()
            width, height = self.root.winfo_width(), self.root.winfo_height()
            if width <= 1 or height <= 1:
                return None
            return ImageGrab.grab(bbox=(x, y, x + width, y + height)), x, y
        except Exception:
            return None

    def _show_overlay(self, snapshot):
        """把快照铺在窗口上并立刻绘制出来，这样换主题时看不到中间帧。"""
        if snapshot is None:
            return None
        photo, x, y = snapshot
        self._close_overlay()
        background = "#1b2430" if self._dark else "#ffffff"
        top = None
        try:
            top = tk.Toplevel(self.root)
            top.overrideredirect(True)
            top.attributes("-topmost", True)
            top.geometry("%dx%d+%d+%d" % (photo.width(), photo.height(), x, y))
            top.configure(bg=background)
            label = tk.Label(top, image=photo, bd=0, highlightthickness=0,
                             bg=background)
            label.image = photo  # 保持引用，避免被回收
            label.pack()
            top.attributes("-alpha", 1.0)
            # 必须等覆盖层真正画出来再去换主题，否则会先闪出新界面
            top.update_idletasks()
            top.update()
        except Exception:
            if top is not None:
                try:
                    top.destroy()
                except Exception:
                    pass
            return None
        self._fade_top = top
        return top

    def _close_overlay(self) -> None:
        if self._fade_top is not None:
            try:
                self._fade_top.destroy()
            except Exception:
                pass
            self._fade_top = None

    def _fade_out(self, top) -> None:
        """覆盖层逐渐透明，露出下面的新主题，形成渐变过渡。"""
        if top is None:
            return
        steps = 10
        interval = 20

        def step(index: int = 0) -> None:
            if self._fade_top is not top:
                return
            if index >= steps:
                self._fade_top = None
                try:
                    top.destroy()
                except Exception:
                    pass
                return
            try:
                top.attributes("-alpha", 1.0 - (index + 1) / float(steps))
                top.update_idletasks()
            except Exception:
                self._fade_top = None
                return
            self.root.after(interval, step, index + 1)

        self._fade_top = top
        self.root.after(interval, step, 0)

    def _apply_text_theme(self) -> None:
        if self._dark:
            bg, fg, border = "#1b2430", "#e6edf3", _DARK_BORDER
            hint = "#9db0c3"
        else:
            bg, fg, border = "#ffffff", "#1b2430", "#c7d0da"
            hint = "#5c6b7a"
        for widget in (self.users_text, self.hashtags_text):
            widget.configure(bg=bg, fg=fg, insertbackground=fg,
                             highlightbackground=border, highlightcolor=border)
        # 主题自带的 secondary 文字在暗色下过暗，单独调亮
        self.root.style.configure("secondary.TLabel", foreground=hint)
        self._apply_dark_borders()

    def _apply_dark_borders(self) -> None:
        """深色主题下输入框、按钮的边框与背景太接近，单独补一圈。"""
        if not self._dark:
            return
        style = self.root.style
        for name in _DARK_BORDER_STYLES:
            style.configure(name, bordercolor=_DARK_BORDER,
                            lightcolor=_DARK_BORDER, darkcolor=_DARK_BORDER,
                            borderwidth=1)

    # ---------------- 任务 ----------------

    def _start(self, kind: str) -> None:
        if self.running:
            return
        if kind == "collect" and not self.dest_var.get().strip():
            messagebox.showwarning("缺少目录", "请先填写要整理到的目标目录。")
            return
        if kind != "login":
            try:
                self._save()
            except Exception as exc:
                messagebox.showerror("配置有误", str(exc))
                return

        self.running = True
        self.progress.configure(maximum=100, value=0)
        self.progress_var.set("正在准备…")
        self.status_var.set({"run": "抓取中", "login": "等待登录", "collect": "整理中"}[kind])
        self._set_buttons("running")

        dest = self.dest_var.get().strip()
        threading.Thread(target=self._work, args=(kind, dest), daemon=True).start()

    def _work(self, kind: str, dest: str) -> None:
        code = 1
        try:
            if kind == "run":
                code = cli.cmd_run(SimpleNamespace(
                    config=CONFIG_PATH, users=None, since=None, until=None,
                    limit=0, headless=False, headed=False))
            elif kind == "login":
                code = cli.cmd_login(SimpleNamespace(config=CONFIG_PATH))
            elif kind == "collect":
                code = cli.cmd_collect(SimpleNamespace(config=CONFIG_PATH, dest=dest))
            else:
                cli.log("未知任务: %s" % kind)
        except Exception as exc:
            cli.log("[错误] %s: %s" % (type(exc).__name__, exc))
            code = 1
        finally:
            self.queue.put(("__done__", kind, code))

    def _on_stop(self) -> None:
        cli.STOP_EVENT.set()
        self.status_var.set("正在停止…")
        self._log("")
        self._log("!! 已请求停止，正在安全收尾（已抓内容会保留）...", "warn")

    def _on_open_output(self) -> None:
        try:
            path = load_settings()["output_dir"]
        except Exception as exc:
            messagebox.showerror("读取配置失败", str(exc))
            return
        if not os.path.isdir(path):
            messagebox.showinfo("没有输出目录", "还没有抓取结果：%s" % path)
            return
        os.startfile(path)

    def _on_clean(self) -> None:
        if self.running:
            return
        confirmed = messagebox.askyesno(
            "清理缓存",
            "将清除以下抓取缓存：\n"
            "· 完抓标记 .state/done.json\n"
            "· 配额与冷却 .state/quota.json、cooldown.json\n"
            "· 各用户的已抓记录 output/<用户>/state.json\n"
            "· 媒体失败记录 output/<用户>/media_failed.jsonl\n\n"
            "不会删除：名单、登录态、tweets.jsonl 和已下载的媒体。\n"
            "清理后下次抓取会重新扫描时间窗。\n\n确定继续？")
        if not confirmed:
            return
        try:
            stats = clean_cache(Config.load(CONFIG_PATH, users_override=[],
                                            require_users=False))
        except Exception as exc:
            messagebox.showerror("清理失败", str(exc))
            return

        count = len(stats["removed"])
        self._log("")
        self._log("[清理] 已删除 %d 个缓存文件，涉及 %d 个用户。" % (count, stats["users"]),
                  "title")
        for path in stats["failed"]:
            self._log("[清理] 删除失败: %s" % path, "err")
        self.status_var.set("已清理 %d 个缓存文件" % count)

    def _finish(self, kind: str, code: int) -> None:
        self.running = False
        self._set_buttons("idle")
        names = {"run": "抓取", "login": "登录", "collect": "整理"}
        if code == 0:
            self.status_var.set("%s完成" % names.get(kind, "任务"))
        else:
            self.status_var.set("%s中止（退出码 %s）" % (names.get(kind, "任务"), code))
        if kind != "run":
            self.progress_var.set("完成")
        self._log("")
        self._log("---- %s结束（退出码 %s）----" % (names.get(kind, "任务"), code), "dim")

    def _set_buttons(self, mode: str) -> None:
        idle = mode == "idle"
        state = "normal" if idle else "disabled"
        for button in (self.run_btn, self.login_btn, self.save_btn,
                       self.collect_btn, self.browse_btn, self.clean_btn):
            button.configure(state=state)
        self.stop_btn.configure(state="disabled" if idle else "normal")

    # ---------------- 日志 ----------------

    def _log(self, text: str, tag: str = "") -> None:
        self.log.configure(state="normal")
        if tag:
            self.log.insert("end", text + "\n", tag)
        else:
            self.log.insert("end", text + "\n")
        if self._log_auto:
            self.log.see("end")
        self.log.configure(state="disabled")

    def _log_line(self, text: str) -> None:
        match = _JOB_RE.match(text.strip())
        if match:
            current, total, handle = match.groups()
            total = max(int(total), 1)
            self.progress.configure(maximum=total, value=int(current))
            self.progress_var.set("第 %s / %s 个用户  @%s" % (current, total, handle))
            self._log(text, "title")
            return
        tag = ""
        if "[错误]" in text or "Traceback" in text or "错误:" in text:
            tag = "err"
        elif "[警告]" in text or text.startswith("!!"):
            tag = "warn"
        elif text.startswith("====") or "汇总" in text:
            tag = "title"
        elif not text.strip():
            tag = ""
        self._log(text, tag)

    def _drain(self) -> None:
        try:
            while True:
                item = self.queue.get_nowait()
                if isinstance(item, tuple):
                    self._finish(item[1], item[2])
                    continue
                self._log_line(item)
        except queue.Empty:
            pass
        self.root.after(120, self._drain)

    # ---------------- 退出 ----------------

    def _on_close(self) -> None:
        if self.running:
            if not messagebox.askyesno("任务进行中", "任务正在运行，确定要退出吗？\n已抓到的内容都会保留。"):
                return
            cli.STOP_EVENT.set()
        cli.set_log_sink(None)
        self.root.destroy()


def run_gui() -> int:
    root = tb.Window(themename=_LIGHT_THEME, size=(1240, 880), minsize=(1120, 760))
    try:
        root.tk.call("tk", "scaling", root.winfo_fpixels("1i") / 72.0)
    except Exception:
        pass
    App(root)
    root.mainloop()
    return 0
