"""把 X GraphQL 返回的 tweet_results.result 归一化为稳定的推文结构。

最高画质策略：
  - 图片：剥掉参数重建为 pbs.twimg.com/media/<file>?format=<fmt>&name=orig
  - 视频：从 video_info.variants 里取 bitrate 最大的 video/mp4
  - GIF ：animated_gif 本质是无声 mp4，同样取最高码率档
  - HLS ：保留 m3u8 直链，供 media.py 用 ffmpeg 取最高带宽档
"""

import datetime as dt
import re
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs

_MONTHS = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}
_CREATED_RE = re.compile(
    r"^\w{3} (\w{3}) (\d{1,2}) (\d{2}):(\d{2}):(\d{2}) ([+-])(\d{2})(\d{2}) (\d{4})$"
)
_PBS_MEDIA_RE = re.compile(r"https?://pbs\.twimg\.com/media/[^?#]+")


def parse_created_at(raw: Optional[str], tz) -> Optional[dt.datetime]:
    if not raw:
        return None
    match = _CREATED_RE.match(raw.strip())
    if not match:
        return None
    mon, day, hour, minute, second, sign, off_h, off_m, year = match.groups()
    month = _MONTHS.get(mon)
    if not month:
        return None
    offset = dt.timedelta(hours=int(off_h), minutes=int(off_m))
    if sign == "-":
        offset = -offset
    value = dt.datetime(
        int(year), month, int(day), int(hour), int(minute), int(second),
        tzinfo=dt.timezone(offset),
    )
    return value.astimezone(tz)


def _unwrap(result: Any) -> Optional[Dict[str, Any]]:
    """处理 TweetWithVisibilityResults 之类的包装层。"""
    if not isinstance(result, dict):
        return None
    typename = result.get("__typename")
    if typename in ("TweetTombstone", "TweetUnavailable"):
        return None
    nested = result.get("tweet")
    if isinstance(nested, dict) and "legacy" in nested:
        return nested
    if "legacy" in result or "rest_id" in result:
        return result
    return None


def _author(result: Dict[str, Any]) -> Dict[str, str]:
    user = ((result.get("core") or {}).get("user_results") or {}).get("result") or {}
    core = user.get("core") or {}
    legacy = user.get("legacy") or {}
    return {
        "id": str(user.get("rest_id") or legacy.get("id_str") or ""),
        "username": core.get("screen_name") or legacy.get("screen_name") or "",
        "display_name": core.get("name") or legacy.get("name") or "",
        "verified": bool(user.get("is_blue_verified", False)),
        "followers": int(legacy.get("followers_count") or 0),
    }


def _full_text(result: Dict[str, Any], legacy: Dict[str, Any]) -> str:
    note = ((result.get("note_tweet") or {}).get("note_tweet_results") or {}).get("result") or {}
    if note.get("text"):
        return note["text"]
    return legacy.get("full_text") or legacy.get("text") or ""


def pick_best_video(variants: List[Dict[str, Any]], prefer_hls: bool = False):
    """返回 (url, kind)。kind 为 mp4 / hls / None。"""
    mp4s = [
        v for v in variants
        if v.get("content_type") == "video/mp4" and v.get("url")
    ]
    hls = [
        v for v in variants
        if v.get("content_type") == "application/x-mpegURL" and v.get("url")
    ]
    if prefer_hls and hls:
        return hls[0]["url"], "hls"
    if mp4s:
        best = max(mp4s, key=lambda v: int(v.get("bitrate") or 0))
        return best["url"], "mp4"
    if hls:
        return hls[0]["url"], "hls"
    return None, None


def _photo_original_url(url: str, image_quality: str = "orig") -> str:
    """把 https://pbs.twimg.com/media/xxx?format=jpg&name=small 变成原图地址。"""
    base = url.split("?")[0]
    fmt = "jpg"
    if "?" in url:
        query = parse_qs(url.split("?", 1)[1])
        fmt = (query.get("format") or ["jpg"])[0]
    if base.endswith(".jpg") or base.endswith(".jpeg"):
        fmt, base = "jpg", base.rsplit(".", 1)[0]
    elif base.endswith(".png"):
        fmt, base = "png", base.rsplit(".", 1)[0]
    name = "orig" if image_quality == "orig" else "large"
    return "%s?format=%s&name=%s" % (base, fmt, name)


def _extract_media(legacy: Dict[str, Any], prefer_hls: bool,
                   image_quality: str) -> List[Dict[str, Any]]:
    entities = legacy.get("extended_entities") or legacy.get("entities") or {}
    items = entities.get("media") or []
    media: List[Dict[str, Any]] = []
    for index, item in enumerate(items, start=1):
        kind = item.get("type")
        entry: Dict[str, Any] = {
            "index": index,
            "type": kind,
            "width": item.get("original_info", {}).get("width"),
            "height": item.get("original_info", {}).get("height"),
            "alt_text": item.get("ext_alt_text") or "",
            "variants": [],
            "url_best": None,
            "best_kind": None,
        }
        if kind == "photo":
            source = item.get("media_url_https") or item.get("media_url") or ""
            if not source:
                continue
            entry["url_best"] = _photo_original_url(source, image_quality)
            entry["best_kind"] = "orig"
            entry["format"] = "png" if "?format=png" in entry["url_best"] else "jpg"
            entry["url_small"] = source
        else:
            info = item.get("video_info") or {}
            variants = [
                {
                    "content_type": v.get("content_type"),
                    "bitrate": v.get("bitrate"),
                    "url": v.get("url"),
                }
                for v in (info.get("variants") or [])
            ]
            url, best_kind = pick_best_video(variants, prefer_hls=prefer_hls)
            if not url:
                continue
            entry["type"] = "gif" if kind == "animated_gif" else "video"
            entry["variants"] = variants
            entry["url_best"] = url
            entry["best_kind"] = best_kind
            entry["format"] = "mp4"
            entry["duration_ms"] = info.get("duration_millis")
            entry["aspect_ratio"] = info.get("aspect_ratio")
            if best_kind == "mp4":
                entry["bitrate"] = max(int(v.get("bitrate") or 0) for v in variants
                                       if v.get("content_type") == "video/mp4")
        media.append(entry)
    return media


def normalize_tweet(
    result: Any,
    tz,
    prefer_hls: bool = False,
    image_quality: str = "orig",
    depth: int = 0,
) -> Optional[Dict[str, Any]]:
    node = _unwrap(result)
    if node is None:
        return None
    legacy = node.get("legacy") or {}
    tweet_id = str(node.get("rest_id") or legacy.get("id_str") or "")
    if not tweet_id:
        return None

    created_dt = parse_created_at(legacy.get("created_at"), tz)
    author = _author(node)
    username = author["username"]
    retweet_raw = ((legacy.get("retweeted_status_result") or {}).get("result"))
    quoted_raw = ((legacy.get("quoted_status_result") or {}).get("result"))

    record: Dict[str, Any] = {
        "tweet_id": tweet_id,
        "username": username,
        "display_name": author["display_name"],
        "author_id": author["id"],
        "created_at": created_dt.isoformat() if created_dt else legacy.get("created_at"),
        "text": _full_text(node, legacy),
        "lang": legacy.get("lang"),
        "permalink": "https://x.com/%s/status/%s" % (username, tweet_id),
        "is_retweet": bool(retweet_raw),
        "is_reply": bool(legacy.get("in_reply_to_status_id_str")),
        "reply_to": legacy.get("in_reply_to_screen_name"),
        "is_quote": bool(quoted_raw) or bool(legacy.get("is_quote_status")),
        "metrics": {
            "likes": int(legacy.get("favorite_count") or 0),
            "retweets": int(legacy.get("retweet_count") or 0),
            "replies": int(legacy.get("reply_count") or 0),
            "quotes": int(legacy.get("quote_count") or 0),
            "bookmarks": int(legacy.get("bookmark_count") or 0),
            "views": int((node.get("views") or {}).get("count") or 0),
        },
        "hashtags": [
            h.get("text") for h in ((legacy.get("entities") or {}).get("hashtags") or [])
            if h.get("text")
        ],
        "urls": [
            u.get("expanded_url") or u.get("url")
            for u in ((legacy.get("entities") or {}).get("urls") or [])
            if u.get("expanded_url") or u.get("url")
        ],
        "media": _extract_media(legacy, prefer_hls, image_quality),
        "source": "graphql",
        "_created_dt": created_dt,
    }

    if retweet_raw and depth < 1:
        original = normalize_tweet(retweet_raw, tz, prefer_hls, image_quality, depth + 1)
        if original:
            original.pop("_created_dt", None)
            original.pop("retweeted", None)
            original.pop("quoted", None)
            record["retweeted"] = original
            # 转推的媒体属于原推，用原推的媒体下载
            if original.get("media"):
                record["media"] = original["media"]
                record["media_owner"] = original["username"]

    if quoted_raw and depth < 1:
        quoted = normalize_tweet(quoted_raw, tz, prefer_hls, image_quality, depth + 1)
        if quoted:
            quoted.pop("_created_dt", None)
            quoted.pop("retweeted", None)
            quoted.pop("quoted", None)
            record["quoted"] = quoted

    return record


def extract_tweet_results(payload: Any) -> List[Dict[str, Any]]:
    """遍历任意 GraphQL 响应，收集所有 tweet_results.result（不深入已收集节点）。"""
    found: List[Dict[str, Any]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            holder = node.get("tweet_results")
            if isinstance(holder, dict):
                result = holder.get("result")
                if isinstance(result, dict):
                    found.append(result)
                    return  # 不下钻，避免把引用/转推原推重复计入
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(payload)
    return found
