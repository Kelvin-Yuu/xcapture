"""按用户主页滚动采集，被动监听页面自身发出的 GraphQL 响应。

安全要点：
  - 只读取页面自己的请求响应，从不主动构造 GraphQL 请求
  - 默认只监听、不重发请求，避免把请求量翻倍（拦截模式仅在读不到响应体时兜底）
  - 不做任何指纹伪装（不装 stealth、不改 UA），保持真实 Chrome 行为
  - 滚动节奏随机化，遇到限流立即抛出、交由上层全局冷却
"""

import datetime as dt
import random
import re
import time
from typing import Any, Dict, List, Optional

from playwright.sync_api import TimeoutError as PWTimeout

from .parser import extract_tweet_results, normalize_tweet

GRAPHQL_RE = re.compile(
    r"^https?://(?:[a-z0-9-]+\.)*(?:x|twitter)\.com/(?:i/api/)?graphql/"
)

_STATUS_HREF_RE = re.compile(r"/([A-Za-z0-9_]+)/status/(\d+)")
_TAG_RE = re.compile(r"#(\w+)")

# X 偶尔会把页面重定向到 Cloudflare 人机验证，这时候拿不到任何推文
_CHALLENGE_HINTS = (
    "正在进行安全验证", "安全验证", "确认您是真人", "请稍候",
    "verify you are human", "just a moment", "checking your browser",
    "attention required",
)

_DOM_STATUS_JS = """
() => Array.from(document.querySelectorAll('article[data-testid="tweet"]')).map(a => {
  const link = a.querySelector('a[href*="/status/"]');
  const t = a.querySelector('time');
  return {
    href: link ? link.getAttribute('href') : '',
    datetime: t ? t.getAttribute('datetime') : '',
  };
})
"""

_DOM_EXTRACT_JS = """
() => Array.from(document.querySelectorAll('article[data-testid="tweet"]')).map(a => {
  const statusLink = a.querySelector('a[href*="/status/"]');
  const timeEl = a.querySelector('time');
  const textEl = a.querySelector('[data-testid="tweetText"]');
  const imgs = Array.from(a.querySelectorAll('img[src*="pbs.twimg.com/media"]')).map(i => i.src);
  const vids = Array.from(a.querySelectorAll('video')).map(v => v.src || v.currentSrc || '');
  return {
    href: statusLink ? statusLink.getAttribute('href') : '',
    datetime: timeEl ? timeEl.getAttribute('datetime') : '',
    text: textEl ? textEl.innerText : '',
    imgs: imgs,
    vids: vids.filter(s => s.startsWith('http')),
  };
})
"""


class RateLimited(Exception):
    """命中 X 频率限制。"""


class ProfileUnavailable(Exception):
    """账号不存在 / 受保护 / 无推文。"""


class ChallengeRequired(Exception):
    """被 X 的 Cloudflare 人机验证挡住，需要人工处理。"""


class ProfileScraper:
    def __init__(self, page, cfg, log, stop_event=None):
        self.page = page
        self.cfg = cfg
        self.log = log
        self._stop_event = stop_event
        self.handle = ""
        self.records: Dict[str, Dict[str, Any]] = {}
        self.raws: Dict[str, Any] = {}
        self.rate_limited = False
        self.graphql_hits = 0
        self.graphql_record_count = 0
        self.payload_count = 0
        self.first_batch_ids: set = set()
        self.dom_dates: List[dt.datetime] = []
        self._body_failures = 0
        self._listening = False
        self._route_attached = False
        self.complete = False

    # ---------------- 对外入口 ----------------

    def scrape(self, handle: str, is_seen=None) -> List[Dict[str, Any]]:
        self.handle = handle.lower()
        self.records = {}
        self.raws = {}
        self.rate_limited = False
        self.graphql_hits = 0
        self.graphql_record_count = 0
        self.payload_count = 0
        self.first_batch_ids = set()
        self.dom_dates = []
        self._body_failures = 0
        self._listening = False
        self._route_attached = False
        self.complete = False

        self.page.on("response", self._on_response)
        self._listening = True
        try:
            suffix = "/with_replies" if self.cfg.include_replies else ""
            url = "https://x.com/%s%s" % (handle, suffix)
            self.log("  打开 %s" % url)
            self.page.goto(url, wait_until="domcontentloaded")
            has_posts = self._wait_profile()
            if has_posts:
                if is_seen is not None and self._first_page_all_seen(is_seen):
                    self.log("  首屏推文都已抓取过，跳过滚动")
                else:
                    self._scroll_loop()
                self._merge_dom_fallback()
            if self.rate_limited:
                raise RateLimited("页面出现了限流提示")
        finally:
            self._detach()

        if self.graphql_record_count == 0:
            self.log("  [警告] 没有解析到任何 GraphQL 推文（可能页面未加载出更多内容），"
                     "仅靠页面兜底解析，视频画质可能是当前播放档而非最高档")

        return self._finalize()

    # ---------------- 响应监听 ----------------

    def _on_response(self, response) -> None:
        """被动读取页面自己发出的 GraphQL 响应，不重发请求。"""
        if not GRAPHQL_RE.match(response.url):
            return
        if response.status == 429:
            self.rate_limited = True
            return
        if response.status != 200:
            return
        try:
            payload = response.json()
        except Exception:
            self._body_failures += 1
            return
        self.graphql_hits += 1
        self._absorb(payload)

    def _detach(self) -> None:
        if self._listening:
            self._listening = False
            try:
                self.page.remove_listener("response", self._on_response)
            except Exception:
                pass
        if self._route_attached:
            self._route_attached = False
            try:
                self.page.context.unroute(GRAPHQL_RE, self._on_route)
            except TypeError:  # 旧版本签名
                self.page.context.unroute(GRAPHQL_RE)
            except Exception:
                pass

    def _route_fallback(self) -> None:
        """个别环境下拿不到响应体时才退回拦截模式（会额外多发一次请求）。"""
        if self._route_attached or not self._listening:
            return
        self._listening = False
        try:
            self.page.remove_listener("response", self._on_response)
        except Exception:
            pass
        self.page.context.route(GRAPHQL_RE, self._on_route)
        self._route_attached = True
        self.log("  [提示] 无法被动读取页面响应，已切换为拦截模式作为兜底")

    def _first_page_all_seen(self, is_seen) -> bool:
        """首屏里落在时间窗内的推文都已抓过时，说明没有新推文，可跳过滚动。

        时间线是倒序的，更新的推文只会出现在首屏；首屏没有窗内推文时无法判断，
        仍需正常滚动。
        """
        if not self.cfg.skip_done or self.payload_count == 0:
            return False
        in_window = [
            tweet_id for tweet_id, record in self.records.items()
            if record.get("_created_dt")
            and self.cfg.since <= record["_created_dt"] <= self.cfg.until
        ]
        return bool(in_window) and all(is_seen(tweet_id) for tweet_id in in_window)

    def _on_route(self, route) -> None:
        try:
            response = route.fetch()
        except Exception:
            try:
                route.continue_()
            except Exception:
                pass
            return

        try:
            if response.status == 429:
                self.rate_limited = True
            elif response.status == 200:
                try:
                    payload = response.json()
                except Exception:
                    payload = None
                if payload is not None:
                    self.graphql_hits += 1
                    self._absorb(payload)
        finally:
            try:
                route.fulfill(response=response)
            except Exception:
                try:
                    route.continue_()
                except Exception:
                    pass

    def _absorb(self, payload: Any) -> None:
        errors = payload.get("errors") if isinstance(payload, dict) else None
        if errors:
            text = str(errors).lower()
            if "rate limit" in text or "'code': 88" in text or '"code": 88' in text:
                self.rate_limited = True
                return

        added: List[str] = []
        for raw in extract_tweet_results(payload):
            record = normalize_tweet(
                raw,
                self.cfg.timezone,
                prefer_hls=(self.cfg.media_video == "hls_remux"),
                image_quality=self.cfg.media_image_quality,
            )
            if not record:
                continue
            if record["username"].lower() != self.handle:
                continue
            if record["is_retweet"] and not self.cfg.include_retweets:
                continue
            if record["is_reply"] and not self.cfg.include_replies:
                continue
            if not self._match_tags(record):
                continue
            tweet_id = record["tweet_id"]
            if tweet_id not in self.records:
                self.records[tweet_id] = record
                self.raws[tweet_id] = raw
                added.append(tweet_id)

        self.graphql_record_count += len(added)

        # 首批数据里可能包含置顶推文（时间很旧），用它判断停止会导致提前结束
        if self.payload_count == 0:
            self.first_batch_ids.update(added)
        self.payload_count += 1

    def _match_tags(self, record: Dict[str, Any]) -> bool:
        """按 config 里的 filter.hashtags 过滤；留空表示不过滤。"""
        wanted = self.cfg.filter_hashtags
        if not wanted:
            return True
        tags = {str(tag).lower().lstrip("#") for tag in record.get("hashtags") or [] if tag}
        if not tags:
            # 页面兜底解析拿不到 entities，就从正文里抠 #标签
            tags = {tag.lower() for tag in _TAG_RE.findall(record.get("text") or "")}
        if self.cfg.filter_mode == "all":
            return all(tag in tags for tag in wanted)
        return any(tag in tags for tag in wanted)

    # ---------------- 页面状态 ----------------

    def _body_text(self, limit: int = 4000) -> str:
        try:
            return self.page.inner_text("body")[:limit]
        except Exception:
            return ""

    def _wait_profile(self) -> bool:
        try:
            self.page.wait_for_selector('article[data-testid="tweet"]', timeout=20000)
            # 关掉可能挡住滚动的弹层（通知提示、语言提示等）
            try:
                self.page.keyboard.press("Escape")
            except Exception:
                pass
            self.page.wait_for_timeout(1200)
            return True
        except PWTimeout:
            pass

        if self._challenge_shown():
            self._solve_challenge()
            return True

        body = self._body_text()
        low = body.lower()
        if "doesn\u2019t exist" in low or "doesn't exist" in low or "account suspended" in low:
            raise ProfileUnavailable("账号不存在、已注销或被封禁")
        if "protected" in low or "受保护" in body:
            raise ProfileUnavailable("账号受保护（私密账号），无法抓取")
        if "rate limit" in low or "超出" in body:
            raise RateLimited("打开主页即触发限流")
        if any(k in body for k in ("No posts", "no posts", "还没", "尚未")) or "no posts yet" in low:
            return False
        return False

    def _challenge_shown(self) -> bool:
        """判断当前页面是不是 Cloudflare 人机验证页（而不是真的没有推文）。"""
        try:
            url = (self.page.url or "").lower()
        except Exception:
            url = ""
        if "account/access" in url:
            return True
        low = self._body_text(1500).lower()
        return any(hint.lower() in low for hint in _CHALLENGE_HINTS)

    def _solve_challenge(self) -> None:
        """被人机验证挡住时给出明确处置方式；有头模式下等用户点完验证。"""
        if not self.cfg.headful:
            raise ChallengeRequired(
                "X 返回了「正在进行安全验证」页面（Cloudflare 人机验证）")
        self.log("  [安全验证] 检测到 X 的人机验证页面")
        self.log("  [安全验证] 请在浏览器窗口里勾选「验证您是真人」，通过后会自动继续"
                 "（最多等待 180 秒）")
        deadline = time.time() + 180
        while time.time() < deadline:
            if self._stop_event is not None and self._stop_event.is_set():
                raise ChallengeRequired("等待人机验证时被中止")
            try:
                self.page.wait_for_selector('article[data-testid="tweet"]', timeout=5000)
                self.log("  [安全验证] 已通过，继续抓取")
                return
            except PWTimeout:
                continue
        raise ChallengeRequired("等待人机验证超时（180 秒）")

    def _check_toast(self) -> None:
        try:
            toast = self.page.locator('[data-testid="toast"]')
            if toast.count() == 0:
                return
            text = toast.first.inner_text(timeout=1000).lower()
        except Exception:
            return
        if "rate limit" in text or "超出" in text or "too many" in text:
            raise RateLimited("页面提示: %s" % text.strip()[:120])

    # ---------------- 滚动 ----------------

    def _scroll_once(self) -> None:
        step = random.randint(2200, 3200)
        try:
            before = self.page.evaluate("() => window.scrollY")
        except Exception:
            before = 0
        self.page.mouse.move(random.randint(480, 820), random.randint(380, 700))
        self.page.mouse.wheel(0, step)
        self.page.wait_for_timeout(250)
        try:
            after = self.page.evaluate("() => window.scrollY")
        except Exception:
            return
        # 鼠标可能停在不可滚动区域，兜底直接滚动文档
        if after <= before + 40:
            try:
                self.page.evaluate("(y) => window.scrollBy(0, y)", step)
            except Exception:
                pass

    def _wait_jitter(self) -> None:
        low, high = self.cfg.scroll_delay_ms
        self.page.wait_for_timeout(random.randint(low, high))

    def _at_bottom(self) -> bool:
        try:
            return bool(self.page.evaluate(
                "() => window.innerHeight + window.scrollY >= document.body.scrollHeight - 8"
            ))
        except Exception:
            return False

    def _dom_progress(self) -> int:
        """用页面上已渲染的推文 id 数量作为「是否有新内容」的辅助信号。

        GraphQL 拦截失败或首包很慢时，仅靠 records 会误判为准静止。
        """
        try:
            rows = self.page.evaluate(_DOM_STATUS_JS) or []
        except Exception:
            return 0
        ids = set()
        dates: List[dt.datetime] = []
        for row in rows:
            match = _STATUS_HREF_RE.search(row.get("href") or "")
            if not match:
                continue
            ids.add(match.group(2))
            parsed = self._parse_dom_time(row.get("datetime"))
            if parsed:
                dates.append(parsed)
        self.dom_dates = dates
        return len(ids)

    def _oldest_dt(self) -> Optional[dt.datetime]:
        values = [
            record["_created_dt"]
            for tweet_id, record in self.records.items()
            if record.get("_created_dt") and tweet_id not in self.first_batch_ids
        ]
        values.extend(dates for dates in self.dom_dates)
        return min(values) if values else None

    def _scroll_loop(self) -> None:
        if self.payload_count == 0 and self._body_failures >= 3:
            self._route_fallback()
        idle = 0
        progress = max(len(self.records), self._dom_progress())
        rounds = 0
        for index in range(self.cfg.max_scrolls):
            if self._stop_event is not None and self._stop_event.is_set():
                self.log("  已收到停止请求，结束滚动")
                break
            rounds = index + 1
            self._scroll_once()
            self._wait_jitter()
            if self.rate_limited:
                raise RateLimited("页面请求返回 429")
            self._check_toast()

            current = max(len(self.records), self._dom_progress())
            if current > progress:
                idle = 0
                progress = current
            else:
                idle += 1
            if self._at_bottom() and idle >= 2:
                self.log("  已到达页面底部，停止")
                self.complete = True
                break

            if idle >= self.cfg.idle_rounds and index >= 3:
                self.log("  连续 %d 次滚动无新内容，停止" % idle)
                break

            oldest = self._oldest_dt()
            if oldest and oldest < self.cfg.since and index >= 4:
                self.log("  已滚动到时间范围之前（%s），停止" % oldest.strftime("%Y-%m-%d %H:%M"))
                self.complete = True
                break

        self.log("  滚动 %d 轮，捕获 %d 条候选推文" % (rounds, len(self.records)))

    # ---------------- DOM 兜底 ----------------

    def _merge_dom_fallback(self) -> None:
        try:
            items = self.page.evaluate(_DOM_EXTRACT_JS)
        except Exception:
            return
        added = 0
        for item in items or []:
            href = item.get("href") or ""
            match = _STATUS_HREF_RE.search(href)
            if not match:
                continue
            author, tweet_id = match.group(1), match.group(2)
            if tweet_id in self.records:
                continue
            if author.lower() != self.handle:
                continue
            created = self._parse_dom_time(item.get("datetime"))
            if created is None:
                continue
            media: List[Dict[str, Any]] = []
            for index, src in enumerate(item.get("imgs") or [], start=1):
                base = src.split("?")[0]
                media.append({
                    "index": index,
                    "type": "photo",
                    "width": None,
                    "height": None,
                    "alt_text": "",
                    "variants": [],
                    "url_best": "%s?format=jpg&name=%s" % (
                        base, "orig" if self.cfg.media_image_quality == "orig" else "large"),
                    "best_kind": "orig",
                    "format": "jpg",
                })
            for src in item.get("vids") or []:
                media.append({
                    "index": len(media) + 1,
                    "type": "video",
                    "width": None,
                    "height": None,
                    "alt_text": "",
                    "variants": [{"content_type": "video/mp4", "bitrate": None, "url": src}],
                    "url_best": src,
                    "best_kind": "mp4",
                    "format": "mp4",
                })
            record = {
                "tweet_id": tweet_id,
                "username": author,
                "display_name": "",
                "author_id": "",
                "created_at": created.isoformat(),
                "text": item.get("text") or "",
                "lang": None,
                "permalink": "https://x.com/%s/status/%s" % (author, tweet_id),
                "is_retweet": False,
                "is_reply": False,
                "reply_to": None,
                "is_quote": False,
                "metrics": {"likes": 0, "retweets": 0, "replies": 0,
                            "quotes": 0, "bookmarks": 0, "views": 0},
                "hashtags": [],
                "urls": [],
                "media": media,
                "source": "dom",
                "_created_dt": created,
            }
            if not self._match_tags(record):
                continue
            self.records[tweet_id] = record
            added += 1
        if added:
            self.log("  DOM 兜底补充 %d 条" % added)

    def _parse_dom_time(self, raw: Optional[str]) -> Optional[dt.datetime]:
        if not raw:
            return None
        try:
            value = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
        return value.astimezone(self.cfg.timezone)

    # ---------------- 结果整理 ----------------

    def _finalize(self) -> List[Dict[str, Any]]:
        result: List[Dict[str, Any]] = []
        for tweet_id, record in self.records.items():
            created = record.get("_created_dt")
            if created and (created < self.cfg.since or created > self.cfg.until):
                continue
            record.pop("_created_dt", None)
            record["username"] = self.handle
            if self.cfg.save_raw and tweet_id in self.raws:
                record["raw"] = self.raws[tweet_id]
            result.append(record)

        result.sort(key=lambda r: r.get("created_at") or "")
        limit = self.cfg.max_tweets_per_user
        if limit and len(result) > limit:
            result = result[-limit:]
        return result
