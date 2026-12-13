#!/usr/bin/env python3
"""兼容原命令行及 Python 导入路径。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from douyin_mcp_server import douyin

if __name__ == "__main__":
    douyin.main()
else:
    sys.modules[__name__] = douyin
