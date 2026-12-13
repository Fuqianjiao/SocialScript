#!/usr/bin/env python3
"""
抖音无水印视频下载并提取文本的 MCP 服务器

该服务器提供以下功能：
1. 解析抖音分享链接获取无水印视频链接
2. 下载视频并提取音频
3. 从音频中提取文本内容
4. 自动清理中间文件

语音识别支持两个后端：
- API_KEY: 硅基流动 (https://cloud.siliconflow.cn)，与 README/WebUI/Skill 一致
- DASHSCOPE_API_KEY: 阿里云百炼，兼容 1.2.x 及更早版本的配置
"""

import asyncio
import json
import os
from typing import Optional

from mcp.server.fastmcp import Context, FastMCP

from .asr_module import create_asr_instance
from .extraction import ExtractMode, extract_content

DEFAULT_DASHSCOPE_MODEL = "qwen3-asr-flash"
mcp = FastMCP("Douyin MCP Server")


@mcp.tool()
async def extract_social_content(url: str, extract_mode: ExtractMode = "all") -> dict:
    """提取抖音或小红书作品的正文和视频口播，返回结构化结果。"""
    return await asyncio.to_thread(extract_content, url, extract_mode)


def _douyin_content(share_link: str, mode: ExtractMode, **options) -> dict:
    result = extract_content(share_link, mode, required_platform="douyin", **options)
    if not result["success"]:
        raise ValueError(result["error"]["message"])
    return result


@mcp.tool()
async def get_douyin_download_link(share_link: str) -> str:
    """获取抖音视频无水印下载地址。"""
    try:
        result = await asyncio.to_thread(_douyin_content, share_link, "metadata")
        title = _legacy_title(result)
        data = dict(status="success", video_id=result["content_id"], title=title,
                    download_url=result["media"]["download_url"],
                    description=f"视频标题: {title}", usage_tip="可以直接使用此链接下载无水印视频")
    except ValueError as exc:
        data = dict(status="error", error=f"获取下载链接失败: {exc}")
    return json.dumps(data, ensure_ascii=False, indent=2)


@mcp.tool()
async def extract_douyin_text(
    share_link: str,
    model: Optional[str] = None,
    context: Optional[str] = None,
    ctx: Context = None,
) -> str:
    """提取抖音视频口播。context 仅用于百炼语音识别。"""
    if ctx:
        await ctx.info("正在提取抖音视频口播...")
    try:
        result = await asyncio.to_thread(
            _douyin_content, share_link, "spoken", model=model, context=context
        )
    except ValueError as exc:
        raise ValueError(f"提取抖音视频文本失败: {exc}") from exc
    return result["spoken_text"] or "未识别到文本内容"


@mcp.tool()
def recognize_audio_file(
    file_path: str,
    context: Optional[str] = None,
    language: Optional[str] = None,
    model: Optional[str] = None
) -> str:
    """
    识别本地音频文件中的文本

    参数:
    - file_path: 本地音频文件路径
    - context: 上下文文本，用于提高识别准确率（可选）
    - language: 指定语言代码（如 'zh', 'en'），可选，默认自动检测
    - model: 语音识别模型（可选，默认使用qwen3-asr-flash）

    返回:
    - 识别的文本内容

    注意: 需要设置环境变量 DASHSCOPE_API_KEY
    """
    try:
        # 从环境变量获取API密钥
        api_key = os.getenv('DASHSCOPE_API_KEY')
        if not api_key:
            raise ValueError("未设置环境变量 DASHSCOPE_API_KEY，请在配置中添加阿里云百炼API密钥")

        # 创建ASR实例
        asr = create_asr_instance(api_key, model or DEFAULT_DASHSCOPE_MODEL)

        # 识别音频文件
        result = asr.recognize_file(
            file_path=file_path,
            context=context,
            language=language,
            enable_lid=True,
            enable_itn=False
        )

        if result["success"]:
            return json.dumps({
                "status": "success",
                "text": result["text"],
                "language": result.get("language"),
                "usage": result.get("usage"),
                "request_id": result.get("request_id")
            }, ensure_ascii=False, indent=2)
        else:
            return json.dumps({
                "status": "error",
                "error": result["error"]
            }, ensure_ascii=False, indent=2)

    except Exception as e:
        return json.dumps({
            "status": "error",
            "error": f"识别音频文件失败: {str(e)}"
        }, ensure_ascii=False, indent=2)


@mcp.tool()
def recognize_audio_url(
    audio_url: str,
    context: Optional[str] = None,
    language: Optional[str] = None,
    model: Optional[str] = None
) -> str:
    """
    识别在线音频URL中的文本

    参数:
    - audio_url: 音频URL链接
    - context: 上下文文本，用于提高识别准确率（可选）
    - language: 指定语言代码（如 'zh', 'en'），可选，默认自动检测
    - model: 语音识别模型（可选，默认使用qwen3-asr-flash）

    返回:
    - 识别的文本内容

    注意: 需要设置环境变量 DASHSCOPE_API_KEY
    """
    try:
        # 从环境变量获取API密钥
        api_key = os.getenv('DASHSCOPE_API_KEY')
        if not api_key:
            raise ValueError("未设置环境变量 DASHSCOPE_API_KEY，请在配置中添加阿里云百炼API密钥")

        # 创建ASR实例
        asr = create_asr_instance(api_key, model or DEFAULT_DASHSCOPE_MODEL)

        # 识别音频URL
        result = asr.recognize_url(
            audio_url=audio_url,
            context=context,
            language=language,
            enable_lid=True,
            enable_itn=False
        )

        if result["success"]:
            return json.dumps({
                "status": "success",
                "text": result["text"],
                "language": result.get("language"),
                "usage": result.get("usage"),
                "request_id": result.get("request_id")
            }, ensure_ascii=False, indent=2)
        else:
            return json.dumps({
                "status": "error",
                "error": result["error"]
            }, ensure_ascii=False, indent=2)

    except Exception as e:
        return json.dumps({
            "status": "error",
            "error": f"识别音频URL失败: {str(e)}"
        }, ensure_ascii=False, indent=2)


def _legacy_title(result: dict) -> str:
    from .douyin import sanitize_title

    return sanitize_title(result["body_text"].strip() or f"douyin_{result['content_id']}")


@mcp.tool()
async def parse_douyin_video_info(share_link: str) -> str:
    """解析抖音视频基本信息，返回 JSON 字符串。"""
    try:
        result = await asyncio.to_thread(_douyin_content, share_link, "metadata")
        data = dict(status="success", video_id=result["content_id"],
                    title=_legacy_title(result), download_url=result["media"]["download_url"])
    except ValueError as exc:
        data = dict(status="error", error=str(exc))
    return json.dumps(data, ensure_ascii=False, indent=2)


@mcp.resource("douyin://video/{video_id}")
async def get_video_info(video_id: str) -> str:
    """获取指定抖音视频 ID 的详细信息。"""
    if not video_id.isascii() or not video_id.isdecimal():
        return "获取视频信息失败: 无效的视频 ID"
    try:
        result = await asyncio.to_thread(
            _douyin_content, f"https://www.iesdouyin.com/share/video/{video_id}", "metadata"
        )
        return json.dumps(dict(url=result["media"]["download_url"], title=_legacy_title(result),
                               video_id=result["content_id"]), ensure_ascii=False, indent=2)
    except ValueError as exc:
        return f"获取视频信息失败: {exc}"


@mcp.prompt()
def douyin_text_extraction_guide() -> str:
    """抖音视频文本提取使用指南"""
    return """
# 抖音视频文本提取使用指南

## 功能说明
这个MCP服务器可以从抖音分享链接中提取视频的文本内容，以及获取无水印下载链接。

## 环境变量配置
语音识别支持两个后端，设置其中一个即可：
- `API_KEY`: 硅基流动 API 密钥（推荐，获取地址 https://cloud.siliconflow.cn）
- `DASHSCOPE_API_KEY`: 阿里云百炼 API 密钥（兼容旧版本配置）

## 使用步骤
1. 复制抖音视频的分享链接
2. 在Claude Desktop配置中设置环境变量 API_KEY（或 DASHSCOPE_API_KEY）
3. 使用相应的工具进行操作

## 工具说明
- `extract_douyin_text`: 完整的文本提取流程（需要API密钥）
- `get_douyin_download_link`: 获取无水印视频下载链接（无需API密钥）
- `parse_douyin_video_info`: 仅解析视频基本信息
- `recognize_audio_file`: 识别本地音频文件（需要 DASHSCOPE_API_KEY）
- `recognize_audio_url`: 识别在线音频URL（需要 DASHSCOPE_API_KEY）
- `douyin://video/{video_id}`: 获取指定视频的详细信息

## Claude Desktop 配置示例
```json
{
  "mcpServers": {
    "douyin-mcp": {
      "command": "uvx",
      "args": ["douyin-mcp-server"],
      "env": {
        "API_KEY": "your-siliconflow-api-key"
      }
    }
  }
}
```

## 注意事项
- 需要提供有效的 API 密钥（通过环境变量）
- 支持大部分抖音视频格式
- 获取下载链接无需API密钥
"""


def main():
    """启动MCP服务器"""
    mcp.run()


if __name__ == "__main__":
    main()
