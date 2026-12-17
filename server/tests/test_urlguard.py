import asyncio
import socket

import httpx
import pytest

from anime115 import urlguard


def _fake_getaddrinfo(ip: str):
    def inner(host, port, type=0):  # noqa: A002
        family = socket.AF_INET6 if ":" in ip else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (ip, port))]

    return inner


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "ftp://mikanani.me/RSS/1.xml",
        "javascript:alert(1)",
        "https://user:pass@mikanani.me/RSS/1.xml",
        "https://evil.example.com/RSS/1.xml",
        "https://mikanani.me.evil.com/RSS/1.xml",
        "http://127.0.0.1/RSS/1.xml",
        "http://[::1]/RSS/1.xml",
        "file:///etc/passwd",
    ],
)
def test_reject_non_whitelisted(bad, monkeypatch):
    monkeypatch.setattr(urlguard.socket, "getaddrinfo", _fake_getaddrinfo("203.0.113.10"))
    with pytest.raises(urlguard.UrlNotAllowed):
        urlguard.validate_url(bad)


def test_reject_private_resolution(monkeypatch):
    monkeypatch.setattr(urlguard.socket, "getaddrinfo", _fake_getaddrinfo("10.0.0.8"))
    with pytest.raises(urlguard.UrlNotAllowed, match="非公网"):
        urlguard.validate_url("https://mikanani.me/RSS/1.xml")


def test_reject_link_local_resolution(monkeypatch):
    monkeypatch.setattr(urlguard.socket, "getaddrinfo", _fake_getaddrinfo("169.254.169.254"))
    with pytest.raises(urlguard.UrlNotAllowed):
        urlguard.validate_url("https://mikanani.me/RSS/1.xml")


def test_allow_public_whitelisted(monkeypatch):
    monkeypatch.setattr(urlguard.socket, "getaddrinfo", _fake_getaddrinfo("1.1.1.1"))
    assert urlguard.validate_url("https://mikanani.me/RSS/2.xml") == "mikanani.me"
    assert urlguard.validate_url("https://sub.mikanani.me/RSS/2.xml") == "sub.mikanani.me"


def test_extra_hosts_via_env(monkeypatch):
    monkeypatch.setenv("ANIME115_RSS_HOSTS", "mirror.example.org")
    monkeypatch.setattr(urlguard.socket, "getaddrinfo", _fake_getaddrinfo("1.1.1.1"))
    assert "mirror.example.org" in urlguard.allowed_hosts()
    assert urlguard.validate_url("https://mirror.example.org/rss.xml") == "mirror.example.org"


def test_safe_get_blocks_redirect_to_metadata_ip(monkeypatch):
    monkeypatch.setattr(urlguard.socket, "getaddrinfo", _fake_getaddrinfo("1.1.1.1"))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "mikanani.me":
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})
        return httpx.Response(200, content=b"secret")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await urlguard.safe_get(client, "https://mikanani.me/RSS/1.xml")

    with pytest.raises(urlguard.UrlNotAllowed):
        asyncio.run(run())


def test_safe_get_follows_allowed_redirect(monkeypatch):
    monkeypatch.setattr(urlguard.socket, "getaddrinfo", _fake_getaddrinfo("1.1.1.1"))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/old":
            return httpx.Response(301, headers={"Location": "https://mikanani.me/new"})
        return httpx.Response(200, content=b"<rss/>")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await urlguard.safe_get(client, "https://mikanani.me/old")

    resp, final = asyncio.run(run())
    assert resp.status_code == 200
    assert final == "https://mikanani.me/new"