"""命令行入口: login / run。"""

import argparse
import os
import sys
import threading
from typing import Any, Callable, Dict, List, Optional

from playwright.sync_api import sync_playwright

from .browser import (ensure_login, is_logged_in, launch_context,
                      launch_manual_login, pick_page)
from .clean import clean_cache
from .collect import run_collect
from .config import Config
from .media import MediaDownloader, probe_cdn
from .safety import DailyLimitReached, Safety
from .scraper import (ChallengeRequired, ProfileScraper, ProfileUnavailable,
                      RateLimited)
from .storage import Store, is_done, mark_done

# 图形界面运行时可设置停止事件，命令行模式下保持未触发状态
STOP_EVENT = threading.Event()
_LOG_SINK: Optional[Callable[[str], None]] = None


def set_log_sink(sink: Optional[Callable[[str], None]]) -> None:
    global _LOG_SINK
    _LOG_SINK = sink


def log(message: str = "") -> None:
    if _LOG_SINK is not None:
        try:
            _LOG_SINK(message)
        except Exception:
            pass
    if sys.stdout is not None:  # 窗口化 exe 里没有控制台
        try:
            print(message, flush=True)
        except Exception:
            pass


def _first_line(exc: Exception) -> str:
    return (str(exc).splitlines() or [repr(exc)])[0][:240]


def _open_home(page) -> bool:
    try:
        page.goto("https://x.com/home", wait_until="domcontentloaded")
        return True
    except Exception as exc:
        log("无法打开 https://x.com/home：%s" % _first_line(exc))
        log("请先确认浏览器能正常访问 X。国内网络通常需要在 config.yaml 里填写 proxy，")
        log("或先让系统代理/VPN 生效。")
        return False


# ---------------------------------------------------------------- login

def cmd_login(args) -> int:
    STOP_EVENT.clear()
    cfg = Config.load(args.config, require_users=False)
    log("配置文件: %s" % cfg.config_path)
    log("登录态目录: %s" % cfg.profile_dir)
    log("")

    try:
        process = launch_manual_login(cfg)
    except RuntimeError as exc:
        log("错误: %s" % exc)
        return 1

    exe = process.args[0]
    log("已用本机真实浏览器打开（%s），未经任何自动化驱动。" % os.path.basename(exe))
    log("")
    log("请在窗口里用【专用小号】登录 X（支持两步验证、验证码）。")
    log("注意：这是一个独立配置目录的浏览器，和你日常用的 Chrome 互不影响。")
    log("登录完成后，直接关闭这个浏览器窗口，脚本会自动保存登录态。")
    log("")

    try:
        process.wait()
    except KeyboardInterrupt:
        log("已手动中断。若已完成登录，登录态同样会保存在上面目录中。")
        return 1

    log("浏览器已关闭，正在校验登录态...")
    return _verify_login(cfg)


def _verify_login(cfg) -> int:
    try:
        with sync_playwright() as playwright:
            context = launch_context(playwright, cfg, headless=True)
            logged_in = is_logged_in(context)
            context.close()
    except Exception as exc:
        log("无法自动校验（%s）。如果刚才已登录成功，可直接运行 run。" % _first_line(exc))
        return 0

    if logged_in:
        log("")
        log("登录成功，登录态已保存。现在可以运行:  run.cmd run")
        return 0

    log("")
    log("没有检测到登录态（x 的 auth_token cookie 不存在）。")
    log("请重新运行 run.cmd login，并在窗口里完成登录后再关闭浏览器。")
    return 1


# ---------------------------------------------------------------- run

def _maybe_mark_done(cfg, handle, scraper, summary, tweets) -> None:
    """只有完整滚完时间窗、且没有媒体失败时，才记下「已完成」。"""
    if getattr(scraper, "complete", False) and summary["status"] == "ok" and not summary["media_failed"]:
        mark_done(cfg, handle, tweets)


def _process_user(page, cfg, safety, downloader, handle, index, total) -> Dict[str, Any]:
    summary = {"handle": handle, "status": "ok", "total": 0, "new": 0,
               "media": 0, "media_failed": 0, "note": ""}
    log("")
    log("==== [%d/%d] @%s ====" % (index, total, handle))

    store = Store(cfg, handle)
    scraper = ProfileScraper(page, cfg, log, stop_event=STOP_EVENT)

    try:
        records = scraper.scrape(handle, is_seen=store.is_seen)
    except ProfileUnavailable as exc:
        summary["status"] = "skip"
        summary["note"] = str(exc)
        log("  跳过: %s" % exc)
        return summary
    except RateLimited as exc:
        safety.rate_limit_cooldown(str(exc))
        log("  冷却结束，重试 @%s 一次" % handle)
        records = scraper.scrape(handle, is_seen=store.is_seen)

    summary["total"] = len(records)
    fresh = [record for record in records if not store.is_seen(record["tweet_id"])]
    summary["new"] = len(fresh)
    log("  时间范围内 %d 条，其中新增 %d 条" % (len(records), len(fresh)))

    if not fresh:
        _maybe_mark_done(cfg, handle, scraper, summary, len(records))
        return summary

    if cfg.media_download:
        for record in fresh:
            if STOP_EVENT.is_set():
                break
            downloader.download(handle, record)
        for record in fresh:
            for item in record.get("media") or []:
                if item.get("download_status") in ("ok", "exists"):
                    summary["media"] += 1
                elif item.get("download_status") == "failed":
                    summary["media_failed"] += 1

    store.append_records(fresh)
    store.append_failures(fresh)
    # 媒体下载失败的推文不标记为已抓，下次运行会重试下载（JSONL 已按 id 去重，不会重复写入）
    failed_ids = {
        record["tweet_id"] for record in fresh
        if any(item.get("download_status") == "failed" for item in record.get("media") or [])
    }
    store.mark_seen([record["tweet_id"] for record in fresh
                     if record["tweet_id"] not in failed_ids])
    log("  已写入 %s" % os.path.join(store.dir, "tweets.jsonl"))
    _maybe_mark_done(cfg, handle, scraper, summary, len(records))
    return summary


def cmd_run(args) -> int:
    STOP_EVENT.clear()
    cfg = Config.load(
        args.config,
        users_override=args.users,
        since_override=args.since,
        until_override=args.until,
    )
    if args.limit:
        cfg.users = cfg.users[:args.limit]
    if args.headless:
        cfg.headful = False
    if getattr(args, "headed", False):
        cfg.headful = True

    log("配置文件: %s" % cfg.config_path)
    log(cfg.describe())
    log("")

    os.makedirs(cfg.output_dir, exist_ok=True)
    safety = Safety(cfg, log, stop_event=STOP_EVENT)
    summaries: List[Dict[str, Any]] = []
    aborted = False

    with sync_playwright() as playwright:
        context = launch_context(playwright, cfg, headless=not cfg.headful)
        page = pick_page(context)
        page.set_default_navigation_timeout(60000)
        if not _open_home(page):
            context.close()
            return 1
        ensure_login(context, page)

        if cfg.media_download:
            problem = probe_cdn(cfg)
            if problem:
                log("")
                log("[警告] 媒体服务器 pbs.twimg.com 连不上：%s" % problem[:200])
                log("        媒体将全部下载失败。请在 config.yaml 的 proxy 填写浏览器正在用的代理端口。")
                log("")

        downloader = MediaDownloader(cfg, log)
        total = len(cfg.users)

        try:
            for index, handle in enumerate(cfg.users, start=1):
                if STOP_EVENT.is_set():
                    log("")
                    log("!! 已收到停止请求，结束本次运行（已完成的结果都已落盘）。")
                    aborted = True
                    break
                if cfg.skip_done and is_done(cfg, handle):
                    log("")
                    log("==== [%d/%d] @%s ====" % (index, total, handle))
                    log("  时间窗已完整抓取过，跳过（until 在过去，不会再有新推文）")
                    summaries.append({"handle": handle, "status": "cached", "total": 0,
                                      "new": 0, "media": 0, "media_failed": 0, "note": ""})
                    continue
                safety.before_user(handle)
                try:
                    summary = _process_user(page, cfg, safety, downloader, handle, index, total)
                except RateLimited as exc:
                    summary = {"handle": handle, "status": "rate_limited", "total": 0,
                               "new": 0, "media": 0, "media_failed": 0, "note": str(exc)}
                    log("")
                    log("!! 冷却后仍触发限流，本次运行停止，避免账号被进一步限制。")
                    aborted = True
                except ChallengeRequired as exc:
                    summary = {"handle": handle, "status": "challenge", "total": 0,
                               "new": 0, "media": 0, "media_failed": 0, "note": str(exc)}
                    log("")
                    log("!! 被 X 的安全验证挡住（Cloudflare 人机验证），页面没有加载出任何推文。")
                    log("!! 处理办法：先点「登录 X」/ 运行 run.cmd login，")
                    log("!! 在打开的真实浏览器里完成人机验证并登录，关闭窗口后再重新抓取；")
                    log("!! 也可以把 config.yaml 里的 headful 改成 true，手动点选验证。")
                    aborted = True
                except DailyLimitReached:
                    raise
                except Exception as exc:  # 单用户失败不影响整体
                    summary = {"handle": handle, "status": "error", "total": 0,
                               "new": 0, "media": 0, "media_failed": 0,
                               "note": str(exc)[:200]}
                    log("  [错误] %s" % str(exc)[:300])
                summaries.append(summary)
                safety.after_user(handle)
                if aborted:
                    break
        except DailyLimitReached as exc:
            log("")
            log("!! %s" % exc)
            aborted = True
        except KeyboardInterrupt:
            log("")
            log("!! 已手动中断，已完成的结果都已落盘。")
            aborted = True
        finally:
            try:
                context.close()
            except Exception:
                pass

    _print_summary(summaries, cfg)
    if aborted:
        log("")
        log("提示：稍后重新运行会自动跳过已抓取的推文，只补抓新增内容。")
        return 1
    return 0


# ---------------------------------------------------------------- collect

def cmd_collect(args) -> int:
    cfg = Config.load(args.config, require_users=False)
    dest = args.dest
    if not os.path.isabs(dest):
        dest = os.path.join(cfg.config_dir, dest)

    log("输出目录: %s" % cfg.output_dir)
    log("目标目录: %s" % dest)
    log("")

    summary = run_collect(cfg, dest, log)
    if summary["users"] == 0:
        log("没有找到任何 output/<用户名>/tweets.jsonl，请先运行 run.cmd run 抓取。")
        return 1

    log("")
    log("完成: %d 位用户，新增 %d 个文件（%.1f MB），跳过已存在 %d 个，源文件缺失 %d 个"
        % (summary["users"], summary["copied"], summary["bytes"] / 1024.0 / 1024.0,
           summary["skipped"], summary["missing"]))
    return 0


def _print_summary(summaries: List[Dict[str, Any]], cfg: Config) -> None:
    log("")
    log("==================== 汇总 ====================")
    if not summaries:
        log("没有处理任何用户。")
        return
    log("%-20s %8s %8s %8s %s" % ("用户", "命中", "新增", "媒体", "状态"))
    for item in summaries:
        status = "已缓存" if item["status"] == "cached" else item["status"]
        if item.get("media_failed"):
            status += " (媒体失败 %d)" % item["media_failed"]
        if item["note"]:
            status += " (%s)" % item["note"]
        log("%-20s %8d %8d %8d %s" % (
            "@" + item["handle"], item["total"], item["new"], item["media"], status))
    log("")
    log("输出目录: %s" % cfg.output_dir)


# ---------------------------------------------------------------- clean

def cmd_clean(args) -> int:
    # 清理与名单无关，跳过名单解析，避免名单里有无效应答时清不掉缓存
    cfg = Config.load(args.config, users_override=[], require_users=False)
    log("输出目录: %s" % cfg.output_dir)
    log("状态目录: %s" % cfg.state_dir)
    log("")

    stats = clean_cache(cfg)
    for path in stats["removed"]:
        log("  删除 %s" % path)
    for path in stats["failed"]:
        log("  [失败] %s" % path)

    log("")
    log("完成：删除 %d 个缓存文件，涉及 %d 个用户。"
        % (len(stats["removed"]), stats["users"]))
    log("下次抓取会重新扫描时间窗：已写过的推文不会重复写入，已下载的媒体不会重复下载。")
    return 0 if not stats["failed"] else 1


# ---------------------------------------------------------------- app

def cmd_app(args) -> int:
    from .gui import run_gui
    return run_gui()


# ---------------------------------------------------------------- main

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="xcapture",
        description="抓取 X 用户推文，媒体按最高画质保存",
    )
    sub = parser.add_subparsers(dest="command")

    login = sub.add_parser("login", help="打开浏览器登录 X 并保存登录态")
    login.add_argument("-c", "--config", default="config.yaml", help="配置文件路径")
    login.set_defaults(func=cmd_login)

    run = sub.add_parser("run", help="按配置抓取推文")
    run.add_argument("-c", "--config", default="config.yaml", help="配置文件路径")
    run.add_argument("--users", nargs="+", help="临时覆盖用户列表")
    run.add_argument("--since", help="临时覆盖起始日期，如 2026-11-10")
    run.add_argument("--until", help="临时覆盖结束日期，如 2026-11-17")
    run.add_argument("--limit", type=int, default=0, help="只处理前 N 个用户")
    run.add_argument("--headless", action="store_true", help="无头静默模式（默认）")
    run.add_argument("--headed", action="store_true", help="显示浏览器窗口，便于观察")
    run.set_defaults(func=cmd_run)

    collect = sub.add_parser("collect", help="把 output 里的媒体按推特名+日期整理到目标目录")
    collect.add_argument("dest", help="目标目录，如 ll_fes2_1114_1117（相对路径按配置目录解析）")
    collect.add_argument("-c", "--config", default="config.yaml", help="配置文件路径")
    collect.set_defaults(func=cmd_collect)

    clean = sub.add_parser("clean", help="清理抓取缓存（完抓标记/已抓记录/失败记录/配额冷却）")
    clean.add_argument("-c", "--config", default="config.yaml", help="配置文件路径")
    clean.set_defaults(func=cmd_clean)

    app = sub.add_parser("app", help="启动桌面图形界面（默认，无需命令行）")
    app.set_defaults(func=cmd_app)

    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 1
    try:
        return args.func(args)
    except FileNotFoundError as exc:
        log("错误: %s" % exc)
        return 1
    except ValueError as exc:
        log("配置错误: %s" % exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
