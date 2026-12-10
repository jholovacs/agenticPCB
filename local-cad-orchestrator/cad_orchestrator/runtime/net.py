"""Internet access for datasheets / specifications (httpx)."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlparse

import httpx

from cad_orchestrator.projects.manager import get_active_project, projects_root
from cad_orchestrator.runtime.fetch_blacklist import (
    is_host_blacklisted,
    record_fetch_failure,
)

# Browser-like UA — many datasheet/distributor hosts reject library defaults.
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)
_ACCEPT = (
    "text/html,application/xhtml+xml,application/xml;q=0.9,"
    "application/pdf,*/*;q=0.8"
)
_FETCH_TIMEOUT = httpx.Timeout(connect=10.0, read=25.0, write=25.0, pool=10.0)
_SEARCH_TIMEOUT = httpx.Timeout(connect=8.0, read=20.0, write=20.0, pool=8.0)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._chunks: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "noscript", "svg"}:
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript", "svg"} and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        text = data.strip()
        if text:
            self._chunks.append(text)

    def text(self) -> str:
        return "\n".join(self._chunks)


def _artifacts_dir() -> Path:
    active = get_active_project()
    if active.get("ok"):
        d = Path(active["paths"]["artifacts"])
    else:
        d = projects_root() / "_downloads" / "artifacts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _ddg_instant(client: httpx.Client, q: str, max_results: int) -> list[dict[str, str]]:
    """DuckDuckGo Instant Answer API (JSON) — good for known parts / RelatedTopics."""
    from urllib.parse import unquote

    resp = client.get(
        "https://api.duckduckgo.com/",
        params={"q": q, "format": "json", "no_redirect": "1", "no_html": "1"},
    )
    if resp.status_code != 200:
        return []
    data = resp.json()
    results: list[dict[str, str]] = []
    abstract = (data.get("AbstractText") or "").strip()
    abs_url = (data.get("AbstractURL") or "").strip()
    heading = (data.get("Heading") or q).strip()
    if abstract and abs_url:
        results.append({"title": heading, "url": abs_url, "snippet": abstract[:400]})
    for topic in data.get("RelatedTopics") or []:
        if len(results) >= max_results:
            break
        if isinstance(topic, dict) and topic.get("FirstURL"):
            results.append(
                {
                    "title": re.sub(r"<[^>]+>", "", topic.get("Text") or topic["FirstURL"])[:120],
                    "url": topic["FirstURL"],
                    "snippet": (topic.get("Text") or "")[:400],
                }
            )
        elif isinstance(topic, dict) and topic.get("Topics"):
            for sub in topic["Topics"]:
                if len(results) >= max_results:
                    break
                if sub.get("FirstURL"):
                    results.append(
                        {
                            "title": re.sub(r"<[^>]+>", "", sub.get("Text") or "")[:120],
                            "url": sub["FirstURL"],
                            "snippet": (sub.get("Text") or "")[:400],
                        }
                    )
    # Also surface Answer / Definition URLs when present
    for key in ("Answer", "Definition"):
        text = (data.get(key) or "").strip()
        url = (data.get(f"{key}URL") or "").strip()
        if text and url and len(results) < max_results:
            results.append({"title": key, "url": url, "snippet": text[:400]})
    _ = unquote  # kept for parity with HTML path
    return results[:max_results]


def _ddg_html(client: httpx.Client, q: str, max_results: int) -> list[dict[str, str]]:
    from urllib.parse import parse_qs, unquote, urlparse

    results: list[dict[str, str]] = []
    for url, method in (
        (f"https://html.duckduckgo.com/html/?q={quote_plus(q)}", "get"),
        ("https://html.duckduckgo.com/html/", "post"),
        (f"https://lite.duckduckgo.com/lite/?q={quote_plus(q)}", "get"),
    ):
        try:
            if method == "post":
                resp = client.post(url, data={"q": q})
            else:
                resp = client.get(url)
        except Exception:
            continue
        if resp.status_code not in (200, 202):
            continue
        html = resp.text or ""
        if not html or "challenge" in html.lower()[:500]:
            continue
        for match in re.finditer(
            r'uddg=([^&"]+).*?class="result__a"[^>]*>(.*?)</a>',
            html,
            flags=re.I | re.S,
        ):
            link = unquote(match.group(1))
            title = re.sub(r"<[^>]+>", "", match.group(2)).strip()
            if link.startswith("http"):
                results.append({"title": title, "url": link, "snippet": ""})
            if len(results) >= max_results:
                return results
        for match in re.finditer(
            r'class="result__a" href="([^"]+)"[^>]*>(.*?)</a>',
            html,
            flags=re.I | re.S,
        ):
            href = match.group(1)
            title = re.sub(r"<[^>]+>", "", match.group(2)).strip()
            if "uddg=" in href:
                qs = parse_qs(urlparse(href).query)
                link = unquote(qs.get("uddg", [href])[0])
            else:
                link = href
            if link.startswith("http") and not any(r["url"] == link for r in results):
                results.append({"title": title, "url": link, "snippet": ""})
            if len(results) >= max_results:
                return results
        # lite.duckduckgo.com uses plain <a rel="nofollow">
        for match in re.finditer(
            r'<a[^>]+rel="nofollow"[^>]+href="(https?://[^"]+)"[^>]*>(.*?)</a>',
            html,
            flags=re.I | re.S,
        ):
            link, title = match.group(1), re.sub(r"<[^>]+>", "", match.group(2)).strip()
            if "duckduckgo.com" in link:
                continue
            if not any(r["url"] == link for r in results):
                results.append({"title": title or link, "url": link, "snippet": ""})
            if len(results) >= max_results:
                return results
        if results:
            return results
    return results


def _looks_like_bot_block(status_code: int, ctype: str, body: str) -> bool:
    """Detect Cloudflare / bot interstitial pages that are useless as specs."""
    head = (body or "")[:1500].lower()
    if status_code in {401, 403, 429, 503}:
        if any(
            marker in head
            for marker in (
                "just a moment",
                "cf-ray",
                "cloudflare",
                "attention required",
                "enable javascript",
                "access denied",
                "captcha",
                "bot detection",
            )
        ):
            return True
        if status_code in {403, 429}:
            return True
    if "text/html" in (ctype or "") and any(
        marker in head
        for marker in ("just a moment", "cf-browser-verification", "challenge-platform")
    ):
        return True
    return False


def _client_headers() -> dict[str, str]:
    return {
        "User-Agent": _USER_AGENT,
        "Accept": _ACCEPT,
        "Accept-Language": "en-US,en;q=0.9",
        "Cache-Control": "no-cache",
    }


def _spec_seed_urls(q: str) -> list[dict[str, str]]:
    """Heuristic manufacturer / distributor seed links for common part lookups."""
    token = re.sub(r"[^A-Za-z0-9_-]+", " ", q).strip().split()
    if not token:
        return []
    # Prefer the most part-like token (has digits)
    part = next((t for t in token if re.search(r"\d", t)), token[0])
    # Prefer sources that usually allow scripted fetch; label bot-blocked distributors clearly.
    seeds = [
        (
            "AllDatasheet",
            f"https://www.alldatasheet.com/view.jsp?Searchword={quote_plus(part)}",
            f"Datasheet index for {part} — often yields a direct PDF link; web_fetch this next.",
        ),
        (
            "Octopart",
            f"https://octopart.com/search?q={quote_plus(part)}",
            f"Part search for {part} — open a manufacturer datasheet URL from results.",
        ),
        (
            "Wikipedia",
            f"https://en.wikipedia.org/w/index.php?search={quote_plus(part)}",
            f"Background / connector standards for {part}.",
        ),
        (
            "Digi-Key (often bot-blocked)",
            f"https://www.digikey.com/en/products/result?keywords={quote_plus(part)}",
            "Distributor search — often Cloudflare-blocked; prefer manufacturer PDF URLs instead.",
        ),
        (
            "Mouser (often bot-blocked)",
            f"https://www.mouser.com/c/?q={quote_plus(part)}",
            "Distributor search — often bot-blocked/timeouts; prefer manufacturer PDF URLs instead.",
        ),
    ]
    return [
        {"title": f"{label}: {part}", "url": url, "snippet": snippet}
        for label, url, snippet in seeds
    ]


def _wikipedia_search(client: httpx.Client, q: str, max_results: int) -> list[dict[str, str]]:
    """MediaWiki opensearch — reliable, no key."""
    try:
        resp = client.get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "opensearch",
                "search": q,
                "limit": max(1, min(max_results, 5)),
                "namespace": 0,
                "format": "json",
            },
        )
    except Exception:
        return []
    if resp.status_code != 200:
        return []
    try:
        data = resp.json()
    except Exception:
        return []
    # [query, [titles], [descs], [urls]]
    if not isinstance(data, list) or len(data) < 4:
        return []
    titles, descs, urls = data[1], data[2], data[3]
    out: list[dict[str, str]] = []
    for title, desc, url in zip(titles, descs, urls):
        if not url:
            continue
        out.append(
            {
                "title": str(title),
                "url": str(url),
                "snippet": str(desc or "")[:400],
            }
        )
    return out


def web_search(query: str, max_results: int = 5) -> dict[str, Any]:
    """Search the web for datasheets / specs (no API key; multiple fallbacks)."""
    q = (query or "").strip()
    if not q:
        return {"ok": False, "errors": ["query is empty"]}
    max_results = max(1, min(int(max_results), 10))
    errors: list[str] = []
    results: list[dict[str, str]] = []
    source = "none"

    try:
        with httpx.Client(
            timeout=_SEARCH_TIMEOUT,
            follow_redirects=True,
            headers=_client_headers(),
        ) as client:
            try:
                results = _ddg_instant(client, q, max_results)
                if results:
                    source = "duckduckgo_instant"
            except Exception as exc:  # noqa: BLE001
                errors.append(f"instant: {type(exc).__name__}: {exc}")

            if len(results) < max_results:
                try:
                    html_hits = _ddg_html(client, q, max_results)
                    for hit in html_hits:
                        if not any(r["url"] == hit["url"] for r in results):
                            results.append(hit)
                        if len(results) >= max_results:
                            break
                    if html_hits and source == "none":
                        source = "duckduckgo_html"
                    elif html_hits:
                        source = source + "+html"
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"html: {type(exc).__name__}: {exc}")

            if len(results) < max_results:
                try:
                    wiki = _wikipedia_search(client, q, max_results)
                    for hit in wiki:
                        if not any(r["url"] == hit["url"] for r in results):
                            results.append(hit)
                        if len(results) >= max_results:
                            break
                    if wiki and source == "none":
                        source = "wikipedia"
                    elif wiki:
                        source = source + "+wikipedia"
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"wikipedia: {type(exc).__name__}: {exc}")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"{type(exc).__name__}: {exc}")

    if len(results) < max_results:
        for seed in _spec_seed_urls(q):
            if is_host_blacklisted(seed["url"]):
                continue
            if not any(r["url"] == seed["url"] for r in results):
                results.append(seed)
            if len(results) >= max_results:
                break
        if source == "none":
            source = "seed_urls"
        else:
            source = source + "+seeds"

    # Drop any hits that point at already-blacklisted hosts
    filtered = [r for r in results if not is_host_blacklisted(r.get("url") or "")]
    dropped = len(results) - len(filtered)
    results = filtered

    return {
        "ok": bool(results),
        "query": q,
        "results": results[:max_results],
        "count": len(results[:max_results]),
        "source": source,
        "errors": errors or None,
        "blacklisted_results_dropped": dropped or None,
        "message": (
            "Prefer manufacturer datasheet PDF URLs or AllDatasheet/Wikipedia pages. "
            "Check docs/fetch_blacklist.md / search_project_files before retrying hosts. "
            "web_fetch the best concrete URL next — never a blacklisted host."
        ),
    }


def web_fetch(
    url: str,
    *,
    max_chars: int = 20000,
    save: bool = True,
) -> dict[str, Any]:
    """Fetch a URL; return extracted text (HTML) or save binary (PDF) into project artifacts."""
    raw = (url or "").strip()
    if not raw.startswith(("http://", "https://")):
        return {"ok": False, "errors": ["url must start with http:// or https://"]}

    host = (urlparse(raw).hostname or "").lower()
    blocked = is_host_blacklisted(raw)
    if blocked:
        return {
            "ok": False,
            "blacklisted": True,
            "url": raw,
            "host": host,
            "blacklist_entry": blocked,
            "errors": [
                f"Host '{blocked.get('host') or host}' is on docs/fetch_blacklist.md "
                f"({blocked.get('reason')}). Do not retry. "
                "Use search_project_files / read_project_file on local docs, or another host."
            ],
            "message": "Skipped blacklisted host.",
        }

    try:
        with httpx.Client(
            timeout=_FETCH_TIMEOUT,
            follow_redirects=True,
            headers=_client_headers(),
        ) as client:
            resp = client.get(raw)
    except Exception as exc:  # noqa: BLE001
        hint = (
            " Timed out or network error. Try a different host, or search_project_files "
            "for facts already in docs/."
            if "Timeout" in type(exc).__name__
            else ""
        )
        errors = [f"{type(exc).__name__}: {exc}.{hint}".strip()]
        bl = record_fetch_failure(raw, errors=errors, bot_blocked=False)
        return {
            "ok": False,
            "errors": errors,
            "url": raw,
            "host": host,
            "blacklist_update": bl,
        }

    ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
    final_url = str(resp.url)
    body_preview = (resp.text or "")[:800]
    out: dict[str, Any] = {
        "ok": 200 <= resp.status_code < 400,
        "status_code": resp.status_code,
        "url": raw,
        "final_url": final_url,
        "content_type": ctype,
        "host": host,
    }
    if _looks_like_bot_block(resp.status_code, ctype, body_preview):
        out["ok"] = False
        out["errors"] = [
            f"HTTP {resp.status_code}: site blocked scripted fetch (Cloudflare/bot wall). "
            "Host will be added to docs/fetch_blacklist.md — do not retry it."
        ]
        out["body_preview"] = body_preview[:500]
        out["bot_blocked"] = True
        out["blacklist_update"] = record_fetch_failure(
            raw, errors=out["errors"], bot_blocked=True
        )
        return out
    if not out["ok"]:
        out["errors"] = [f"HTTP {resp.status_code}"]
        out["body_preview"] = body_preview[:500]
        # 403/401/429 without cloudflare markers still count toward blacklist
        out["blacklist_update"] = record_fetch_failure(
            raw,
            errors=out["errors"],
            bot_blocked=resp.status_code in {401, 403, 429},
        )
        return out

    parsed = urlparse(final_url)
    name = Path(parsed.path).name or "download"
    if not name or name == "/":
        name = "fetched_spec"

    # PDF / binary → save to artifacts
    if "pdf" in ctype or name.lower().endswith(".pdf") or not ctype.startswith("text/"):
        if "html" in ctype or "xml" in ctype or "json" in ctype:
            pass  # treat as text below
        else:
            saved = None
            if save:
                dest = _artifacts_dir() / name
                # uniquify
                if dest.exists():
                    stem, suf = dest.stem, dest.suffix
                    i = 1
                    while dest.exists():
                        dest = dest.with_name(f"{stem}_{i}{suf}")
                        i += 1
                dest.write_bytes(resp.content)
                saved = str(dest)
            out.update(
                {
                    "kind": "binary",
                    "saved_path": saved,
                    "bytes": len(resp.content),
                    "text": None,
                    "message": (
                        f"Saved binary to {saved}. "
                        "For PDFs, cite the path; extract key electrical limits via follow-up tools if needed."
                        if saved
                        else "Binary response (save=false)."
                    ),
                }
            )
            return out

    text = resp.text or ""
    if "html" in ctype or text.lstrip().lower().startswith("<!doctype") or "<html" in text[:200].lower():
        parser = _TextExtractor()
        try:
            parser.feed(text)
            text = parser.text()
        except Exception:
            text = re.sub(r"<[^>]+>", " ", text)
        kind = "html_text"
    elif "json" in ctype:
        kind = "json"
    else:
        kind = "text"

    max_chars = max(1000, min(int(max_chars), 100_000))
    truncated = len(text) > max_chars
    body = text[:max_chars]

    saved = None
    if save and body:
        dest = _artifacts_dir() / f"{Path(name).stem}.txt"
        i = 1
        while dest.exists():
            dest = dest.with_name(f"{Path(name).stem}_{i}.txt")
            i += 1
        dest.write_text(body, encoding="utf-8", errors="replace")
        saved = str(dest)

    out.update(
        {
            "kind": kind,
            "text": body,
            "truncated": truncated,
            "chars": len(body),
            "saved_path": saved,
        }
    )
    return out
