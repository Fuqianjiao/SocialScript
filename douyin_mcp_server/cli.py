"""面向脚本及 Agent 的 JSON 命令行入口。"""
import argparse
import json
import sys
from contextlib import redirect_stdout

from .extraction import extract_content


def main() -> int:
    parser = argparse.ArgumentParser(prog="socialscript")
    subcommands = parser.add_subparsers(dest="command", required=True)
    extract = subcommands.add_parser("extract", help="提取抖音或小红书正文和口播")
    extract.add_argument("url")
    extract.add_argument("--mode", choices=["metadata", "spoken", "all"], default="all")
    extract.add_argument("--format", choices=["json"], default="json")
    args = parser.parse_args()
    with redirect_stdout(sys.stderr):
        result = extract_content(args.url, args.mode)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
