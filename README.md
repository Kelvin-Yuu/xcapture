# XCapture

[简体中文](README.md) · [English](README.en.md)

抓取 X（Twitter）指定用户推文与媒体（最高画质）的桌面工具。全程本地运行，只有「登录 X」会打开系统真实浏览器，其余时间不出现任何网页。

- 图形界面基于 ttkbootstrap，支持深/浅色主题切换
- 复用真实 Chrome 登录态，被动监听页面 GraphQL 响应，不构造请求、不做指纹伪装
- 媒体下载最高画质：图片取 `orig`，视频取最高码率 MP4（可选 HLS 最高档，需 ffmpeg）
- 增量抓取：按推文 ID 去重，重复运行只补抓新增
- 支持话题标签过滤、名单与标签拖入 `.txt` 导入
- 内置安全策略：随机滚动间隔、用户间隔、每小时/每日配额、限流全局冷却

## 下载使用

1. 到 [Releases](https://github.com/Kelvin-Yuu/xcapture/releases) 下载最新的 `xcapture-vX.Y.Z.exe`
2. 放到任意空目录双击运行，首次启动会自动生成 `config.yaml`
3. 点「登录 X」→ 在弹出的真实 Chrome 里用**专用小号**登录一次 → 关闭浏览器窗口
4. 在左侧填用户名单、选时间范围（可选填标签），点「开始抓取」

结果输出在 exe 同目录：

```
output/<用户名>/tweets.jsonl      # 推文数据（每行一条 JSON）
output/<用户名>/state.json        # 已抓取 id，用于增量去重
output/<用户名>/media/<日期>/      # 媒体文件，<推文id>_01.jpg
output/<用户名>/media_failed.jsonl # 下载失败的媒体，下次运行自动重试
```

## 环境要求

- Windows 10/11（脚本与打包流程以 Windows 为准）
- 本机安装 Chrome 或 Edge，并安装 Playwright 的 Chromium 组件
- 能访问 `x.com` 与 `pbs.twimg.com` 的网络；需要时在 `config.yaml` 的 `proxy` 里填本地代理
- 可选：`ffmpeg`（仅 `media.video: hls_remux` 时需要）

## 从源码运行

```bat
run.cmd login     :: 打开真实浏览器登录一次
run.cmd run       :: 按 config.yaml 抓取
run.cmd collect <目标目录>   :: 把 output 里的媒体按「推特名/日期」整理过去
run.cmd clean     :: 清理抓取缓存（完抓标记/已抓记录/失败记录/配额冷却）
app.cmd           :: 打开图形界面
```

> `run.cmd` / `app.cmd` 首次执行会自动创建 `.venv`、安装依赖并下载 Chromium。

## 配置说明（`config.yaml`）

| 配置 | 说明 |
| --- | --- |
| `users_file` | 名单文件，默认 `.state/users.txt`，由界面维护，一行一个（`@名字` 或主页链接） |
| `since` / `until` | 时间窗，留空则「结束=今天、起始=前 7 天」 |
| `include_replies` / `include_retweets` | 是否包含回复 / 转推 |
| `max_tweets_per_user` | 每个用户最多保留多少条，`0` 不限 |
| `filter.hashtags` | 只保留正文命中这些标签的推文，留空则不过滤 |
| `filter.mode` | `any` 命中任意一个 / `all` 全部包含（不区分大小写） |
| `media.download` | 是否下载媒体 |
| `media.image_quality` | `orig` 原图 / `large` 较小 |
| `media.video` | `max_mp4` 最高码率 MP4 / `hls_remux` HLS 最高档（需 ffmpeg）/ `skip` 只记链接 |
| `scroll.*` | `max_scrolls` 最多滚动次数、`idle_rounds_before_stop` 连续无新内容停止、`skip_done` 首屏都抓过则跳过滚动 |
| `safety.profile` | `conservative` / `balanced` / `aggressive` 三档，可再单独覆盖各项间隔与配额 |
| `headful` | `true` 显示浏览器窗口，便于观察或手动处理安全验证 |
| `proxy` | 本地代理地址，如 `http://127.0.0.1:7897`；留空走系统代理 |

## 构建与发布

```bat
build.cmd                        :: 打包 exe（等价于 make build），产物在 dist\ 并复制为根目录 XCapture.exe
build.cmd /clean                 :: 清理 build\ dist\ *.spec
set GITHUB_TOKEN=ghp_xxx
python release.py v1.0.1         :: 创建 Release 并上传 XCapture.exe
make build / clean / app / login / run / release VERSION=v1.0.1
```

> `build.ps1` 必须保存为 **UTF-8 带 BOM**，否则 PowerShell 5 会按 ANSI 解析导致中文提示乱码；`build.cmd` 保持纯 ASCII。

## 目录结构

```
xcapture/
  cli.py       命令行入口（login / run / collect / app）
  gui.py       图形界面（ttkbootstrap）
  defaults.py  首次运行生成默认 config.yaml
  browser.py   浏览器启动与登录态复用
  scraper.py   主页滚动 + GraphQL 响应监听 + 标签过滤
  parser.py    推文归一化、媒体最高画质挑选
  media.py     媒体下载
  safety.py    限流冷却与配额
  storage.py   JSONL 落盘与去重
  collect.py   媒体按「推特名/日期」整理
build.ps1 / build.cmd / Makefile / release.py   构建与发布
```

## 常见问题

**想重新抓一遍 / 进度看起来不对？**
点界面里的「清理缓存」（或 `run.cmd clean`）：会清掉完抓标记 `.state/done.json`、各用户的已抓记录 `output/<用户>/state.json`、媒体失败记录 `output/<用户>/media_failed.jsonl`，以及配额与冷却状态 `.state/quota.json`／`cooldown.json`；不会动名单、登录态、`tweets.jsonl` 和已下载的媒体。

**被「正在进行安全验证」挡住？**
X 的 Cloudflare 人机验证会拦截请求。此时用「登录 X」打开真实浏览器完成验证并登录，关闭后再抓取；也可以把 `headful` 改成 `true` 手动点选验证（程序会等待最多 180 秒）。

**媒体下载 403 / 连不上？**
`pbs.twimg.com` 通常需要和浏览器相同的代理，请在 `config.yaml` 的 `proxy` 里填写本地代理端口。

**提示限流（429）？**
程序会全局冷却后重试；持续触发时降低 `safety.profile` 档位或减少每小时用户数。

**exe 被杀毒软件误报？**
未做代码签名，添加信任即可；也可以直接 `run.cmd` 从源码运行。

## 声明

本项目仅供个人备份与学习研究使用，请遵守 [X 的服务条款](https://x.com/tos) 与当地法律法规，控制抓取频率，不要用于批量转载、商业采集或任何侵犯他人权益的场景。登录态文件（`.browser_profile`）含 cookie，请勿外传。
