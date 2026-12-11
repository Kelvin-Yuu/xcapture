"""把 output 里的媒体按「推特名 / 日期」整理到目标目录。

只复制媒体文件，不改变 output 里的原始数据；已存在且大小一致的文件会跳过，
因此可以反复运行做增量更新。
"""

import json
import os
import re
import shutil
from collections import Counter
from typing import Any, Dict, Iterator, List, Tuple

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_INVALID_CHARS = set('<>:"/\\|?*')
_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL"} | {
    "%s%d" % (prefix, i) for prefix in ("COM", "LPT") for i in range(1, 10)
}


def _iter_jsonl(path: str) -> Iterator[Dict[str, Any]]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except Exception:
                    continue
                if isinstance(record, dict):
                    yield record
    except OSError:
        return


def _iter_users(output_dir: str) -> List[Tuple[str, str]]:
    if not os.path.isdir(output_dir):
        return []
    users: List[Tuple[str, str]] = []
    for name in sorted(os.listdir(output_dir)):
        path = os.path.join(output_dir, name, "tweets.jsonl")
        if os.path.isfile(path):
            users.append((name.lower(), path))
    return users


def _display_names(users: List[Tuple[str, str]]) -> Dict[str, str]:
    """取该用户非转推推文里出现次数最多的显示名，没有则退回用户名。"""
    names: Dict[str, str] = {}
    for handle, path in users:
        counter: Counter = Counter()
        for record in _iter_jsonl(path):
            name = str(record.get("display_name") or "").strip()
            if name and not record.get("is_retweet"):
                counter[name] += 1
        names[handle] = counter.most_common(1)[0][0] if counter else handle
    return names


def _sanitize(name: str) -> str:
    text = "".join(
        " " if (ch in _INVALID_CHARS or ord(ch) < 32 or ch in "\u200b\u200c\u200d\ufeff") else ch
        for ch in name
    )
    text = " ".join(text.split()).strip(" .")[:60]
    if not text:
        return "unknown"
    if text.upper() in _RESERVED_NAMES:
        text += "_"
    return text


def _assign_folders(names: Dict[str, str]) -> Dict[str, str]:
    """同名用户（不同用户名却同名）追加用户名，避免互相覆盖。"""
    folders: Dict[str, str] = {}
    used: Dict[str, str] = {}
    for handle in sorted(names):
        base = _sanitize(names[handle])
        key = base.casefold()
        if key in used and used[key] != handle:
            base = _sanitize("%s (%s)" % (names[handle], handle))
            key = base.casefold()
        used[key] = handle
        folders[handle] = base
    return folders


def _record_date(record: Dict[str, Any]) -> str:
    created = str(record.get("created_at") or "")[:10]
    if _DATE_RE.match(created):
        return created
    for item in record.get("media") or []:
        parent = os.path.basename(os.path.dirname(str(item.get("local_path") or "")))
        if _DATE_RE.match(parent):
            return parent
    return "unknown"


def _source_path(output_dir: str, local_path: str) -> str:
    if os.path.isabs(local_path):
        return local_path
    return os.path.join(output_dir, local_path.replace("/", os.sep))


def run_collect(cfg, dest: str, log) -> Dict[str, Any]:
    users = _iter_users(cfg.output_dir)
    folders = _assign_folders(_display_names(users))

    copied = skipped = missing = 0
    total_bytes = 0
    for handle, path in users:
        folder = folders[handle]
        seen_ids = set()
        user_copied = 0
        for record in _iter_jsonl(path):
            tweet_id = str(record.get("tweet_id") or "")
            if tweet_id:
                if tweet_id in seen_ids:
                    continue
                seen_ids.add(tweet_id)
            day = _record_date(record)
            for item in record.get("media") or []:
                local_path = item.get("local_path")
                if not local_path:
                    continue
                source = _source_path(cfg.output_dir, str(local_path))
                if not os.path.isfile(source):
                    missing += 1
                    continue
                size = os.path.getsize(source)
                target_dir = os.path.join(dest, folder, day)
                target = os.path.join(target_dir, os.path.basename(source))
                if os.path.isfile(target) and os.path.getsize(target) == size:
                    skipped += 1
                    continue
                os.makedirs(target_dir, exist_ok=True)
                shutil.copy2(source, target)
                copied += 1
                total_bytes += size
                user_copied += 1
        if user_copied:
            log("  %s -> %s：新增 %d 个" % (handle, folder, user_copied))

    return {
        "users": len(users),
        "copied": copied,
        "skipped": skipped,
        "missing": missing,
        "bytes": total_bytes,
    }
