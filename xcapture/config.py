"""配置加载与校验。"""

import datetime as dt
import os
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import yaml

from .defaults import ensure_config

try:  # Windows 上需要 tzdata 包才能用 zoneinfo
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore

SAFETY_PROFILES: Dict[str, Dict[str, Any]] = {
    # 滚动间隔 / 用户间隔 / 每小时上限 / 每日上限 / 限流冷却 / 定期休息
    "conservative": {
        "scroll_delay_ms": (2000, 5000),
        "user_gap_ms": (15000, 30000),
        "max_users_per_hour": 5,
        "max_users_per_day": 30,
        "cooldown_after_rate_limit_min": 20,
        "break_every_users": 3,
        "break_minutes": 10,
    },
    "balanced": {
        "scroll_delay_ms": (1000, 2500),
        "user_gap_ms": (10000, 30000),
        "max_users_per_hour": 15,
        "max_users_per_day": 80,
        "cooldown_after_rate_limit_min": 10,
        "break_every_users": 8,
        "break_minutes": 8,
    },
    "aggressive": {
        "scroll_delay_ms": (600, 1400),
        "user_gap_ms": (3000, 8000),
        "max_users_per_hour": 40,
        "max_users_per_day": 400,
        "cooldown_after_rate_limit_min": 4,
        "break_every_users": 15,
        "break_minutes": 5,
    },
}

_HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
_RESERVED_PATHS = {"x.com", "twitter.com", "www.x.com", "www.twitter.com",
                   "http:", "https:", "with_replies", "media", "likes", "status", "i"}


def load_timezone(name: str):
    if ZoneInfo is not None:
        try:
            return ZoneInfo(name)
        except Exception:
            pass
    return dt.timezone(dt.timedelta(hours=8))


def _as_range(value: Any, default: Tuple[int, int]) -> Tuple[int, int]:
    if isinstance(value, (int, float)):
        return (int(value), int(value))
    if isinstance(value, (list, tuple)) and len(value) == 2:
        lo, hi = int(value[0]), int(value[1])
        return (min(lo, hi), max(lo, hi))
    return default


def _parse_bound(value: Any, end_of_day: bool) -> dt.datetime:
    if isinstance(value, dt.datetime):
        parsed = value
    else:
        text = str(value).strip()
        parsed = None
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M"):
            try:
                parsed = dt.datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        if parsed is None:
            raise ValueError("无法识别的日期: %r（示例: 2026-11-10）" % value)
    if end_of_day and (parsed.hour, parsed.minute, parsed.second) == (0, 0, 0):
        parsed = parsed + dt.timedelta(days=1) - dt.timedelta(seconds=1)
    return parsed


def clean_handle(item: Any) -> Optional[str]:
    """接受 karpathy / @karpathy / https://x.com/karpathy 等形式。"""
    text = str(item).strip()
    if not text or text.startswith("#"):
        return None
    if "/" in text:
        parts = [p for p in text.split("?")[0].split("/") if p]
        for part in reversed(parts):
            if part.lower() not in _RESERVED_PATHS:
                text = part
                break
    text = text.lstrip("@").strip()
    if not _HANDLE_RE.match(text):
        raise ValueError("不是合法的 X 用户名: %r" % item)
    return text


def _clean_users(items: Any) -> List[str]:
    result: List[str] = []
    seen = set()
    if isinstance(items, str):
        items = [items]
    for item in items or []:
        handle = clean_handle(item)
        if handle and handle.lower() not in seen:
            seen.add(handle.lower())
            result.append(handle)
    return result


def _clean_tags(items: Any) -> List[str]:
    """接受 "#fes" / "fes" / ["#fes", "live"]，统一成不带 # 的小写列表。"""
    if isinstance(items, str):
        items = [items]
    result: List[str] = []
    for item in items or []:
        for part in str(item).replace("，", ",").replace(",", " ").split():
            text = part.strip().lstrip("#").strip().lower()
            if text and text not in result:
                result.append(text)
    return result


def read_users_file(path: str) -> List[str]:
    """一行一个用户名；空行和 # 开头的行忽略，支持行尾注释。"""
    items: List[str] = []
    with open(path, "r", encoding="utf-8-sig") as fh:
        for line in fh:
            text = line.split("#", 1)[0].strip()
            if text:
                items.append(text)
    return items


@dataclass
class Config:
    config_path: str
    config_dir: str
    users: List[str]
    users_file: str
    since: dt.datetime
    until: dt.datetime
    timezone: Any
    timezone_id: str
    output_dir: str
    profile_dir: str
    include_replies: bool
    include_retweets: bool
    filter_hashtags: List[str]
    filter_mode: str
    max_tweets_per_user: int
    save_raw: bool
    media_download: bool
    media_image_quality: str
    media_video: str
    max_scrolls: int
    idle_rounds: int
    skip_done: bool
    safety_profile: str
    scroll_delay_ms: Tuple[int, int]
    user_gap_ms: Tuple[int, int]
    max_users_per_hour: int
    max_users_per_day: int
    cooldown_after_rate_limit_min: int
    break_every_users: int
    break_minutes: int
    headful: bool
    locale: str
    proxy: str

    @property
    def state_dir(self) -> str:
        return os.path.join(self.config_dir, ".state")

    @classmethod
    def load(
        cls,
        path: str,
        users_override: Optional[List[str]] = None,
        since_override: Optional[str] = None,
        until_override: Optional[str] = None,
        require_users: bool = True,
    ) -> "Config":
        path = os.path.abspath(path)
        config_dir = os.path.dirname(path)
        if not os.path.exists(path):
            ensure_config(path)  # 首次运行按默认模板生成本地配置
        raw: Dict[str, Any] = {}
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as fh:
                raw = yaml.safe_load(fh) or {}
        elif users_override is None:
            raise FileNotFoundError("配置文件不存在: %s" % path)

        tz_id = str(raw.get("timezone", "Asia/Shanghai"))
        tz = load_timezone(tz_id)

        users_file_path = ""
        if users_override is not None:
            users = _clean_users(users_override)
        else:
            file_value = raw.get("users_file")
            candidate: Optional[str] = None
            if file_value:
                candidate = str(file_value)
                if not os.path.isabs(candidate):
                    candidate = os.path.join(config_dir, candidate)

            # 老版本把名单放在 x_ids.txt，配置指向的新文件还不存在时继续用它
            legacy = os.path.join(config_dir, "x_ids.txt")
            if (not candidate or not os.path.exists(candidate)) and os.path.exists(legacy):
                candidate = legacy

            file_users: List[str] = []
            if candidate:
                if os.path.exists(candidate):
                    users_file_path = os.path.abspath(candidate)
                    file_users = read_users_file(users_file_path)
                elif require_users:
                    raise FileNotFoundError("用户列表文件不存在: %s" % candidate)

            config_users = raw.get("users") or []
            if isinstance(config_users, str):
                config_users = [config_users]
            users = _clean_users(list(config_users) + file_users)

        if require_users and not users:
            raise ValueError(
                "没有可抓取的用户：请在界面里填写名单（保存在 .state/users.txt），"
                "或在 config.yaml 的 users 中填写"
            )

        until_raw = until_override or raw.get("until")
        until = _parse_bound(until_raw if until_raw else dt.date.today().isoformat(), end_of_day=True)
        since_raw = since_override or raw.get("since")
        since = _parse_bound(since_raw, end_of_day=False) if since_raw else until - dt.timedelta(days=7)
        since = since.replace(tzinfo=tz)
        until = until.replace(tzinfo=tz)
        if since > until:
            raise ValueError("since 晚于 until，请检查时间范围")

        safety_raw = raw.get("safety") or {}
        profile = str(safety_raw.get("profile", "balanced")).lower()
        if profile not in SAFETY_PROFILES:
            profile = "balanced"
        defaults = SAFETY_PROFILES[profile]

        media_raw = raw.get("media") or {}
        scroll_raw = raw.get("scroll") or {}
        filter_raw = raw.get("filter") or {}
        filter_hashtags = _clean_tags(filter_raw.get("hashtags"))
        filter_mode = str(filter_raw.get("mode", "any")).lower()
        if filter_mode not in ("any", "all"):
            filter_mode = "any"

        video_mode = str(media_raw.get("video", "max_mp4")).lower()
        if video_mode not in ("max_mp4", "hls_remux", "skip"):
            video_mode = "max_mp4"
        image_quality = str(media_raw.get("image_quality", "orig")).lower()
        if image_quality not in ("orig", "large"):
            image_quality = "orig"

        def resolve_dir(key: str, default: str) -> str:
            value = str(raw.get(key) or default)
            return value if os.path.isabs(value) else os.path.join(config_dir, value)

        return cls(
            config_path=path,
            config_dir=config_dir,
            users=users,
            users_file=users_file_path,
            since=since,
            until=until,
            timezone=tz,
            timezone_id=tz_id,
            output_dir=os.path.abspath(resolve_dir("output_dir", "output")),
            profile_dir=os.path.abspath(resolve_dir("profile_dir", ".browser_profile")),
            include_replies=bool(raw.get("include_replies", False)),
            include_retweets=bool(raw.get("include_retweets", False)),
            filter_hashtags=filter_hashtags,
            filter_mode=filter_mode,
            max_tweets_per_user=int(raw.get("max_tweets_per_user", 0) or 0),
            save_raw=bool(raw.get("save_raw", True)),
            media_download=bool(media_raw.get("download", True)),
            media_image_quality=image_quality,
            media_video=video_mode,
            max_scrolls=int(scroll_raw.get("max_scrolls", 200) or 200),
            idle_rounds=int(scroll_raw.get("idle_rounds_before_stop", 5) or 5),
            skip_done=bool(scroll_raw.get("skip_done", True)),
            safety_profile=profile,
            scroll_delay_ms=_as_range(safety_raw.get("scroll_delay_ms"), defaults["scroll_delay_ms"]),
            user_gap_ms=_as_range(safety_raw.get("user_gap_ms"), defaults["user_gap_ms"]),
            max_users_per_hour=int(safety_raw.get("max_users_per_hour", defaults["max_users_per_hour"])),
            max_users_per_day=int(safety_raw.get("max_users_per_day", defaults["max_users_per_day"])),
            cooldown_after_rate_limit_min=int(
                safety_raw.get("cooldown_after_rate_limit_min", defaults["cooldown_after_rate_limit_min"])
            ),
            break_every_users=int(safety_raw.get("break_every_users", defaults["break_every_users"])),
            break_minutes=int(safety_raw.get("break_minutes", defaults["break_minutes"])),
            headful=bool(raw.get("headful", False)),
            locale=str(raw.get("locale", "zh-CN")),
            proxy=str(raw.get("proxy") or "").strip(),
        )

    def describe(self) -> str:
        tags = ""
        if self.filter_hashtags:
            tags = "\n标签过滤: %s（%s）" % (
                " ".join("#" + tag for tag in self.filter_hashtags),
                "全部包含" if self.filter_mode == "all" else "任意一个")
        return (
            "用户: %s\n窗口: %s ~ %s (%s)\n输出: %s\n安全档: %s%s"
            % (
                ", ".join(self.users),
                self.since.strftime("%Y-%m-%d %H:%M"),
                self.until.strftime("%Y-%m-%d %H:%M"),
                self.timezone_id,
                self.output_dir,
                self.safety_profile,
                tags,
            )
        )
