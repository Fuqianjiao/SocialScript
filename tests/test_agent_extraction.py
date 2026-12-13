import asyncio
import json
import sys
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from douyin_mcp_server import cli, extraction, server
from douyin_mcp_server.douyin import NoAudioError
from douyin_mcp_server.network import DOUYIN_HOSTS, safe_get
from web.app import app


@pytest.mark.parametrize("platform,url,processor_name", [
    ("douyin", "https://v.douyin.com/test/", "DouyinProcessor"),
    ("xiaohongshu", "https://xhslink.com/o/test", "XiaohongshuProcessor"),
])
def test_agent_entrypoints_share_result(monkeypatch, capsys, tmp_path,
                                        platform, url, processor_name):
    monkeypatch.setenv("API_KEY", "test")
    monkeypatch.setenv("XIAOHONGSHU_COOKIE", "test=1")
    processor = Mock(temp_dir=tmp_path / "work")
    processor.parse_share_url.return_value = dict(
        video_id="123", url="https://example.com/video.mp4", title="标题",
        body_text="发布者正文 / #话题"
    )
    processor.extract_text_from_audio.return_value = "音频口播"
    monkeypatch.setattr(extraction, processor_name, Mock(return_value=processor))
    client = TestClient(app)
    response = client.post("/api/v1/extract", json={"url": url})
    assert response.status_code == 200
    http = response.json()
    assert http["success"]
    assert http["platform"] == platform
    assert http["body_text"] == "发布者正文 / #话题"
    assert http["spoken_text"] == "音频口播"
    assert asyncio.run(server.extract_social_content(url)) == http
    monkeypatch.setattr(sys, "argv", ["socialscript", "extract", url])
    assert cli.main() == 0
    assert json.loads(capsys.readouterr().out) == http
    old_web = client.post("/api/video/extract", json={"url": url}).json()
    assert old_web["success"] and old_web["text"] == http["spoken_text"]
    if platform == "douyin":
        assert asyncio.run(server.extract_douyin_text(url)) == http["spoken_text"]


def test_metadata_and_partial_failure(monkeypatch, tmp_path):
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    processor = Mock(temp_dir=tmp_path / "work")
    processor.parse_share_url.return_value = dict(
        video_id="123", url="https://example.com/video.mp4", title="标题", body_text="正文"
    )
    monkeypatch.setattr(extraction, "DouyinProcessor", Mock(return_value=processor))
    url = "https://www.douyin.com/video/123"
    assert extraction.extract_content(url, "metadata")["success"]
    result = extraction.extract_content(url)
    assert result["error"]["code"] == "ASR_KEY_REQUIRED"
    assert result["body_text"] == "正文"
    processor.download_video.assert_not_called()
    processor.parse_share_url.return_value["url"] = ""
    assert extraction.extract_content(url)["success"]
    assert extraction.extract_content(url, "spoken")["error"]["code"] == "NO_VIDEO"


def test_disallowed_redirect_stops_before_request():
    response = Mock(is_redirect=True, headers={"location": "https://example.com/"})
    get = Mock(return_value=response)
    with pytest.raises(ValueError, match="允许"):
        safe_get(get, "https://v.douyin.com/test/", DOUYIN_HOSTS, headers={})
    get.assert_called_once()


def test_legacy_mcp_metadata_runs_sync_parser_off_event_loop(monkeypatch):
    async def parser_step():
        return None

    def extract(*args, **kwargs):
        asyncio.run(parser_step())
        return {"success": True, "content_id": "123", "body_text": "正文",
                "media": {"download_url": "https://v.douyinvod.com/test.mp4"}}

    monkeypatch.setattr(server, "extract_content", extract)
    for tool in (server.parse_douyin_video_info, server.get_douyin_download_link):
        result = json.loads(asyncio.run(tool("https://www.douyin.com/video/123")))
        assert result["status"] == "success"


@pytest.mark.parametrize("second_has_audio", [True, False])
def test_xiaohongshu_retries_only_after_no_audio(monkeypatch, tmp_path, second_has_audio):
    urls = ["https://video.xhscdn.com/a", "https://video.xhscdn.com/b"]
    processor = Mock(temp_dir=tmp_path / "work")
    processor.parse_share_url.return_value = dict(
        video_id="123", url=urls[0], spoken_video_urls=urls, title="标题", body_text="正文"
    )
    video = tmp_path / "video.mp4"
    def download(info, **kwargs):
        assert not video.exists()
        video.touch()
        return video

    processor.download_video.side_effect = download
    processor.extract_audio.side_effect = [
        NoAudioError(), tmp_path / "audio.mp3" if second_has_audio else NoAudioError()
    ]
    processor.extract_text_from_audio.return_value = "口播"
    monkeypatch.setattr(extraction, "XiaohongshuProcessor", Mock(return_value=processor))
    result = extraction.extract_content(
        "https://www.xiaohongshu.com/explore/123", api_key="test", xiaohongshu_cookie="test=1"
    )
    assert [call.args[0]["url"] for call in processor.download_video.call_args_list] == urls
    assert result["body_text"] == "正文"
    if second_has_audio:
        assert result["success"] and result["spoken_text"] == "口播"
    else:
        assert result["error"]["code"] == "NO_AUDIO"
        processor.extract_text_from_audio.assert_not_called()
