"""Safe reader for user-supplied public web pages."""

from __future__ import annotations

import ipaddress
import socket
from html.parser import HTMLParser
from urllib.parse import urlparse
from urllib.request import Request, urlopen


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._ignored_depth = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in {"script", "style", "noscript"}:
            self._ignored_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript"} and self._ignored_depth:
            self._ignored_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self._ignored_depth and data.strip():
            self.parts.append(data.strip())


def _validate_public_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Only public http/https URLs are supported")
    for result in socket.getaddrinfo(parsed.hostname, parsed.port or 443):
        address = ipaddress.ip_address(result[4][0])
        if not address.is_global:
            raise ValueError("Private and local network addresses are blocked")


def read_web_page(url: str, max_characters: int = 12_000) -> str:
    """Read visible text from a public web page URL."""
    _validate_public_url(url)
    request = Request(
        url,
        headers={"User-Agent": "Bigbox-AI-Agent/0.1"},
    )
    with urlopen(request, timeout=20) as response:
        content_type = response.headers.get_content_type()
        if content_type not in {"text/html", "text/plain", "application/json"}:
            raise ValueError(f"Unsupported web content type: {content_type}")
        raw = response.read(1_000_000)
        charset = response.headers.get_content_charset() or "utf-8"
    text = raw.decode(charset, errors="replace")
    if content_type == "text/html":
        parser = _TextExtractor()
        parser.feed(text)
        text = "\n".join(parser.parts)
    return text[:max_characters]

