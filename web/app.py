#!/usr/bin/env python3
"""
抖音视频文案提取器 WebUI

启动方式:
    cd douyin-mcp-server
    export API_KEY="sk-xxx"
    python web/app.py
    # 访问 http://localhost:8080
"""

import os
import re
import sys
import asyncio
from pathlib import Path
from urllib.parse import quote

# 兼容直接运行 python web/app.py。
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
import uvicorn
import requests

# 导入抖音处理模块
from douyin_mcp_server.douyin import get_video_info, sanitize_title, HEADERS
from douyin_mcp_server.extraction import ExtractMode, extract_content
from douyin_mcp_server.network import DOUYIN_MEDIA, XHS_MEDIA, safe_get

app = FastAPI(title="SocialScript 社媒运营口播提取工具", version="1.0.0")
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
VIDEO_INFO_CACHE: dict[str, dict] = {}


class AgentExtractRequest(BaseModel):
    url: str
    extract_mode: ExtractMode = "all"


@app.post("/api/v1/extract")
async def extract_for_agent(req: AgentExtractRequest):
    return await asyncio.to_thread(extract_content, req.url, req.extract_mode)


class VideoRequest(BaseModel):
    """视频请求模型"""
    url: str
    api_key: str = ""  # 可选，从前端传入
    model: str = "TeleAI/TeleSpeechASR"  # 硅基流动语音识别模型
    douyin_cookie: str = ""  # 可选，仅用于本次本地解析请求
    xiaohongshu_cookie: str = ""  # 可选，仅用于本次小红书解析请求


class VideoInfoResponse(BaseModel):
    """视频信息响应"""
    success: bool
    video_id: str = ""
    title: str = ""
    download_url: str = ""
    cover_url: str = ""
    error: str = ""


class ExtractResponse(BaseModel):
    """文案提取响应"""
    success: bool
    video_id: str = ""
    title: str = ""
    text: str = ""
    download_url: str = ""
    cover_url: str = ""
    error: str = ""


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    """主页面"""
    return templates.TemplateResponse("index.html", {"request": request})


@app.get("/api/health")
async def health_check():
    """健康检查"""
    api_key = os.getenv("API_KEY", "")
    return {
        "status": "ok",
        "api_key_configured": bool(api_key)
    }


async def _extract_for_web(req: VideoRequest, mode: ExtractMode) -> dict:
    return await asyncio.to_thread(
        extract_content, req.url, mode, api_key=req.api_key,
        model=req.model.strip() or None, douyin_cookie=req.douyin_cookie,
        xiaohongshu_cookie=req.xiaohongshu_cookie, siliconflow_only=True
    )


def _legacy_video_fields(result: dict) -> dict:
    title = result["title"]
    if result["platform"] == "douyin" and result["body_text"] is not None:
        title = result["body_text"].strip() or f"douyin_{result['content_id']}"
    fields = dict(video_id=result["content_id"], title=sanitize_title(title.strip()),
                  download_url=result["media"]["download_url"],
                  cover_url=result["media"].get("cover_url") or "")
    VIDEO_INFO_CACHE[fields["video_id"]] = {
        "url": fields["download_url"], "platform": result["platform"], **fields
    }
    return fields


@app.post("/api/video/info", response_model=VideoInfoResponse)
async def get_info(req: VideoRequest):
    result = await _extract_for_web(req, "metadata")
    if not result["success"]:
        return VideoInfoResponse(success=False, error=result["error"]["message"])
    if not result["media"]["download_url"]:
        return VideoInfoResponse(success=False, error="作品中没有可用的视频")
    return VideoInfoResponse(success=True, **_legacy_video_fields(result))


@app.post("/api/video/extract", response_model=ExtractResponse)
async def extract_transcript(req: VideoRequest):
    if not (req.api_key or os.getenv("API_KEY")):
        return ExtractResponse(success=False, error="请先配置 API Key")
    result = await _extract_for_web(req, "all")
    if not result["success"]:
        return ExtractResponse(success=False, error=result["error"]["message"])
    if not result["media"]["download_url"]:
        return ExtractResponse(success=False, error="作品中没有可用的视频")
    return ExtractResponse(success=True, text=result["spoken_text"], **_legacy_video_fields(result))


def _content_disposition(filename: str) -> str:
    """构造安全的 Content-Disposition 头（ASCII 回退 + RFC 5987 编码）"""
    ascii_name = re.sub(r'[^A-Za-z0-9._-]', '_', filename) or "video.mp4"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"


@app.get("/api/video/download")
async def download_video(video_id: str, filename: str = "video.mp4"):
    """代理下载视频（解决跨域和请求头问题）

    只接受抖音视频 ID，由服务端自行解析出 CDN 链接，避免代理任意 URL。
    """
    if not re.fullmatch(r'\d+', video_id):
        raise HTTPException(status_code=400, detail="无效的视频 ID")

    try:
        info = VIDEO_INFO_CACHE.get(video_id)
        if not info:
            share_url = f"https://www.iesdouyin.com/share/video/{video_id}"
            info = await asyncio.to_thread(
                get_video_info, share_url, os.getenv("DOUYIN_COOKIE", "")
            )

        # 完整的请求头，模拟浏览器访问
        download_headers = {
            'User-Agent': HEADERS['User-Agent'],
            'Referer': 'https://www.douyin.com/',
            'Accept': '*/*',
            'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
            'Accept-Encoding': 'identity',
            'Connection': 'keep-alive',
        }

        domains = XHS_MEDIA if info.get("platform") == "xiaohongshu" else DOUYIN_MEDIA
        if not info["url"]:
            raise HTTPException(status_code=404, detail="作品没有可下载的视频")
        response = await asyncio.to_thread(safe_get, requests.get, info["url"], domains,
                                           headers=download_headers, stream=True, timeout=60)
        try:
            response.raise_for_status()
        except requests.HTTPError:
            response.close()
            raise

        content_length = response.headers.get("content-length", "")

        def iter_content():
            with response:
                yield from response.iter_content(chunk_size=8192)

        headers = {
            "Content-Disposition": _content_disposition(filename),
        }
        if content_length:
            headers["Content-Length"] = content_length

        return StreamingResponse(
            iter_content(),
            media_type="video/mp4",
            headers=headers
        )
    except HTTPException:
        raise
    except requests.exceptions.HTTPError as e:
        raise HTTPException(status_code=e.response.status_code, detail=f"下载失败: {e.response.status_code}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


def main():
    """启动服务"""
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "8080"))
    print(f"🚀 启动文案提取器 WebUI: http://localhost:{port}")
    print(f"📝 API_KEY 配置状态: {'已配置' if os.getenv('API_KEY') else '未配置'}")
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
