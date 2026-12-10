"""Internet fetch/search helpers."""

from __future__ import annotations

from cad_orchestrator.runtime import net


def test_bot_block_detection():
    assert net._looks_like_bot_block(403, "text/html", "<title>Just a moment...</title> cf-ray")
    assert not net._looks_like_bot_block(200, "text/html", "<html><body>PL-259 datasheet</body></html>")


def test_seed_urls_prefer_open_sources():
    seeds = net._spec_seed_urls("Amphenol PL-259 datasheet")
    urls = [s["url"] for s in seeds]
    assert any("alldatasheet.com" in u for u in urls)
    # Distributor search pages are last-resort and labeled as often blocked
    blockedish = [s for s in seeds if "mouser.com" in s["url"] or "digikey.com" in s["url"]]
    for s in blockedish:
        assert "block" in s["snippet"].lower() or "bot" in s["snippet"].lower()


def test_web_fetch_example(monkeypatch):
    class _Resp:
        status_code = 200
        headers = {"content-type": "text/html; charset=utf-8"}
        text = "<html><body><h1>Hello</h1><p>World</p></body></html>"
        content = text.encode()
        url = "https://example.com/"

    class _Client:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url):
            return _Resp()

    monkeypatch.setattr(net.httpx, "Client", _Client)
    out = net.web_fetch("https://example.com/", save=False, max_chars=500)
    assert out["ok"] is True
    assert "Hello" in (out.get("text") or "")


def test_web_fetch_cloudflare_is_failure(monkeypatch):
    class _Resp:
        status_code = 403
        headers = {"content-type": "text/html"}
        text = "<!DOCTYPE html><html><head><title>Just a moment...</title></head></html>"
        content = text.encode()
        url = "https://www.digikey.com/x"

    class _Client:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url):
            return _Resp()

    monkeypatch.setattr(net.httpx, "Client", _Client)
    out = net.web_fetch("https://www.digikey.com/x", save=False)
    assert out["ok"] is False
    assert any("bot" in e.lower() or "403" in e or "cloudflare" in e.lower() for e in out["errors"])
