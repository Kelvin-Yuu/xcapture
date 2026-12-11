"""安全阀：用户间随机停顿、每小时/每日配额、限流全局冷却。

触发限流时不做重试风暴，而是整体停机冷却，尽量贴近正常用户行为。
"""

import datetime as dt
import json
import os
import random
import time
from typing import List


class DailyLimitReached(Exception):
    """达到每日抓取上限，主动停止。"""


class Safety:
    def __init__(self, cfg, log, stop_event=None):
        self.cfg = cfg
        self.log = log
        self._stop_event = stop_event
        os.makedirs(cfg.state_dir, exist_ok=True)
        self.path = os.path.join(cfg.state_dir, "quota.json")
        self.cooldown_path = os.path.join(cfg.state_dir, "cooldown.json")
        self.events: List[dt.datetime] = self._load()
        self.cooldown_until = self._load_cooldown()
        self._slow_factor = 1.0
        self._done_in_run = 0

    # ---------------- 全局冷却 ----------------

    def _load_cooldown(self):
        if not os.path.exists(self.cooldown_path):
            return None
        try:
            with open(self.cooldown_path, "r", encoding="utf-8") as fh:
                value = json.load(fh).get("until")
            return dt.datetime.fromisoformat(value) if value else None
        except Exception:
            return None

    def _save_cooldown(self) -> None:
        payload = {"until": self.cooldown_until.isoformat(timespec="seconds")
                   if self.cooldown_until else None}
        temp = self.cooldown_path + ".tmp"
        with open(temp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(temp, self.cooldown_path)

    def _wait_shared_cooldown(self) -> None:
        """冷却窗口是全局共享的：已经暂停过，就不重复追加大段等待。"""
        if not self.cooldown_until:
            return
        remaining = (self.cooldown_until - self._now()).total_seconds()
        if remaining > 1:
            span = ("%.1f 分钟" % (remaining / 60.0)) if remaining >= 60 else ("%d 秒" % remaining)
            self.log("  [冷却] 上次限流触发的全局冷却还剩 %s，继续等待" % span)
            self._sleep(remaining)
        self.cooldown_until = None
        self._save_cooldown()

    # ---------------- 配额持久化 ----------------

    def _load(self) -> List[dt.datetime]:
        if not os.path.exists(self.path):
            return []
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                raw = json.load(fh).get("events") or []
            return [dt.datetime.fromisoformat(item) for item in raw]
        except Exception:
            return []

    def _save(self) -> None:
        payload = {
            "updated_at": self._now().isoformat(timespec="seconds"),
            "events": [event.isoformat(timespec="seconds") for event in self.events],
        }
        temp = self.path + ".tmp"
        with open(temp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(temp, self.path)

    def _now(self) -> dt.datetime:
        return dt.datetime.now(self.cfg.timezone)

    def _prune(self) -> None:
        cutoff = self._now() - dt.timedelta(days=1)
        self.events = [event for event in self.events if event >= cutoff]

    # ---------------- 节奏控制 ----------------

    def before_user(self, handle: str) -> None:
        self._wait_shared_cooldown()
        self._prune()
        now = self._now()

        hourly_cap = max(4, int(self.cfg.max_users_per_hour / self._slow_factor))
        last_hour = [event for event in self.events if event >= now - dt.timedelta(hours=1)]
        if len(last_hour) >= hourly_cap:
            wait = (min(last_hour) + dt.timedelta(hours=1) - now).total_seconds()
            self.log("  [配额] 最近 1 小时已抓 %d 个用户，等待 %.0f 秒以遵守每小时上限"
                     % (len(last_hour), max(wait, 1)))
            self._sleep(max(wait, 1))

        if len(self.events) >= self.cfg.max_users_per_day:
            raise DailyLimitReached(
                "今日已抓取 %d 个用户，达到每日上限 %d。可明天继续，或调高 config.yaml 中 "
                "safety.max_users_per_day" % (len(self.events), self.cfg.max_users_per_day))

        if self.events:
            low, high = self.cfg.user_gap_ms
            gap = random.randint(low, high) / 1000.0 * self._slow_factor
            label = "用户间停 %0.1f 秒" % gap
            if self._slow_factor > 1:
                label += "（限流后降速 x%g）" % self._slow_factor
            self.log("  [节奏] " + label)
            self._sleep(gap)

    def after_user(self, handle: str) -> None:
        self.events.append(self._now())
        self._save()
        self._done_in_run += 1

        every = self.cfg.break_every_users
        if every and self._done_in_run % every == 0 and self.cfg.break_minutes > 0:
            self.log("  [休息] 已连续抓取 %d 个用户，休息 %d 分钟"
                     % (self._done_in_run, self.cfg.break_minutes))
            self._sleep(self.cfg.break_minutes * 60)

    def rate_limit_cooldown(self, reason: str) -> None:
        """记录一个全局共享的冷却窗口，并只等待该窗口剩余的时间。

        多次 429 不会叠加出「暂停 5 分钟 → 再抓几十个 → 又暂停 5 分钟」的重复等待：
        冷却截止时间是共享的，且触发后本次运行整体降速，降低再次触发的概率。
        """
        minutes = self.cfg.cooldown_after_rate_limit_min
        now = self._now()
        target = now + dt.timedelta(minutes=minutes)
        if self.cooldown_until and self.cooldown_until > target:
            target = self.cooldown_until
        self.cooldown_until = target
        self._slow_factor = min(self._slow_factor * 2, 4)
        self._save_cooldown()

        self.log("")
        self.log("  !! 命中 X 频率限制：%s" % reason)
        self.log("  !! 全局冷却至 %s（本次运行降速 x%g，用户间隔与每小时上限同步收紧）"
                 % (target.strftime("%H:%M:%S"), self._slow_factor))
        remaining = max((target - now).total_seconds(), 1)
        self._sleep(remaining)
        self.cooldown_until = None
        self._save_cooldown()

    def _sleep(self, seconds: float) -> None:
        remaining = float(seconds)
        while remaining > 0:
            step = min(remaining, 60.0)
            if self._stop_event is not None:
                if self._stop_event.wait(step):
                    return
            else:
                time.sleep(step)
            remaining -= step
            if remaining > 0 and int(remaining) % 300 < 60:
                self.log("     剩余等待约 %d 分钟" % (remaining // 60))
