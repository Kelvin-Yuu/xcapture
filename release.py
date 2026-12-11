"""把打包好的 exe 上传到 GitHub Release。

用法（先设置环境变量，不要把 token 写进命令历史）:

    set GITHUB_TOKEN=ghp_xxxxxxxx
    python release.py v1.0.1

可选参数:
    --file PATH     要上传的 exe（默认根目录的 XCapture.exe）
    --proxy URL     上传时使用的代理，例如 http://127.0.0.1:7897
    --draft         发布为草稿
"""

import argparse
import os
import re
import subprocess
import sys

import requests

REPO_RE = re.compile(r"https?://github\.com/([^/]+)/([^/]+?)(?:\.git)?$")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="上传 exe 到 GitHub Release")
    parser.add_argument("version", help="版本号，如 v1.0.1（同时作为 tag 名）")
    parser.add_argument("--file", default="", help="要上传的 exe 路径")
    parser.add_argument("--proxy", default="", help="上传时使用的代理")
    parser.add_argument("--draft", action="store_true", help="发布为草稿")
    parser.add_argument("--notes", default="", help="Release 说明（Markdown）")
    return parser.parse_args(argv)


def repo_from_remote() -> str:
    try:
        url = subprocess.check_output(
            ["git", "remote", "get-url", "origin"],
            cwd=os.path.dirname(os.path.abspath(__file__)),
            text=True,
        ).strip()
    except Exception as exc:
        raise SystemExit("读取 git remote 失败: %s" % exc)
    match = REPO_RE.match(url)
    if not match:
        raise SystemExit("无法从 remote 解析仓库: %s" % url)
    return "%s/%s" % (match.group(1), match.group(2))


def main(argv=None) -> int:
    args = parse_args(argv)
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        print("请先设置环境变量 GITHUB_TOKEN（GitHub 个人访问令牌，需要 repo 权限）")
        return 1

    base_dir = os.path.dirname(os.path.abspath(__file__))
    exe_path = args.file or os.path.join(base_dir, "XCapture.exe")
    if not os.path.isfile(exe_path):
        print("找不到要上传的文件: %s（先运行 build.cmd）" % exe_path)
        return 1

    repo = repo_from_remote()
    version = args.version if args.version.startswith("v") else "v" + args.version
    asset_name = "xcapture-%s.exe" % version
    session = requests.Session()
    session.headers.update({
        "Authorization": "token %s" % token,
        "Accept": "application/vnd.github+json",
    })
    if args.proxy:
        session.proxies.update({"http": args.proxy, "https": args.proxy})

    payload = {
        "tag_name": version,
        "name": version,
        "body": args.notes or "见仓库 README 与提交记录。",
        "draft": bool(args.draft),
        "prerelease": False,
    }
    response = session.post(
        "https://api.github.com/repos/%s/releases" % repo,
        json=payload, timeout=120)
    if response.status_code == 422:
        print("Release %s 已存在，改为追加附件" % version)
        response = session.get(
            "https://api.github.com/repos/%s/releases/tags/%s" % (repo, version),
            timeout=60)
    response.raise_for_status()
    release = response.json()

    for asset in release.get("assets") or []:
        if asset.get("name") == asset_name:
            print("附件已存在，跳过: %s" % asset["browser_download_url"])
            return 0

    size = os.path.getsize(exe_path)
    print("上传 %s (%.1f MB)..." % (asset_name, size / 1024.0 / 1024.0))
    upload_url = (
        "https://uploads.github.com/repos/%s/releases/%d/assets?name=%s"
        % (repo, release["id"], asset_name)
    )
    with open(exe_path, "rb") as fh:
        response = session.post(
            upload_url, data=fh,
            headers={"Content-Type": "application/octet-stream"},
            timeout=1800)
    response.raise_for_status()
    asset = response.json()
    print("完成: %s (%d 字节)" % (asset["browser_download_url"], asset["size"]))
    print("Release 页面: %s" % release["html_url"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
