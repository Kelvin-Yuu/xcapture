"""首次运行时生成本地 config.yaml 的默认模板。

仓库里不提交个人配置（代理、名单、时间窗都在本地 config.yaml 里），
程序启动时发现配置不存在就按这里的模板生成一份，保证开箱即用。
"""

import os

DEFAULT_CONFIG_TEXT = '''# ==========================================================
#  X 推文抓取配置（首次运行自动生成，可放心修改）
#  图形界面:  双击 app.cmd（或打包后的 exe）
#  抓谁：在界面里编辑名单，保存后写入 .state/users.txt
#  首次使用:  run.cmd login   （用专用小号登录一次，只需一次）
#  之后抓取:  run.cmd run     （重复运行只补抓新增，不会重复下载）
# ==========================================================

# ---------- 抓谁 ----------
# 名单由界面维护，存放在 .state/users.txt 里，一行一个；支持 @名字 或完整主页链接
users_file: "./.state/users.txt"
# 也可以临时在这里补几个，会和 users_file 合并去重
users: []

# ---------- 抓哪段时间（起止日期，均包含当天） ----------
# 格式: YYYY-MM-DD  或  YYYY-MM-DD HH:MM
# 留空 = 结束日期取今天、起始日期取结束日期前 7 天
# since: "2026-01-01"
# until: "2026-01-07"
timezone: "Asia/Shanghai"      # 上面的日期按此时区理解

# ---------- 内容过滤 ----------
include_replies: false  # 是否抓取「回复别人」的推文
include_retweets: false  # 是否抓取「转推」
max_tweets_per_user: 0         # 每个用户最多保留多少条（0 = 不限）

# ---------- 话题标签过滤 ----------
# 只保留正文里带指定 #标签 的推文；留空 = 不按标签过滤
filter:
  hashtags: []  # 例: ["fes", "ライブ"]；写不写 # 都行，不区分大小写
  mode: "any"  # any = 命中任意一个就抓；all = 必须全部包含

# ---------- 存哪里 ----------
output_dir: "./output"         # 相对本配置文件所在目录
profile_dir: "./.browser_profile"   # 登录态目录，内含 cookie，勿外传
save_raw: true                 # 是否在 JSONL 中保留原始 GraphQL 数据

# ---------- 媒体（视频/图片）----------
media:
  download: true  # 下载媒体文件到本地
  image_quality: "orig"  # orig = 原图最高画质
  video: "max_mp4"  # max_mp4 = 最高码率 MP4
                               # hls_remux = 用 ffmpeg 拉 HLS 最高带宽档（画质最高，需 ffmpeg）
                               # skip = 只记录直链不下载视频

# ---------- 滚动 ----------
scroll:
  max_scrolls: 200             # 单个用户最多滚动次数
  idle_rounds_before_stop: 5   # 连续 N 次滚动无新内容则停止（网络慢时别调太小）
  skip_done: true  # 首屏推文都抓过就跳过滚动（仍会打开主页检查最新推文）

# ---------- 安全策略（防限流/防封号）----------
safety:
  profile: "balanced"  # conservative / balanced / aggressive
                               # aggressive: 滚动 0.6-1.4s，用户间隔 3-8s，每小时 40 个
  # 下面各项留空即沿用 profile 的默认值；想微调再取消注释
  # scroll_delay_ms: [600, 1400]       # 每次滚动的随机间隔
  # user_gap_ms: [3000, 8000]          # 两个用户之间的随机停顿
  # max_users_per_hour: 40
  # max_users_per_day: 400
  # cooldown_after_rate_limit_min: 4   # 全局共享冷却时长；触发后本次运行自动降速，不重复叠加
  # break_every_users: 15              # 每抓 N 个用户休息一次
  # break_minutes: 5

# ---------- 浏览器 ----------
headful: false  # false = 无头静默运行，不弹窗口
                               # 想观察过程可改 true，或临时用 run.cmd run --headed
locale: "zh-CN"

# 访问 X 需要代理时填写你自己的本地代理（留空则走系统代理）
# 只建议用自己的家庭/办公网络出口，不要用机房代理或轮换代理
proxy: ""
'''


def ensure_config(path: str) -> bool:
    """配置文件不存在时按默认模板生成，返回是否新建。"""
    if os.path.exists(path):
        return False
    directory = os.path.dirname(os.path.abspath(path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(DEFAULT_CONFIG_TEXT)
    return True
