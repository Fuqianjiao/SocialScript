"""兼容原 Python 导入路径。"""
import sys

from douyin_mcp_server import xiaohongshu

sys.modules[__name__] = xiaohongshu
