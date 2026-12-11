import sys

from xcapture.cli import main

if __name__ == "__main__":
    # 不带参数（或只给 -c 这类选项）时默认打开图形界面，双击 exe 即此行为
    args = sys.argv[1:]
    if not args or args[0].startswith("-"):
        args = ["app"] + args
    sys.exit(main(args))
