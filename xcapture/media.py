"""媒体下载：图片取原图，视频取最高码率，HLS 用 ffmpeg 合并。

下载使用独立的无 cookie 会话，直接访问 CDN，
不会把「短时间大量媒体请求」关联到你的登录账号上。
"""

import os
import shutil
import subprocess
import time
from typing import Any, Dict, Optional

import requests

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def describe_error(exc: Exception) -> str:
    """把 requests 层层包裹的异常展开，方便定位是代理、DNS 还是 TLS 问题。"""
    parts = []
    current: Optional[Exception] = exc
    for _ in range(4):
        if current is None:
            break
        parts.append("%s: %s" % (type(current).__name__, current))
        nxt = current.__cause__ or current.__context__
        if nxt is current:
            break
        current = nxt
    return " <- ".join(parts)


def probe_cdn(cfg) -> Optional[str]:
    """检查媒体 CDN 是否可达；返回 None 表示正常（本地代理可能偶发断连，重试两次再判定）。"""
    last: Optional[str] = None
    for _ in range(2):
        session = requests.Session()
        session.headers.update({"User-Agent": USER_AGENT})
        if cfg.proxy:
            session.trust_env = False  # 避免系统代理（https:// 形式）覆盖我们指定的代理
            session.proxies.update({"http": cfg.proxy, "https": cfg.proxy})
        try:
            session.get("https://pbs.twimg.com/robots.txt", timeout=20)
            return None
        except Exception as exc:
            last = describe_error(exc)
    return last


class MediaDownloader:
    def __init__(self, cfg, log):
        self.cfg = cfg
        self.log = log
        self.session = self._new_session()
        self._cdn_hint_shown = False

    def _new_session(self) -> requests.Session:
        session = requests.Session()
        session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept": "*/*",
            "Referer": "https://x.com/",
        })
        if self.cfg.proxy:
            session.trust_env = False  # 系统代理会覆盖 session.proxies，必须关掉
            session.proxies.update({"http": self.cfg.proxy, "https": self.cfg.proxy})
        return session

    # ---------------- 对外入口 ----------------

    def download(self, handle: str, record: Dict[str, Any]) -> None:
        media_items = record.get("media") or []
        if not media_items or not self.cfg.media_download:
            return
        day = (record.get("created_at") or "")[:10] or "unknown"
        target_dir = os.path.join(self.cfg.output_dir, handle.lower(), "media", day)
        os.makedirs(target_dir, exist_ok=True)

        for item in media_items:
            kind = item.get("type")
            if kind in ("video", "gif") and self.cfg.media_video == "skip":
                item["local_path"] = None
                item["download_status"] = "skipped"
                continue
            self._download_one(record["tweet_id"], target_dir, item)

    # ---------------- 单个文件 ----------------

    def _download_one(self, tweet_id: str, target_dir: str, item: Dict[str, Any]) -> None:
        index = item.get("index") or 1
        ext = item.get("format") or ("mp4" if item.get("type") in ("video", "gif") else "jpg")
        filename = "%s_%02d.%s" % (tweet_id, index, ext)
        path = os.path.join(target_dir, filename)

        if os.path.exists(path) and os.path.getsize(path) > 0:
            item["local_path"] = self._relative(path)
            item["bytes"] = os.path.getsize(path)
            item["download_status"] = "exists"
            return

        url = item.get("url_best")
        if not url:
            item["download_status"] = "no_url"
            return

        try:
            if item.get("best_kind") == "hls":
                self._download_hls(url, path)
            else:
                self._download_http(url, path)
        except Exception as exc:
            detail = describe_error(exc)
            item["download_status"] = "failed"
            item["download_error"] = detail[:600]
            self.log("    [失败] %s: %s" % (filename, detail[:200]))
            if not self.cfg.proxy and not self._cdn_hint_shown:
                self._cdn_hint_shown = True
                self.log("      [提示] 媒体 CDN 连接失败。浏览器能看图说明网络本身通，"
                         "请把浏览器正在用的代理端口填到 config.yaml 的 proxy 后重试")
            return

        item["local_path"] = self._relative(path)
        item["bytes"] = os.path.getsize(path)
        item["download_status"] = "ok"

    def _relative(self, path: str) -> str:
        try:
            return os.path.relpath(path, self.cfg.output_dir).replace("\\", "/")
        except ValueError:
            return path

    def _download_http(self, url: str, path: str) -> None:
        last_error: Optional[Exception] = None
        for attempt in range(5):
            # 代理偶发在 CONNECT 阶段断连，换一条新连接往往就能过
            session = self.session if attempt == 0 else self._new_session()
            try:
                with session.get(url, stream=True, timeout=120) as response:
                    if response.status_code != 200:
                        raise RuntimeError("HTTP %d" % response.status_code)
                    content_type = (response.headers.get("Content-Type") or "").lower()
                    if "text/html" in content_type:
                        raise RuntimeError("返回了 HTML 而非媒体")
                    temp = path + ".part"
                    with open(temp, "wb") as fh:
                        for chunk in response.iter_content(chunk_size=1 << 16):
                            if chunk:
                                fh.write(chunk)
                if os.path.getsize(temp) == 0:
                    raise RuntimeError("文件为空")
                os.replace(temp, path)
                return
            except Exception as exc:
                last_error = exc
                if attempt < 4:
                    time.sleep(min(2 * (attempt + 1), 8))
        raise last_error if last_error else RuntimeError("下载失败")

    def _download_hls(self, m3u8_url: str, path: str) -> None:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("未找到 ffmpeg，无法拉取 HLS。请改用 video: max_mp4")
        temp = path + ".part.mp4"
        command = [
            ffmpeg, "-y", "-loglevel", "error",
            "-user_agent", USER_AGENT,
            "-i", m3u8_url,
            "-c", "copy", "-movflags", "+faststart",
            temp,
        ]
        completed = subprocess.run(command, capture_output=True, timeout=600)
        if completed.returncode != 0 or not os.path.exists(temp) or os.path.getsize(temp) == 0:
            message = (completed.stderr or b"").decode("utf-8", "ignore").strip()
            raise RuntimeError("ffmpeg 失败: %s" % message[:200])
        os.replace(temp, path)
