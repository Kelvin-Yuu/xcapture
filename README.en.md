# XCapture

[简体中文](README.md) · [English](README.en.md)

A desktop tool that scrapes tweets and media (highest quality) from selected X (Twitter) accounts. Everything runs locally — the only time a real browser window appears is when you sign in to X.

- ttkbootstrap GUI with light/dark theme switching
- Reuses your real Chrome session and passively listens to the page's own GraphQL responses — no request replay, no fingerprint spoofing
- Downloads media at the best available quality: images as `orig`, videos as the highest-bitrate MP4 (optional HLS top tier via ffmpeg)
- Incremental scraping: deduplicates by tweet ID, so re-runs only pick up new tweets
- Hashtag filtering, plus drag-and-drop `.txt` import for both the user list and hashtags
- Built-in safety controls: randomized scroll/user delays, hourly and daily quotas, global rate-limit cooldown

## Download

1. Grab the latest `xcapture-vX.Y.Z.exe` from [Releases](https://github.com/Kelvin-Yuu/xcapture/releases)
2. Put it in an empty folder and double-click it — `config.yaml` is generated on first launch
3. Click "登录 X" (Sign in to X), log in with a **dedicated throwaway account** in the real Chrome window, then close the browser
4. Fill in the account list and date range (hashtags optional) and click "开始抓取" (Start)

Output is written next to the executable:

```
output/<handle>/tweets.jsonl      # tweet data, one JSON object per line
output/<handle>/state.json        # seen tweet IDs, used for incremental dedupe
output/<handle>/media/<date>/     # media files, <tweet_id>_01.jpg
output/<handle>/media_failed.jsonl # failed downloads, retried on the next run
```

## Requirements

- Windows 10/11 (scripts and packaging target Windows)
- Chrome or Edge installed locally, plus Playwright's Chromium component
- Network access to `x.com` and `pbs.twimg.com`; set `proxy` in `config.yaml` when needed
- Optional: `ffmpeg` (only required for `media.video: hls_remux`)

## Run from source

```bat
run.cmd login     :: open the real browser and sign in once
run.cmd run       :: scrape according to config.yaml
run.cmd collect <target-dir>   :: copy media into <handle>/<date> folders
run.cmd clean     :: clear scrape cache (done markers, seen records, failures, quotas)
app.cmd           :: launch the GUI
```

> `run.cmd` / `app.cmd` create `.venv`, install dependencies and download Chromium on first run.

## Configuration (`config.yaml`)

| Key | Description |
| --- | --- |
| `users_file` | Account list file, defaults to `.state/users.txt`, maintained by the GUI (one `@handle` or profile URL per line) |
| `since` / `until` | Date window; when empty, `until` = today and `since` = 7 days earlier |
| `include_replies` / `include_retweets` | Whether to include replies / retweets |
| `max_tweets_per_user` | Max tweets kept per account, `0` = unlimited |
| `filter.hashtags` | Keep only tweets whose text matches these hashtags; empty = no filtering |
| `filter.mode` | `any` = match any tag, `all` = must contain every tag (case-insensitive) |
| `media.download` | Whether to download media |
| `media.image_quality` | `orig` for original size, `large` for smaller |
| `media.video` | `max_mp4` highest-bitrate MP4 / `hls_remux` HLS top tier (needs ffmpeg) / `skip` record URL only |
| `scroll.*` | `max_scrolls` scroll limit, `idle_rounds_before_stop` stop after N idle rounds, `skip_done` skip scrolling when the first page is already scraped |
| `safety.profile` | `conservative` / `balanced` / `aggressive`; individual delays and quotas can be overridden |
| `headful` | `true` shows the browser window, useful for observation or manual verification |
| `proxy` | Local proxy, e.g. `http://127.0.0.1:7897`; empty = system proxy |

## Build & release

```bat
build.cmd                        :: build the exe (same as make build), output in dist\ and copied to .\XCapture.exe
build.cmd /clean                 :: remove build\ dist\ *.spec
set GITHUB_TOKEN=ghp_xxx
python release.py v1.0.1         :: create a GitHub Release and upload XCapture.exe
make build / clean / app / login / run / release VERSION=v1.0.1
```

> `build.ps1` **must** be saved as UTF-8 **with BOM**, otherwise PowerShell 5 parses it as ANSI and the Chinese messages get mangled. `build.cmd` is kept pure ASCII.

## Project layout

```
xcapture/
  cli.py       command-line entry (login / run / collect / app)
  gui.py       GUI (ttkbootstrap)
  defaults.py  default config.yaml generated on first run
  browser.py   browser launch and session reuse
  scraper.py   profile scrolling + GraphQL response listening + hashtag filter
  parser.py    tweet normalization and best-quality media picking
  media.py     media downloader
  safety.py    rate-limit cooldown and quotas
  storage.py   JSONL persistence and dedupe
  collect.py   organize media into <handle>/<date> folders
build.ps1 / build.cmd / Makefile / release.py   build and release
```

## FAQ

**Want to re-scrape everything / progress looks wrong?**
Click "清理缓存" (Clear cache) in the GUI, or run `run.cmd clean`. It removes the done markers (`.state/done.json`), per-user seen records (`output/<handle>/state.json`), media failure logs and the quota/cooldown state. Your account list, login session, `tweets.jsonl` and downloaded media are left untouched.

**Stuck on a "verifying you are human" page?**
X's Cloudflare challenge is blocking the request. Use "登录 X" to open the real browser, complete the verification and sign in, then close it and scrape again. Alternatively set `headful: true` and tick the checkbox manually — the scraper waits up to 180 seconds.

**Media returns 403 or cannot connect?**
`pbs.twimg.com` usually needs the same proxy as the browser. Fill in `proxy` in `config.yaml`.

**429 rate limited?**
The scraper cools down globally and retries. If it keeps happening, lower `safety.profile` or reduce users per hour.

**Antivirus flags the exe?**
It is not code-signed; add an exclusion, or run from source with `run.cmd`.

## Disclaimer

This project is intended for personal backup and learning purposes only. Please comply with the [X Terms of Service](https://x.com/tos) and local laws, keep request rates low, and do not use it for bulk redistribution, commercial scraping, or anything that infringes on others' rights. The `.browser_profile` folder contains your cookies — never share it.
