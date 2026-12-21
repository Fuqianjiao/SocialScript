"""小红书视频解析与文案提取。"""

import json
import os
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

import requests

from .douyin import DouyinProcessor
from .network import MAX_DOWNLOAD_BYTES, XHS_HOSTS, XHS_MEDIA, safe_get


XHS_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Referer": "https://www.xiaohongshu.com/",
}

DOWNLOAD_CHUNK_SIZE = 256 * 1024
DOWNLOAD_MAX_ATTEMPTS = 4
DOWNLOAD_RETRY_BACKOFF = 1


def _normalize_cookie(cookie: str) -> str:
    value = (cookie or os.getenv("XIAOHONGSHU_COOKIE", "")).strip()
    if value.lower().startswith("cookie:"):
        value = value.split(":", 1)[1].strip()
    return " ".join(value.splitlines()).strip()


class XiaohongshuProcessor(DouyinProcessor):
    """复用下载后处理和 ASR，只替换小红书解析及下载请求头。"""

    def __init__(self, api_key: str = "", model: str | None = None,
                 xiaohongshu_cookie: str = ""):
        super().__init__(api_key=api_key, model=model)
        self.xiaohongshu_cookie = _normalize_cookie(xiaohongshu_cookie)

    @classmethod
    def _note_target_from_url(cls, value: str) -> tuple[str, dict[str, str]] | None:
        """从小红书地址或登录回跳参数中提取笔记 ID 和访问参数。"""
        parsed = urlparse(value)
        host = (parsed.hostname or "").lower()
        if not (host == "xiaohongshu.com" or host.endswith(".xiaohongshu.com")):
            return None

        query = parse_qs(parsed.query)
        path_match = re.search(r"/(?:explore|discovery/item)/([0-9a-f]+)", parsed.path, re.I)
        note_id = path_match.group(1) if path_match else (query.get("target_note_id") or [""])[0]
        if re.fullmatch(r"[0-9a-f]+", note_id, re.I):
            params = {
                key: query[key][0]
                for key in ("xsec_token", "xsec_source")
                if query.get(key)
            }
            return note_id, params

        for key in ("redirectPath", "redirect_path", "redirect_uri"):
            for nested_url in query.get(key, []):
                target = cls._note_target_from_url(nested_url)
                if target:
                    return target
        return None

    def _resolve_note(self, share_text: str) -> tuple[str, str]:
        urls = re.findall(r"https?://[^\s]+", share_text)
        if not urls:
            raise ValueError("未找到有效的小红书分享链接")
        share_url = urls[0].rstrip("，。；、)）]】")
        host = urlparse(share_url).hostname or ""
        if not (host == "xiaohongshu.com" or host.endswith(".xiaohongshu.com")
                or host in {"xhslink.com", "xhslink.cn"}):
            raise ValueError("仅支持 xiaohongshu.com、xhslink.com 或 xhslink.cn 链接")

        headers = dict(XHS_HEADERS)
        if self.xiaohongshu_cookie:
            headers["Cookie"] = self.xiaohongshu_cookie
        response = safe_get(requests.get, share_url, XHS_HOSTS, headers=headers, timeout=20)
        response.raise_for_status()

        candidates = [share_url]
        for redirect_response in [*response.history, response]:
            candidates.append(redirect_response.url)
            location = redirect_response.headers.get("location")
            if location:
                candidates.append(urljoin(redirect_response.url, location))

        target = next(
            (result for candidate in candidates
             if (result := self._note_target_from_url(candidate))),
            None,
        )
        if not target:
            raise ValueError("没有从小红书分享链接中解析到笔记 ID")
        note_id, params = target

        detail_url = f"https://www.xiaohongshu.com/explore/{note_id}"
        if params:
            detail_url += "?" + urlencode(params)
        return note_id, detail_url

    @staticmethod
    def _initial_state(page_html: str) -> dict:
        match = re.search(
            r"<script>window\.__INITIAL_STATE__=(.*?)</script>",
            page_html,
            flags=re.DOTALL,
        )
        if not match:
            raise ValueError("小红书页面没有返回笔记数据，可能需要更新 Cookie")
        # script 元素属于 raw-text，里面的 HTML 实体不能做 html.unescape。
        # 笔记正文可能包含 &quot; 等文本，反解码后会生成未转义引号，
        # 导致原本合法的 JSON 在正文位置解析失败。
        payload = match.group(1).strip().removesuffix(";").rstrip()
        # 小红书部分 store 会把空集合直接序列化成 JavaScript 表达式。
        # 这些字段与笔记解析无关，但会令标准 JSON 解析器失败。
        payload = re.sub(r"new\s+Map\s*\(\s*\[\s*\]\s*\)", "{}", payload)
        payload = re.sub(r"new\s+Set\s*\(\s*\[\s*\]\s*\)", "[]", payload)
        payload = re.sub(r'(?<!["\w])undefined(?!["\w])', "null", payload)
        return json.loads(payload)

    @staticmethod
    def _video_streams(note: dict):
        stream = (
            note.get("video", {})
            .get("media", {})
            .get("stream", {})
        )
        preferred_groups = ["h264", "h265", "av1"]
        stream_groups = preferred_groups + [
            key for key in stream if key not in preferred_groups
        ]
        for codec in stream_groups:
            items = stream.get(codec) or []
            if not isinstance(items, list):
                continue
            items = sorted(
                (item for item in items if isinstance(item, dict)),
                key=lambda item: bool(item.get("defaultStream")),
                reverse=True,
            )
            yield from items

    @staticmethod
    def _stream_urls(item: dict):
        backups = item.get("backupUrls")
        yield from (url for url in [item.get("masterUrl"),
                                    *(backups if isinstance(backups, list) else [])]
                    if isinstance(url, str) and url)

    @staticmethod
    def _audio_priority(item: dict) -> int:
        channels = item.get("audioChannels")
        bitrate = item.get("audioBitrate")
        codec = item.get("audioCodec")
        try:
            if float(channels or 0) > 0 or float(bitrate or 0) > 0:
                return 0
        except (TypeError, ValueError):
            pass
        if isinstance(codec, str) and codec.strip().lower() not in {"", "none", "unknown", "null"}:
            return 0
        if channels in (0, "0") or bitrate in (0, "0"):
            return 2
        return 1

    @classmethod
    def _pick_video_url(cls, note: dict) -> str:
        return next((url for item in cls._video_streams(note) for url in cls._stream_urls(item)), "")

    @classmethod
    def _spoken_video_urls(cls, note: dict) -> list[str]:
        streams = sorted(cls._video_streams(note), key=cls._audio_priority)
        variants = [list(cls._stream_urls(item)) for item in streams]
        # 同一变体的 CDN 备用地址往往是同一个文件，先探测不同变体。
        urls = [urls[0] for urls in variants if urls]
        urls.extend(url for group in variants for url in group[1:])
        return list(dict.fromkeys(urls))[:3]

    def parse_share_url(self, share_text: str) -> dict:
        if not self.xiaohongshu_cookie:
            raise ValueError("请先在解析配置中填写小红书 Cookie")

        note_id, detail_url = self._resolve_note(share_text)
        headers = {**XHS_HEADERS, "Cookie": self.xiaohongshu_cookie}
        response = safe_get(requests.get, detail_url, XHS_HOSTS, headers=headers, timeout=20)
        response.raise_for_status()
        state = self._initial_state(response.text)

        note_map = state.get("note", {}).get("noteDetailMap", {})
        note = (note_map.get(note_id) or {}).get("note") or {}
        if not note:
            server_info = state.get("note", {}).get("serverRequestInfo", {})
            message = server_info.get("errMsg") or "登录态无效或该笔记暂时无法查看"
            raise ValueError(f"小红书笔记解析失败：{message}")

        video_url = self._pick_video_url(note)
        images = note.get("imageList") or []
        first = images[0] if images else {}
        cover_url = first.get("urlDefault") or first.get("urlPre") or ""
        if not cover_url:
            infos = first.get("infoList") or []
            cover_url = next((i.get("url") for i in infos if i.get("url")), "")
        title = (note.get("title") or note.get("desc") or f"xiaohongshu_{note_id}").strip()
        title = re.sub(r'[\\/:*?"<>|]', "_", title)
        return {
            "url": video_url,
            "cover_url": cover_url,
            "spoken_video_urls": self._spoken_video_urls(note),
            "title": title,
            "video_id": note_id,
            "platform": "xiaohongshu",
            "body_text": note.get("desc") or "",
            "display_title": note.get("title") or "",
            "author": note.get("user") or {},
            "content_type": "video" if video_url or note.get("type") == "video" else "image",
        }

    def download_video(self, video_info: dict, output_dir: Path | None = None,
                       show_progress: bool = True) -> Path:
        output_dir = Path(output_dir) if output_dir else self.temp_dir
        output_dir.mkdir(parents=True, exist_ok=True)
        filepath = output_dir / f"{video_info['video_id']}.mp4"
        base_headers = dict(XHS_HEADERS)
        expected_size: int | None = None
        last_error: Exception | None = None

        for attempt in range(1, DOWNLOAD_MAX_ATTEMPTS + 1):
            downloaded = filepath.stat().st_size if filepath.exists() else 0
            headers = dict(base_headers)
            if downloaded:
                headers["Range"] = f"bytes={downloaded}-"

            try:
                with safe_get(
                    requests.get, video_info["url"], XHS_MEDIA, headers=headers,
                    stream=True, timeout=(20, 120)
                ) as response:
                    response.raise_for_status()
                    content_type = response.headers.get("content-type", "").lower()
                    if "text/html" in content_type:
                        raise ValueError("小红书视频地址已过期，请重新解析后再试")

                    range_start = self._content_range_start(
                        response.headers.get("content-range", "")
                    )
                    can_resume = downloaded > 0 and response.status_code == 206 \
                        and range_start == downloaded
                    if downloaded > 0 and not can_resume:
                        downloaded = 0

                    expected_size = self._expected_download_size(
                        response.headers, downloaded if can_resume else 0
                    ) or expected_size
                    if expected_size and expected_size > MAX_DOWNLOAD_BYTES:
                        raise ValueError("视频超过 256 MiB 下载限制")
                    mode = "ab" if can_resume else "wb"
                    with open(filepath, mode) as output:
                        for chunk in response.iter_content(chunk_size=DOWNLOAD_CHUNK_SIZE):
                            if chunk:
                                if output.tell() + len(chunk) > MAX_DOWNLOAD_BYTES:
                                    raise ValueError("视频超过 256 MiB 下载限制")
                                output.write(chunk)

                actual_size = filepath.stat().st_size
                if expected_size is not None and actual_size != expected_size:
                    raise requests.exceptions.ChunkedEncodingError(
                        f"下载文件不完整：已下载 {actual_size} 字节，预期 {expected_size} 字节"
                    )
                if actual_size == 0:
                    raise ValueError("小红书视频下载结果为空")
                return filepath
            except ValueError:
                raise
            except requests.exceptions.RequestException as exc:
                last_error = exc
                if attempt < DOWNLOAD_MAX_ATTEMPTS:
                    time.sleep(DOWNLOAD_RETRY_BACKOFF * attempt)

        downloaded = filepath.stat().st_size if filepath.exists() else 0
        raise ValueError(
            f"小红书视频下载中断，已自动重试 {DOWNLOAD_MAX_ATTEMPTS} 次"
            f"（已下载 {downloaded} 字节）。请检查网络后重新提取；"
            "若仍失败，视频地址可能已过期。"
        ) from last_error

    @staticmethod
    def _content_range_start(content_range: str) -> int | None:
        match = re.match(r"bytes\s+(\d+)-\d+/(?:\d+|\*)", content_range, re.I)
        return int(match.group(1)) if match else None

    @staticmethod
    def _expected_download_size(headers, offset: int = 0) -> int | None:
        content_range = headers.get("content-range", "")
        match = re.match(r"bytes\s+\d+-\d+/(\d+)", content_range, re.I)
        if match:
            return int(match.group(1))
        content_length = headers.get("content-length")
        if content_length and content_length.isdigit():
            return offset + int(content_length)
        return None


def get_xiaohongshu_video_info(share_link: str, xiaohongshu_cookie: str) -> dict:
    return XiaohongshuProcessor(xiaohongshu_cookie=xiaohongshu_cookie).parse_share_url(share_link)


def extract_xiaohongshu_text(share_link: str, api_key: str, model: str,
                             xiaohongshu_cookie: str) -> dict:
    processor = XiaohongshuProcessor(
        api_key=api_key,
        model=model,
        xiaohongshu_cookie=xiaohongshu_cookie,
    )
    video_info = processor.parse_share_url(share_link)
    video_path = processor.download_video(video_info, show_progress=False)
    audio_path = processor.extract_audio(video_path, show_progress=False)
    text = processor.extract_text_from_audio(audio_path, show_progress=False)
    return {"video_info": video_info, "text": text, "output_path": None}
