"""清理抓取缓存：完抓标记、已抓记录、媒体失败记录、配额与冷却。

不会删除名单、登录态、tweets.jsonl 和已下载的媒体；
清理后下次抓取会重新扫描时间窗，已写过的推文不会重复写入，已下载的媒体不会重复下载。
"""

import os
from typing import Dict, List

_STATE_FILES = ("done.json", "quota.json", "cooldown.json")
_USER_FILES = ("state.json", "media_failed.jsonl")


def clean_cache(cfg) -> Dict[str, object]:
    """删除缓存文件，返回 {"removed": [...], "failed": [...], "users": N}。"""
    removed: List[str] = []
    failed: List[str] = []

    for name in _STATE_FILES:
        path = os.path.join(cfg.state_dir, name)
        if not os.path.isfile(path):
            continue
        try:
            os.remove(path)
            removed.append(path)
        except OSError as exc:
            failed.append("%s (%s)" % (path, exc))

    users = 0
    if os.path.isdir(cfg.output_dir):
        for entry in sorted(os.listdir(cfg.output_dir)):
            user_dir = os.path.join(cfg.output_dir, entry)
            if not os.path.isdir(user_dir):
                continue
            hit = False
            for name in _USER_FILES:
                path = os.path.join(user_dir, name)
                if not os.path.isfile(path):
                    continue
                try:
                    os.remove(path)
                    removed.append(path)
                    hit = True
                except OSError as exc:
                    failed.append("%s (%s)" % (path, exc))
            if hit:
                users += 1

    return {"removed": removed, "failed": failed, "users": users}
