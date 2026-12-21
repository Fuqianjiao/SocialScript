"""CLI、HTTP 和 MCP 共用的内容提取流程。"""
import os
import re
import shutil
from typing import Literal
from urllib.parse import urlsplit

from .douyin import DouyinProcessor, NoAudioError
from .xiaohongshu import XiaohongshuProcessor

ExtractMode = Literal["metadata", "spoken", "all"]
PLATFORMS = {
    "douyin": ("douyin.com", "iesdouyin.com"),
    "xiaohongshu": ("xiaohongshu.com", "xhslink.com", "xhslink.cn"),
}


def extract_content(url: str, extract_mode: ExtractMode = "all", *,
                    api_key: str = "", model: str | None = None,
                    douyin_cookie: str = "", xiaohongshu_cookie: str = "",
                    context: str | None = None, siliconflow_only: bool = False,
                    required_platform: str | None = None) -> dict:
    result = dict(success=False, platform=None, content_type=None, content_id=None,
                  source_url=None, canonical_url=None, title=None, body_text=None,
                  spoken_text=None, author=None, media=None, warnings=[], error=None)

    def fail(code: str, message: str) -> dict:
        result["error"] = {"code": code, "message": message}
        return result

    match = re.search(r'https?://[^\s<>"，。；、（）【】]+', url, re.I)
    if not match:
        return fail("INVALID_URL", "未找到有效的分享链接")
    share_url = match.group().rstrip("),];")
    try:
        parsed = urlsplit(share_url)
        host = parsed.hostname or ""
        if parsed.username is not None or parsed.port not in (None, 443, 80):
            return fail("INVALID_URL", "分享链接包含不支持的凭据或端口")
    except ValueError:
        return fail("INVALID_URL", "分享链接格式无效")
    platform = next((name for name, domains in PLATFORMS.items()
                     if any(host == d or host.endswith("." + d) for d in domains)), None)
    if not platform or (required_platform and platform != required_platform):
        return fail("UNSUPPORTED_PLATFORM", "仅支持抖音和小红书分享链接")

    result.update(platform=platform, source_url=parsed._replace(query="", fragment="").geturl())
    cookie = (xiaohongshu_cookie or os.getenv("XIAOHONGSHU_COOKIE", "")) if platform == "xiaohongshu" else (
        douyin_cookie or os.getenv("DOUYIN_COOKIE", ""))
    if platform == "xiaohongshu" and not cookie.strip():
        return fail("COOKIE_REQUIRED", "请配置小红书 Cookie")
    key = api_key or os.getenv("API_KEY", "")
    dashscope_key = "" if siliconflow_only or key else os.getenv("DASHSCOPE_API_KEY", "")
    if platform == "xiaohongshu":
        processor = XiaohongshuProcessor(key, model, cookie)
    else:
        processor = DouyinProcessor(key, model=model, douyin_cookie=cookie)
    stage = "PARSE_FAILED"
    try:
        info = processor.parse_share_url(share_url)
        content_id = info["video_id"]
        kind = info.get("content_type", "video" if info["url"] else "image")
        if platform == "douyin":
            path = "video" if kind == "video" else "note"
            canonical = f"https://www.douyin.com/{path}/{content_id}"
        else:
            canonical = f"https://www.xiaohongshu.com/explore/{content_id}"
        author = info.get("author") or {}
        result.update(content_id=content_id, content_type=kind, canonical_url=canonical,
                      title=info.get("display_title") or info["title"],
                      author={"name": author.get("nickname"),
                              "id": author.get("uid") or author.get("userId")},
                      media={"download_url": info["url"] or None, "cover_url": info.get("cover_url") or None, "duration_seconds": None})
        if extract_mode != "spoken":
            result["body_text"] = info.get("body_text", "")
        if extract_mode != "metadata":
            if not info["url"]:
                if kind == "image" and extract_mode == "all":
                    result["warnings"].append("图文作品无视频口播")
                    result["success"] = True
                    return result
                return fail("NO_VIDEO", "作品没有可转写的视频")
            if not (key or dashscope_key):
                return fail("ASR_KEY_REQUIRED", "请配置语音识别 API Key")
            candidates = info.get("spoken_video_urls") or [info["url"]]
            for index, media_url in enumerate(candidates):
                stage = "DOWNLOAD_FAILED"
                video = processor.download_video({**info, "url": media_url}, show_progress=False)
                stage = "AUDIO_FAILED"
                try:
                    audio = processor.extract_audio(video, show_progress=False)
                except NoAudioError:
                    if index == len(candidates) - 1:
                        raise
                    video.unlink()
                else:
                    break
            stage = "ASR_FAILED"
            if dashscope_key:
                from .asr_module import create_asr_instance

                recognized = create_asr_instance(
                    dashscope_key, model or "qwen3-asr-flash"
                ).recognize_file(file_path=audio, context="\n".join(
                    filter(None, [context, f"视频标题: {info['title']}"])
                ), enable_lid=True, enable_itn=False)
                if not recognized["success"]:
                    return fail(stage, "百炼语音识别失败")
                result["spoken_text"] = recognized.get("text") or ""
            else:
                result["spoken_text"] = processor.extract_text_from_audio(audio, show_progress=False) or ""
        result["success"] = True
        return result
    except Exception as exc:
        message = str(exc)
        if isinstance(exc, NoAudioError):
            return fail("NO_AUDIO", "视频没有可用音轨")
        if stage == "PARSE_FAILED" and platform == "douyin" and not cookie and "Cookie" in message:
            return fail("COOKIE_REQUIRED", "请配置抖音 Cookie")
        return fail(stage, {"PARSE_FAILED": "作品解析失败，请检查链接、网络和平台登录状态",
                            "DOWNLOAD_FAILED": "视频下载失败",
                            "AUDIO_FAILED": "音频提取失败",
                            "ASR_FAILED": "语音识别失败，请检查服务配置"}[stage])
    finally:
        shutil.rmtree(processor.temp_dir, ignore_errors=True)
