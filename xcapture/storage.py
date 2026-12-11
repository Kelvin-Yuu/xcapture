"""结果落地：按用户名建目录，JSONL 追加，已抓 id 去重。"""

import datetime as dt
import json
import os
import time
from typing import Any, Dict, List, Set


def _done_path(cfg) -> str:
    return os.path.join(cfg.state_dir, "done.json")


def _load_done(cfg) -> Dict[str, Any]:
    path = _done_path(cfg)
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def _signature(cfg) -> Dict[str, Any]:
    """时间窗或过滤条件变了，旧的完成标记就不能再用。"""
    return {
        "since": cfg.since.strftime("%Y-%m-%d %H:%M"),
        "until": cfg.until.strftime("%Y-%m-%d %H:%M"),
        "replies": bool(cfg.include_replies),
        "retweets": bool(cfg.include_retweets),
        "media": bool(cfg.media_download),
        "tags": list(cfg.filter_hashtags),
        "tag_mode": cfg.filter_mode,
    }


def is_done(cfg, handle: str) -> bool:
    """时间窗已完全在过去、且上次已完整抓完该用户时，可以整段跳过。"""
    if cfg.until >= dt.datetime.now(cfg.timezone):
        return False
    record = _load_done(cfg).get(handle.lower())
    return bool(record) and record.get("signature") == _signature(cfg)


def mark_done(cfg, handle: str, tweets: int) -> None:
    data = _load_done(cfg)
    data[handle.lower()] = {
        "signature": _signature(cfg),
        "tweets": tweets,
        "at": dt.datetime.now(cfg.timezone).isoformat(timespec="seconds"),
    }
    os.makedirs(cfg.state_dir, exist_ok=True)
    path = _done_path(cfg)
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(temp, path)


class Store:
    def __init__(self, cfg, handle: str):
        self.cfg = cfg
        self.handle = handle.lower()
        self.dir = os.path.join(cfg.output_dir, self.handle)
        os.makedirs(self.dir, exist_ok=True)
        self.jsonl_path = os.path.join(self.dir, "tweets.jsonl")
        self.state_path = os.path.join(self.dir, "state.json")
        self.failed_path = os.path.join(self.dir, "media_failed.jsonl")
        self._seen: Set[str] = self._load_state()
        self._written: Set[str] = self._load_written()

    # ---------------- 去重状态 ----------------

    def _load_state(self) -> Set[str]:
        if not os.path.exists(self.state_path):
            return set()
        try:
            with open(self.state_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return set(str(item) for item in data.get("seen_ids") or [])
        except Exception:
            return set()

    def is_seen(self, tweet_id: str) -> bool:
        return tweet_id in self._seen

    def _load_written(self) -> Set[str]:
        """已写进 JSONL 的推文 id，用于兜底去重（避免补媒体时写出重复行）。"""
        ids: Set[str] = set()
        if not os.path.exists(self.jsonl_path):
            return ids
        try:
            with open(self.jsonl_path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        tweet_id = json.loads(line).get("tweet_id")
                    except Exception:
                        continue
                    if tweet_id:
                        ids.add(str(tweet_id))
        except Exception:
            pass
        return ids

    def mark_seen(self, tweet_ids: List[str]) -> None:
        self._seen.update(tweet_ids)
        payload = {
            "handle": self.handle,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "count": len(self._seen),
            "seen_ids": sorted(self._seen),
        }
        temp = self.state_path + ".tmp"
        with open(temp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
        os.replace(temp, self.state_path)

    # ---------------- 写入 ----------------

    def append_records(self, records: List[Dict[str, Any]]) -> None:
        fresh = [record for record in records
                 if str(record.get("tweet_id")) not in self._written]
        if not fresh:
            return
        with open(self.jsonl_path, "a", encoding="utf-8") as fh:
            for record in fresh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        self._written.update(str(record["tweet_id"]) for record in fresh)

    def append_failures(self, records: List[Dict[str, Any]]) -> None:
        rows = []
        for record in records:
            for item in record.get("media") or []:
                if item.get("download_status") == "failed":
                    rows.append({
                        "tweet_id": record["tweet_id"],
                        "permalink": record.get("permalink"),
                        "media_index": item.get("index"),
                        "type": item.get("type"),
                        "url_best": item.get("url_best"),
                        "error": item.get("download_error"),
                        "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    })
        if not rows:
            return
        with open(self.failed_path, "a", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
