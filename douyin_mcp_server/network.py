"""约束提取请求及每次跳转的访问范围。"""
from urllib.parse import urljoin, urlsplit

import requests

DOUYIN_HOSTS = ("douyin.com", "iesdouyin.com")
XHS_HOSTS = ("xiaohongshu.com", "xhslink.com", "xhslink.cn")
DOUYIN_MEDIA = DOUYIN_HOSTS + ("douyinvod.com", "bytecdn.cn", "bytecdn.com", "byteimg.com", "iesdouyinvod.com", "douyinpic.com", "zjcdn.com")
XHS_MEDIA = ("xhscdn.com", "xiaohongshu.com")
MAX_DOWNLOAD_BYTES = 256 * 1024 * 1024


def safe_get(get, url, domains, *, headers, **options):
    history = []
    request_headers = dict(headers)
    for _ in range(9):
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if (parsed.scheme not in ("http", "https") or parsed.username is not None
                or parsed.port not in (None, 443 if parsed.scheme == "https" else 80)
                or not any(host == d or host.endswith("." + d) for d in domains)):
            raise ValueError("请求地址不在允许的平台域名范围")
        if parsed.scheme != "https" or any(host == d or host.endswith("." + d)
                                          for d in ("xhslink.cn", "xhslink.com")):
            request_headers.pop("Cookie", None)
        response = get(url, headers=request_headers, allow_redirects=False, **options)
        if not response.is_redirect:
            response.history = history
            return response
        target = urljoin(url, response.headers["location"])
        if urlsplit(target).hostname != host:
            request_headers.pop("Cookie", None)
        history.append(response)
        response.close()
        url = target
    raise requests.TooManyRedirects("平台链接跳转次数过多")
