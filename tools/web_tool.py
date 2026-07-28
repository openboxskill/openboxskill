"""Safe reader for user-supplied public web pages."""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlparse

MAX_REDIRECTS = 5
MAX_RESPONSE_BYTES = 1_000_000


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


def _resolve_public_addresses(hostname: str, port: int) -> frozenset[str]:
    addresses = frozenset(
        str(ipaddress.ip_address(result[4][0]))
        for result in socket.getaddrinfo(
            hostname,
            port,
            type=socket.SOCK_STREAM,
        )
    )
    if not addresses:
        raise ValueError("URL hostname did not resolve")
    if any(not ipaddress.ip_address(address).is_global for address in addresses):
        raise ValueError("Private and local network addresses are blocked")
    return addresses


def _validate_public_url(url: str) -> frozenset[str]:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Only public http/https URLs are supported")
    if parsed.username or parsed.password or parsed.fragment:
        raise ValueError("URL credentials and fragments are blocked")
    if "%" in parsed.hostname:
        raise ValueError("Encoded hostnames are blocked")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise ValueError("Invalid URL port") from exc
    first = _resolve_public_addresses(parsed.hostname, port)
    second = _resolve_public_addresses(parsed.hostname, port)
    if first != second:
        raise ValueError("Unstable DNS resolution is blocked")
    return first


def _open_pinned(
    url: str,
    approved_addresses: frozenset[str],
    timeout: int,
):
    """Connect only to a prevalidated IP while preserving Host and TLS SNI."""
    parsed = urlparse(url)
    hostname = parsed.hostname
    if hostname is None:
        raise ValueError("URL hostname is required")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    default_port = 443 if parsed.scheme == "https" else 80
    host_header = hostname if port == default_port else f"{hostname}:{port}"
    target = parsed.path or "/"
    if parsed.query:
        target = f"{target}?{parsed.query}"
    last_error: OSError | ssl.SSLError | None = None
    for address in sorted(approved_addresses):
        connection = http.client.HTTPConnection(hostname, port, timeout=timeout)
        try:
            network_socket = socket.create_connection((address, port), timeout)
            if parsed.scheme == "https":
                network_socket = ssl.create_default_context().wrap_socket(
                    network_socket,
                    server_hostname=hostname,
                )
            connection.sock = network_socket
            connection.request(
                "GET",
                target,
                headers={
                    "Host": host_header,
                    "User-Agent": "Bigbox-AI-Agent/0.8",
                    "Connection": "close",
                },
            )
            response = connection.getresponse()
            response._bigbox_url = url
            response._bigbox_peer = address
            return response
        except (OSError, ssl.SSLError) as exc:
            last_error = exc
            connection.close()
    raise ValueError("Unable to connect to a validated public address") from last_error


def _response_location(response: Any) -> str | None:
    status = getattr(response, "status", None) or response.getcode()
    if status not in {301, 302, 303, 307, 308}:
        return None
    return response.headers.get("Location")


def read_web_page(url: str, max_characters: int = 12_000) -> str:
    """Read visible text while validating DNS and every redirect hop."""
    current_url = url
    response = None
    for redirect_count in range(MAX_REDIRECTS + 1):
        approved_addresses = _validate_public_url(current_url)
        response = _open_pinned(current_url, approved_addresses, 20)
        peer = getattr(response, "_bigbox_peer", None)
        if peer not in approved_addresses:
            response.close()
            raise ValueError("Connected peer did not match the validated address")
        location = _response_location(response)
        if location is None:
            status = getattr(response, "status", None) or response.getcode()
            if int(status) >= 400:
                response.close()
                raise ValueError(f"Web request failed with HTTP {status}")
            break
        response.close()
        if redirect_count >= MAX_REDIRECTS:
            raise ValueError("Too many redirects")
        current_url = urljoin(current_url, location)
        _validate_public_url(current_url)
    if response is None:
        raise ValueError("Web request produced no response")

    with response:
        final_url = getattr(response, "_bigbox_url", current_url)
        final_addresses = _validate_public_url(final_url)
        if not final_addresses.intersection(approved_addresses):
            raise ValueError("Final response address does not match validated DNS")
        content_type = response.headers.get_content_type()
        if content_type not in {"text/html", "text/plain", "application/json"}:
            raise ValueError(f"Unsupported web content type: {content_type}")
        raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("Web response exceeds the maximum size")
        charset = response.headers.get_content_charset() or "utf-8"
    text = raw.decode(charset, errors="replace")
    if content_type == "text/html":
        parser = _TextExtractor()
        parser.feed(text)
        text = "\n".join(parser.parts)
    return text[: max(0, min(int(max_characters), MAX_RESPONSE_BYTES))]
