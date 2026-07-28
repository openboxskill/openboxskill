from __future__ import annotations

from email.message import Message

import pytest

from tools import web_tool


class _Response:
    def __init__(
        self,
        url: str,
        *,
        status: int = 200,
        location: str | None = None,
        body: bytes = b"ok",
    ) -> None:
        self._url = url
        self.status = status
        self._body = body
        self._bigbox_url = url
        self._bigbox_peer = "93.184.216.34"
        self.headers = Message()
        self.headers["Content-Type"] = "text/plain; charset=utf-8"
        if location:
            self.headers["Location"] = location

    def getcode(self):
        return self.status

    def read(self, _limit):
        return self._body

    def close(self):
        return None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/admin",
        "http://[::1]/admin",
        "http://169.254.169.254/latest/meta-data",
        "http://user:password@example.com/",
        "http://example.com/#fragment",
        "http://%31%32%37.0.0.1/",
    ],
)
def test_private_encoded_and_credential_urls_are_blocked(url):
    with pytest.raises(ValueError):
        web_tool._validate_public_url(url)


def test_dns_rebinding_is_blocked(monkeypatch):
    answers = iter(
        [
            frozenset({"93.184.216.34"}),
            frozenset({"93.184.216.35"}),
        ]
    )
    monkeypatch.setattr(
        web_tool,
        "_resolve_public_addresses",
        lambda _hostname, _port: next(answers),
    )

    with pytest.raises(ValueError, match="Unstable DNS"):
        web_tool._validate_public_url("https://example.com")


def test_redirect_hop_to_private_address_is_blocked(monkeypatch):
    def resolve(hostname, _port):
        address = "127.0.0.1" if hostname == "internal.example" else "93.184.216.34"
        monkeypatch.setattr(
            web_tool.socket,
            "getaddrinfo",
            lambda *_args, **_kwargs: [
                (2, 1, 6, "", (address, 80)),
            ],
        )
        return web_tool._resolve_public_addresses(hostname, 80)

    monkeypatch.setattr(
        web_tool,
        "_open_pinned",
        lambda _url, _addresses, _timeout: _Response(
            "http://public.example/start",
            status=302,
            location="http://internal.example/admin",
        ),
    )
    monkeypatch.setattr(web_tool, "_validate_public_url", lambda url: resolve(url.split("/")[2], 80))

    with pytest.raises(ValueError, match="Private"):
        web_tool.read_web_page("http://public.example/start")


def test_public_redirect_chain_is_revalidated(monkeypatch):
    validated = []
    responses = iter(
        [
            _Response(
                "https://one.example/start",
                status=302,
                location="https://two.example/final",
            ),
            _Response("https://two.example/final", body=b"safe"),
        ]
    )

    def validate(url):
        validated.append(url)
        return frozenset({"93.184.216.34"})

    monkeypatch.setattr(web_tool, "_validate_public_url", validate)
    monkeypatch.setattr(
        web_tool,
        "_open_pinned",
        lambda _url, _addresses, _timeout: next(responses),
    )

    assert web_tool.read_web_page("https://one.example/start") == "safe"
    assert "https://two.example/final" in validated
    assert len(validated) >= 4
