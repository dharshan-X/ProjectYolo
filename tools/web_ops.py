import base64
import datetime
import email.utils
import json
import re
import urllib.parse
import urllib.request
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup  # type: ignore
from duckduckgo_search import DDGS

from tools.base import audit_log
from tools.registry import register_tool

MAX_BROWSE_TEXT_CHARS = 8000

PRIMARY_DOMAINS = {
    "blender.org",
    "python.org",
    "arxiv.org",
    "ietf.org",
    "w3.org",
    "mozilla.org",
    "developer.mozilla.org",
    "kernel.org",
    "github.com",
    "pytorch.org",
    "numpy.org",
    "scipy.org",
    "rust-lang.org",
    "golang.org",
    "go.dev",
    "nodejs.org",
    "openai.com",
    "anthropic.com",
}

AUTHORITATIVE_DOMAINS = {
    "wikipedia.org",
    "en.wikipedia.org",
    "stackoverflow.com",
    "nature.com",
    "science.org",
    "ieee.org",
    "acm.org",
    "reuters.com",
    "apnews.com",
    "arstechnica.com",
    "lwn.net",
    "readthedocs.io",
}

LOW_SIGNAL_DOMAINS = {
    "pinterest.com",
    "quora.com",
    "w3fools.com",
    "geeksforgeeks.org",
    "tutorialspoint.com",
}

RECENCY_KEYWORDS = {
    "latest",
    "current",
    "recent",
    "today",
    "now",
    "new",
    "release",
    "released",
    "update",
    "updated",
    "changelog",
    "breaking",
}

_TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "fbclid",
    "gclid",
    "msclkid",
    "mc_cid",
    "mc_eid",
    "_hsenc",
    "_hsmi",
}


@register_tool()
def web_search(
    query: str,
    max_results: int = 8,
    max_age_days: int = 0,
) -> str:
    """Search the internet with search-engine result extraction, source-quality ranking, publication-date verification, and stale-result warnings."""
    if not isinstance(query, str) or not query.strip():
        return "Error: `query` must be a non-empty string."
    max_results = max(1, min(int(max_results or 8), 25))
    max_age_days = max(0, int(max_age_days or 0))

    raw_items: list[dict[str, Any]] = []
    engines_used: list[str] = []

    # 1. Primary: Bing SERP extraction
    try:
        bing_items = _search_bing(query, max_results=max_results)
        if bing_items:
            raw_items.extend(bing_items)
            engines_used.append("bing")
    except Exception as exc:
        audit_log("web_search", {"query": query}, "warning", f"Bing error: {exc}")

    # 2. Secondary: DuckDuckGo
    if len(raw_items) < max_results:
        try:
            ddg_items = _search_ddg(query, max_results=max_results)
            if ddg_items:
                raw_items.extend(ddg_items)
                engines_used.append("ddg")
        except Exception as exc:
            audit_log("web_search", {"query": query}, "warning", f"DDG error: {exc}")

    # 3. Tertiary: Wikipedia API
    if not raw_items:
        try:
            wiki_items = _search_wikipedia(query, max_results=min(5, max_results))
            if wiki_items:
                raw_items.extend(wiki_items)
                engines_used.append("wikipedia")
        except Exception as exc:
            audit_log("web_search", {"query": query}, "error", f"Wikipedia error: {exc}")

    if not raw_items:
        return f"No search results found for query: {query}"

    ranked = rank_and_filter_search_results(
        raw_items,
        query=query,
        max_results=max_results,
        max_age_days=max_age_days,
    )
    audit_log(
        "web_search",
        {"query": query, "count": len(ranked), "engines": engines_used},
        "success",
        ",".join(engines_used),
    )
    return _format_search_results(ranked, query=query)


@register_tool()
def browse_url(
    url: str,
    include_metadata: bool = True,
    max_age_days: int = 0,
    track_citation: bool = True,
) -> str:
    """Fetch a URL, extract structured article metadata, verify publication dates, handle JS-hydrated payloads, and flag stale or misleading content."""
    clean_url = normalize_web_url(url)
    if clean_url.startswith("Error:"):
        audit_log("browse_url", {"url": url}, "error", clean_url)
        return clean_url

    try:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        with httpx.Client(follow_redirects=True, timeout=20.0) as client:
            response = client.get(clean_url, headers=headers)
            response.raise_for_status()
            final_url = str(response.url)
            resp_headers = dict(response.headers)
            html_text = response.text

        parsed_page = extract_page_content_and_metadata(
            html=html_text,
            url=final_url,
            headers=resp_headers,
            max_age_days=max_age_days,
        )

        # If static HTML is a JS-only shell and minimal text was recovered, try browser fallback if active
        if parsed_page["is_js_shell"] and len(parsed_page["text"]) < 120:
            browser_text = _try_headless_render_fallback(final_url)
            if browser_text and len(browser_text) > len(parsed_page["text"]):
                parsed_page["text"] = browser_text[:MAX_BROWSE_TEXT_CHARS]
                parsed_page["warnings"] = [
                    w for w in parsed_page["warnings"] if "JS-only shell" not in w
                ]

        meta = parsed_page["metadata"]
        citation_id = ""
        if track_citation:
            try:
                from tools.research_ops import register_citation

                citation_id = register_citation(
                    url=meta.get("canonical_url") or final_url,
                    title=meta.get("title", ""),
                    author=meta.get("author", ""),
                    published_date=meta.get("published_date", ""),
                    date_source=meta.get("date_verification", {}).get("source", "unverified"),
                    quality_score=meta.get("quality_score", 0.5),
                    quality_tier=meta.get("quality_tier", "standard"),
                    stale_warning="; ".join(parsed_page["warnings"]),
                    excerpt=parsed_page["text"][:400],
                )
            except Exception:
                pass

        audit_log(
            "browse_url",
            {
                "url": final_url,
                "quality_tier": meta.get("quality_tier"),
                "published_date": meta.get("published_date"),
                "citation_id": citation_id,
            },
            "success",
        )

        if not include_metadata:
            return parsed_page["text"][:MAX_BROWSE_TEXT_CHARS]

        header_lines = [
            f"### Source Metadata {citation_id}".strip(),
            f"- **Title**: {meta.get('title') or '(untitled)'}",
            f"- **Canonical URL**: `{meta.get('canonical_url') or final_url}`",
            f"- **Source Quality**: `{meta.get('quality_score', 0.0):.2f}` ({meta.get('quality_tier', 'standard')})",
        ]
        date_ver = meta.get("date_verification", {})
        if meta.get("published_date"):
            age_note = f", {date_ver['age_days']}d old" if date_ver.get("age_days") is not None else ""
            header_lines.append(
                f"- **Published Date**: `{meta['published_date']}` "
                f"(verified via `{date_ver.get('source', 'unknown')}`, confidence={date_ver.get('confidence', 'medium')}{age_note})"
            )
        else:
            header_lines.append("- **Published Date**: `unverified`")
        if meta.get("author"):
            header_lines.append(f"- **Author**: {meta['author']}")
        for warn in parsed_page["warnings"]:
            header_lines.append(f"- **WARNING**: {warn}")

        body = parsed_page["text"][:MAX_BROWSE_TEXT_CHARS]
        return "\n".join(header_lines) + "\n\n### Extracted Content\n" + body
    except Exception as e:
        audit_log("browse_url", {"url": url}, "error", str(e))
        return f"Error browsing URL: {e}. Suggestion: Use `browser_navigate` for a visual session if this fetch failed."


# ─────────────────────────────────────────────────────────────────────────────
# URL Normalization, Search Extraction, Metadata & Source-Quality Scoring
# ─────────────────────────────────────────────────────────────────────────────


def normalize_web_url(url: str) -> str:
    """Normalize a web URL, unwrapping search redirects and stripping tracking parameters."""
    if not isinstance(url, str) or not url.strip():
        return "Error: URL must be a non-empty string."
    raw = url.strip()
    if raw.lower().startswith(("javascript:", "data:", "file:", "vbscript:")):
        return f"Error: Unsupported or unsafe URL scheme in '{raw}'."
    if "://" not in raw:
        raw = "https://" + raw.lstrip("/")

    unwrapped = _unwrap_search_redirect_url(raw)
    parsed = urlparse(unwrapped)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return f"Error: Invalid HTTP/HTTPS URL '{raw}'."

    # Strip tracking query parameters while keeping functional query parameters
    if parsed.query:
        q_pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        filtered_q = [(k, v) for k, v in q_pairs if k.lower() not in _TRACKING_PARAMS]
        clean_query = urllib.parse.urlencode(filtered_q)
    else:
        clean_query = ""

    normalized = urllib.parse.urlunparse(
        (parsed.scheme, parsed.netloc.lower(), parsed.path or "/", parsed.params, clean_query, "")
    )
    return normalized


def _strip_tracking_query_params(url: str) -> str:
    try:
        parsed = urlparse(url)
        if not parsed.query:
            return url
        q_pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        filtered_q = [(k, v) for k, v in q_pairs if k.lower() not in _TRACKING_PARAMS]
        clean_query = urllib.parse.urlencode(filtered_q)
        return urllib.parse.urlunparse(
            (parsed.scheme, parsed.netloc, parsed.path, parsed.params, clean_query, parsed.fragment)
        )
    except Exception:
        return url


def _unwrap_search_redirect_url(url: str) -> str:
    """Unwrap Bing (`bing.com/ck/a?...&u=a1...`) and DuckDuckGo (`duckduckgo.com/l/?uddg=...`) redirect URLs."""
    try:
        parsed = urlparse(url)
        host = parsed.netloc.lower()
        qs = parse_qs(parsed.query)

        # Bing base64 redirect: https://www.bing.com/ck/a?!&&p=...&u=a1aHR0cHM6Ly9...
        if "bing.com" in host and parsed.path.startswith("/ck/a") and "u" in qs:
            u_val = qs["u"][0]
            if u_val.startswith("a1"):
                b64_payload = u_val[2:]
                padding = "=" * ((4 - len(b64_payload) % 4) % 4)
                decoded = base64.urlsafe_b64decode(b64_payload + padding).decode("utf-8", errors="ignore")
                if decoded.startswith(("http://", "https://")):
                    return _strip_tracking_query_params(decoded)

        # DuckDuckGo redirect: https://duckduckgo.com/l/?uddg=https%3A%2F%2F...
        if "duckduckgo.com" in host and "uddg" in qs:
            target = urllib.parse.unquote(qs["uddg"][0])
            if target.startswith(("http://", "https://")):
                return _strip_tracking_query_params(target)

        # Google redirect: https://www.google.com/url?q=https://...
        if "google." in host and parsed.path == "/url" and ("q" in qs or "url" in qs):
            target = (qs.get("q") or qs.get("url") or [""])[0]
            if target.startswith(("http://", "https://")):
                return _strip_tracking_query_params(target)
    except Exception:
        pass
    return _strip_tracking_query_params(url)


def extract_search_results_from_html(
    html: str, engine: str = "auto", max_results: int = 10
) -> list[dict[str, Any]]:
    """Extract structured search results from Bing, DuckDuckGo, Google, or Brave SERP HTML."""
    soup = BeautifulSoup(html or "", "html.parser")
    results: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    def _add(title: str, raw_href: str, snippet: str, src_engine: str) -> None:
        if len(results) >= max_results:
            return
        clean_title = " ".join((title or "").split()).strip()
        clean_href = _unwrap_search_redirect_url((raw_href or "").strip())
        if not clean_title or not clean_href.startswith(("http://", "https://")):
            return
        norm_href = normalize_web_url(clean_href)
        if norm_href.startswith("Error:") or norm_href in seen_urls:
            return
        seen_urls.add(norm_href)
        clean_snip = " ".join((snippet or "").split()).strip()
        pub_date = _extract_date_from_text(clean_snip) or _extract_date_from_url(norm_href)
        results.append(
            {
                "title": clean_title,
                "url": norm_href,
                "snippet": clean_snip,
                "published_date": pub_date or "",
                "engine": src_engine,
            }
        )

    # 1. Bing (`li.b_algo`)
    if engine in ("auto", "bing"):
        for li in soup.select("li.b_algo"):
            h2 = li.select_one("h2 a")
            snip_el = (
                li.select_one(".b_caption p")
                or li.select_one(".b_lineclamp2")
                or li.select_one(".b_algoSlug")
                or li.select_one("p")
            )
            if h2:
                _add(
                    h2.get_text(" ", strip=True),
                    str(h2.get("href", "")),
                    snip_el.get_text(" ", strip=True) if snip_el else "",
                    "bing",
                )

    # 2. DuckDuckGo HTML / Lite (`.result`, `article[data-testid='result']`)
    if engine in ("auto", "ddg") and len(results) < max_results:
        for block in soup.select(".result, .web-result, article[data-testid='result']"):
            a_el = (
                block.select_one("a.result__a")
                or block.select_one("h2 a")
                or block.select_one("a[data-testid='result-title-a']")
            )
            snip_el = (
                block.select_one(".result__snippet")
                or block.select_one("[data-result='snippet']")
                or block.select_one("p")
            )
            if a_el:
                _add(
                    a_el.get_text(" ", strip=True),
                    str(a_el.get("href", "")),
                    snip_el.get_text(" ", strip=True) if snip_el else "",
                    "ddg",
                )

    # 3. Google (`div.g`, `div.MjjYud`) & Brave (`div.snippet`)
    if engine in ("auto", "google", "brave") and len(results) < max_results:
        for block in soup.select("div.g, div.MjjYud, div.snippet"):
            h3 = block.select_one("h3")
            a_el = block.select_one("a[href]")
            if h3 and a_el:
                snip_el = block.select_one(".VwiC3b, .snippet-description, p")
                _add(
                    h3.get_text(" ", strip=True),
                    str(a_el.get("href", "")),
                    snip_el.get_text(" ", strip=True) if snip_el else "",
                    "serp",
                )

    return results


def _search_bing(query: str, max_results: int = 8) -> list[dict[str, Any]]:
    url = f"https://www.bing.com/search?q={urllib.parse.quote(query)}"
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
    }
    with httpx.Client(follow_redirects=True, timeout=12.0, verify=False) as client:
        resp = client.get(url, headers=headers)
        if resp.status_code == 200:
            return extract_search_results_from_html(resp.text, engine="bing", max_results=max_results)
    return []


def _search_ddg(query: str, max_results: int = 8) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    with DDGS(timeout=15) as ddgs:
        for r in ddgs.text(query, max_results=max_results):
            href = normalize_web_url(str(r.get("href", "")))
            if href.startswith("Error:"):
                continue
            body = str(r.get("body", ""))
            results.append(
                {
                    "title": str(r.get("title", "")),
                    "url": href,
                    "snippet": body,
                    "published_date": _extract_date_from_text(body) or _extract_date_from_url(href) or "",
                    "engine": "ddg",
                }
            )
    return results


def _search_wikipedia(query: str, max_results: int = 5) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    url = (
        "https://en.wikipedia.org/w/api.php?action=query&list=search"
        f"&srsearch={urllib.parse.quote(query)}&format=json"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)"})
    with urllib.request.urlopen(req, timeout=10) as r:
        data = json.loads(r.read())
        items = data.get("query", {}).get("search", [])[:max_results]
        for it in items:
            clean_snippet = BeautifulSoup(it.get("snippet", ""), "html.parser").get_text()
            title = it.get("title", "")
            timestamp = str(it.get("timestamp", ""))[:10]
            results.append(
                {
                    "title": title,
                    "url": f"https://en.wikipedia.org/wiki/{urllib.parse.quote(title)}",
                    "snippet": clean_snippet,
                    "published_date": timestamp if re.match(r"^\d{4}-\d{2}-\d{2}$", timestamp) else "",
                    "engine": "wikipedia",
                }
            )
    return results


def score_source_quality(
    url: str,
    title: str = "",
    snippet: str = "",
    query: str = "",
    published_date: str = "",
    author: str = "",
    date_conflict: bool = False,
    is_stale: bool = False,
) -> dict[str, Any]:
    """Compute a deterministic source-quality score (0.00-1.00) and authority tier."""
    parsed = urlparse(url)
    host = parsed.netloc.lower().removeprefix("www.")
    score = 0.45
    tier = "standard"

    if (
        host in PRIMARY_DOMAINS
        or any(host.endswith(f".{d}") for d in PRIMARY_DOMAINS)
        or host.endswith((".gov", ".edu", ".mil"))
        or host.startswith(("docs.", "developer.", "spec.", "standards."))
    ):
        score += 0.35
        tier = "primary"
    elif host in AUTHORITATIVE_DOMAINS or any(host.endswith(f".{d}") for d in AUTHORITATIVE_DOMAINS):
        score += 0.22
        tier = "authoritative"
    elif host in LOW_SIGNAL_DOMAINS or any(host.endswith(f".{d}") for d in LOW_SIGNAL_DOMAINS):
        score -= 0.25
        tier = "low_signal"

    if parsed.scheme == "https":
        score += 0.04
    if published_date:
        score += 0.08
    if author:
        score += 0.05
    if len(snippet) >= 80:
        score += 0.04

    if query:
        q_tokens = [t for t in re.findall(r"[a-z0-9]{3,}", query.lower()) if t not in RECENCY_KEYWORDS]
        if q_tokens:
            haystack = f"{title} {snippet} {url}".lower()
            matched = sum(1 for tok in q_tokens if tok in haystack)
            score += 0.12 * (matched / float(len(q_tokens)))

    if is_stale:
        score -= 0.22
    if date_conflict:
        score -= 0.30
        tier = "low_signal"

    clamped = round(max(0.05, min(1.0, score)), 2)
    if tier == "standard" and clamped >= 0.78:
        tier = "authoritative"
    elif clamped < 0.35:
        tier = "low_signal"

    return {"score": clamped, "tier": tier, "domain": host}


def rank_and_filter_search_results(
    items: list[dict[str, Any]],
    query: str = "",
    max_results: int = 8,
    max_age_days: int = 0,
) -> list[dict[str, Any]]:
    """Deduplicate, verify recency, score source quality, and rank search results."""
    recency_needed = _is_recency_sensitive_query(query, max_age_days)
    effective_max_age = max_age_days if max_age_days > 0 else (365 if recency_needed else 0)

    deduped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        raw_url = str(item.get("url", "")).strip()
        if not raw_url:
            continue
        norm_url = normalize_web_url(raw_url)
        if norm_url.startswith("Error:") or norm_url in seen:
            continue
        seen.add(norm_url)

        title = str(item.get("title", "")).strip()
        snippet = str(item.get("snippet", "")).strip()
        pub_date = (
            str(item.get("published_date", "")).strip()
            or _extract_date_from_text(snippet)
            or _extract_date_from_url(norm_url)
            or ""
        )
        age_days = _compute_age_days(pub_date) if pub_date else None
        is_stale = bool(
            effective_max_age > 0 and age_days is not None and age_days > effective_max_age
        )
        date_conflict = _has_title_date_conflict(title, pub_date)

        q_info = score_source_quality(
            url=norm_url,
            title=title,
            snippet=snippet,
            query=query,
            published_date=pub_date,
            date_conflict=date_conflict,
            is_stale=is_stale,
        )

        enriched = dict(item)
        enriched.update(
            {
                "url": norm_url,
                "domain": q_info["domain"],
                "published_date": pub_date,
                "age_days": age_days,
                "is_stale": is_stale,
                "date_conflict": date_conflict,
                "quality_score": q_info["score"],
                "quality_tier": q_info["tier"],
            }
        )
        deduped.append(enriched)

    deduped.sort(
        key=lambda x: (
            x.get("quality_tier") != "low_signal",
            not x.get("date_conflict", False),
            not x.get("is_stale", False),
            float(x.get("quality_score", 0.0)),
        ),
        reverse=True,
    )
    return deduped[:max_results]


def _format_search_results(results: list[dict[str, Any]], query: str = "") -> str:
    blocks: list[str] = []
    for idx, item in enumerate(results, start=1):
        badges = [f"Quality: {item['quality_score']:.2f} ({item['quality_tier']})"]
        if item.get("published_date"):
            badges.append(f"Date: {item['published_date']}")
        if item.get("is_stale"):
            badges.append(f"STALE WARNING: published {item['published_date']} ({item.get('age_days')}d old)")
        if item.get("date_conflict"):
            badges.append("MISLEADING DATE WARNING: headline year conflicts with publication date")

        blocks.append(
            f"Title: {item['title']}\n"
            f"URL: {item['url']}\n"
            f"Metadata: [{' | '.join(badges)}]\n"
            f"Snippet: {item.get('snippet', '')}\n"
        )
    return "\n".join(blocks)


def extract_article_metadata(
    html: str,
    url: str = "",
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Extract structured article metadata and verify publication dates from HTML and headers."""
    soup = BeautifulSoup(html or "", "html.parser")
    headers_low = {k.lower(): v for k, v in (headers or {}).items()}

    # 1. Title
    title = ""
    if soup.title and soup.title.string:
        title = " ".join(soup.title.string.split())
    if not title:
        og_title = soup.find("meta", attrs={"property": "og:title"}) or soup.find("meta", attrs={"name": "twitter:title"})
        if og_title and og_title.get("content"):
            title = " ".join(str(og_title["content"]).split())
    if not title:
        h1 = soup.find("h1")
        if h1:
            title = h1.get_text(" ", strip=True)

    # 2. Canonical URL
    canonical_url = url
    canon_link = soup.find("link", attrs={"rel": lambda r: r and "canonical" in (r if isinstance(r, list) else [r])})
    if canon_link and canon_link.get("href"):
        candidate = urljoin(url, str(canon_link["href"]).strip())
        if candidate.startswith(("http://", "https://")):
            canonical_url = candidate

    # 3. JSON-LD extraction
    ld_pub_date = ""
    ld_mod_date = ""
    ld_author = ""
    ld_headline = ""
    ld_body = ""
    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
        raw_json = script.string or script.get_text() or ""
        if not raw_json.strip():
            continue
        try:
            payload = json.loads(raw_json)
            for node in _iter_json_ld_nodes(payload):
                if not ld_pub_date:
                    ld_pub_date = _normalize_date_str(
                        str(node.get("datePublished") or node.get("dateCreated") or "")
                    )
                if not ld_mod_date:
                    ld_mod_date = _normalize_date_str(str(node.get("dateModified") or ""))
                if not ld_author:
                    ld_author = _extract_ld_author(node.get("author"))
                if not ld_headline and node.get("headline"):
                    ld_headline = " ".join(str(node["headline"]).split())
                if not ld_body and node.get("articleBody"):
                    ld_body = str(node["articleBody"]).strip()
        except Exception:
            continue

    if not title and ld_headline:
        title = ld_headline

    # 4. Meta tags for author, site_name, description, and dates
    author = ld_author or _find_meta_content(
        soup,
        ("author", "article:author", "dc.creator", "citation_author", "byl"),
    )
    site_name = _find_meta_content(soup, ("og:site_name", "application-name", "publisher"))
    description = _find_meta_content(soup, ("description", "og:description", "twitter:description"))

    meta_pub_date = _normalize_date_str(
        _find_meta_content(
            soup,
            (
                "article:published_time",
                "datepublished",
                "pubdate",
                "publishdate",
                "dc.date",
                "dc.date.issued",
                "citation_publication_date",
                "sailthru.date",
                "date",
            ),
        )
    )
    meta_mod_date = _normalize_date_str(
        _find_meta_content(
            soup,
            ("article:modified_time", "og:updated_time", "datemodified", "last-modified"),
        )
    )

    # 5. <time datetime="..."> element
    time_el_date = ""
    for t_el in soup.find_all("time"):
        dt_attr = str(t_el.get("datetime") or "").strip()
        norm_dt = _normalize_date_str(dt_attr) or _extract_date_from_text(t_el.get_text(" ", strip=True))
        if norm_dt:
            time_el_date = norm_dt
            break

    # 6. URL path and visible byline text
    url_date = _extract_date_from_url(canonical_url or url)
    byline_date = _extract_byline_date(soup)
    http_date = _parse_http_date(headers_low.get("last-modified", ""))

    # Priority resolution for publication date verification
    pub_date = ""
    date_source = "unverified"
    confidence = "none"
    for candidate_date, src_name, conf in (
        (ld_pub_date, "json_ld", "high"),
        (meta_pub_date, "meta_tag", "high"),
        (time_el_date, "time_element", "medium"),
        (url_date, "url_path", "medium"),
        (byline_date, "byline_text", "medium"),
        (ld_mod_date or meta_mod_date, "modified_meta", "medium"),
        (http_date, "http_last_modified", "low"),
    ):
        if candidate_date:
            pub_date = candidate_date
            date_source = src_name
            confidence = conf
            break

    mod_date = ld_mod_date or meta_mod_date or ""
    age_days = _compute_age_days(pub_date) if pub_date else None
    date_conflict = _has_title_date_conflict(title, pub_date, mod_date)
    if not date_conflict and pub_date and byline_date and not mod_date:
        try:
            if (int(byline_date[:4]) - int(pub_date[:4])) >= 2:
                date_conflict = True
        except ValueError:
            pass

    q_info = score_source_quality(
        url=canonical_url or url,
        title=title,
        snippet=description,
        published_date=pub_date,
        author=author,
        date_conflict=date_conflict,
    )
    if (
        date_conflict
        and (q_info["domain"] in PRIMARY_DOMAINS or any(q_info["domain"].endswith(f".{d}") for d in PRIMARY_DOMAINS) or q_info["domain"].startswith(("docs.", "developer.")))
    ):
        q_info["tier"] = "primary"

    return {
        "title": title,
        "canonical_url": canonical_url or url,
        "domain": q_info["domain"],
        "site_name": site_name,
        "author": author,
        "description": description,
        "published_date": pub_date,
        "modified_date": mod_date,
        "quality_score": q_info["score"],
        "quality_tier": q_info["tier"],
        "ld_article_body": ld_body,
        "date_verification": {
            "verified": bool(pub_date),
            "source": date_source,
            "confidence": confidence,
            "age_days": age_days,
            "date_conflict": date_conflict,
            "has_conflict": date_conflict,
        },
    }


def extract_page_content_and_metadata(
    html: str,
    url: str = "",
    headers: dict[str, str] | None = None,
    max_age_days: int = 0,
) -> dict[str, Any]:
    """Extract clean article text (including JS hydration fallbacks), structured metadata, and reliability warnings."""
    meta = extract_article_metadata(html, url=url, headers=headers)
    soup = BeautifulSoup(html or "", "html.parser")

    # Check for JS hydration payloads before stripping <script> tags
    hydrated_text = extract_js_hydrated_content(soup, ld_body=meta.get("ld_article_body", ""))
    script_count = len(soup.find_all("script"))

    for tag in soup(["script", "style", "header", "footer", "nav", "aside", "noscript"]):
        tag.extract()

    # Prefer semantic <article> or <main> container if substantive
    main_container = soup.find("article") or soup.find("main") or soup.find(attrs={"role": "main"})
    if main_container and len(main_container.get_text(strip=True)) >= 200:
        raw_text = main_container.get_text(separator="\n")
    else:
        raw_text = soup.get_text(separator="\n")

    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    clean_text = "\n".join(lines)

    is_js_shell = False
    if len(clean_text) < 120 and (script_count >= 2 or hydrated_text):
        is_js_shell = True
        if hydrated_text:
            clean_text = (clean_text + "\n\n" + hydrated_text).strip()

    meta["word_count"] = len(clean_text.split())
    warnings: list[str] = []

    date_ver = meta["date_verification"]
    if date_ver.get("date_conflict"):
        warnings.append(
            f"Date conflict warning (MISLEADING DATE WARNING): Page claims a newer year than verified publication date `{meta['published_date']}`."
        )
    if max_age_days > 0 and date_ver.get("age_days") is not None and date_ver["age_days"] > max_age_days:
        warnings.append(
            f"Stale source warning (STALE RESULT WARNING): Article was published on `{meta['published_date']}` ({date_ver['age_days']} days old > max_age_days={max_age_days})."
        )

    title_low = (meta.get("title") or "").lower()
    text_low = clean_text[:600].lower()
    if any(p in title_low for p in ("404 not found", "page not found", "error 404")) and len(clean_text) < 500:
        warnings.append("SOFT-404 WARNING: Page appears to be a 'Not Found' error page despite HTTP 200.")
    if any(
        p in text_low
        for p in ("enable javascript and cookies to continue", "you need to enable javascript to run this app")
    ):
        is_js_shell = True
        if not hydrated_text:
            warnings.append("JS-only shell detected; static HTML lacks rendered body text.")

    return {
        "text": clean_text,
        "metadata": meta,
        "warnings": warnings,
        "is_js_shell": is_js_shell,
    }


def extract_js_hydrated_content(soup: BeautifulSoup, ld_body: str = "") -> str:
    """Recover article/page text from Next.js (__NEXT_DATA__), Nuxt/SSR state, JSON-LD articleBody, or noscript."""
    parts: list[str] = []
    if ld_body:
        parts.append(ld_body)

    next_script = soup.find("script", id="__NEXT_DATA__")
    if next_script and (next_script.string or next_script.get_text()):
        try:
            payload = json.loads(next_script.string or next_script.get_text())
            strings = _collect_substantive_strings(payload)
            if strings:
                parts.extend(strings[:25])
        except Exception:
            pass

    for sc in soup.find_all("script"):
        txt = (sc.string or sc.get_text() or "").strip()
        if not txt or sc.get("id") == "__NEXT_DATA__":
            continue
        for marker in ("window.__INITIAL_STATE__", "window.__PRELOADED_STATE__", "window.__NUXT__"):
            if marker in txt:
                idx = txt.find("=", txt.find(marker))
                if idx > 0:
                    rhs = txt[idx + 1 :].strip().rstrip(";")
                    try:
                        data = json.loads(rhs)
                        parts.extend(_collect_substantive_strings(data)[:20])
                    except Exception:
                        pass

    for ns in soup.find_all("noscript"):
        ns_text = ns.get_text(" ", strip=True)
        if len(ns_text) >= 60 and "enable javascript" not in ns_text.lower():
            parts.append(ns_text)

    dedup: list[str] = []
    seen: set[str] = set()
    for p in parts:
        cleaned = " ".join(p.split())
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            dedup.append(cleaned)
    return "\n\n".join(dedup)


def _collect_substantive_strings(obj: Any) -> list[str]:
    found: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in {"buildId", "assetPrefix", "scriptLoader", "__N_SSG", "__N_SSP"}:
                continue
            found.extend(_collect_substantive_strings(v))
    elif isinstance(obj, list):
        for item in obj[:50]:
            found.extend(_collect_substantive_strings(item))
    elif isinstance(obj, str):
        s = obj.strip()
        if len(s) >= 40 and " " in s and not s.startswith(("http://", "https://", "/", "{")):
            if "<" in s and ">" in s:
                s = BeautifulSoup(s, "html.parser").get_text(" ", strip=True)
            if len(s) >= 40:
                found.append(s)
    return found


def _iter_json_ld_nodes(payload: Any) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    if isinstance(payload, dict):
        nodes.append(payload)
        if isinstance(payload.get("@graph"), list):
            for item in payload["@graph"]:
                nodes.extend(_iter_json_ld_nodes(item))
    elif isinstance(payload, list):
        for item in payload:
            nodes.extend(_iter_json_ld_nodes(item))
    return nodes


def _extract_ld_author(author_field: Any) -> str:
    if isinstance(author_field, str):
        return author_field.strip()
    if isinstance(author_field, dict):
        return str(author_field.get("name", "")).strip()
    if isinstance(author_field, list):
        names = [_extract_ld_author(a) for a in author_field]
        return ", ".join(n for n in names if n)
    return ""


def _find_meta_content(soup: BeautifulSoup, keys: tuple[str, ...]) -> str:
    key_set = {k.lower() for k in keys}
    for meta in soup.find_all("meta"):
        name = str(meta.get("name") or meta.get("property") or meta.get("itemprop") or "").strip().lower()
        if name in key_set:
            content = str(meta.get("content") or "").strip()
            if content:
                return " ".join(content.split())
    return ""


def _normalize_date_str(raw: str) -> str:
    if not raw or not isinstance(raw, str):
        return ""
    s = raw.strip()
    m_iso = re.search(r"(?<![0-9])(19\d{2}|20\d{2})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])(?![0-9])", s)
    if m_iso:
        return f"{m_iso.group(1)}-{m_iso.group(2)}-{m_iso.group(3)}"
    m_slash = re.search(r"(?<![0-9])(19\d{2}|20\d{2})/(0[1-9]|1[0-2])/(0[1-9]|[12]\d|3[01])(?![0-9])", s)
    if m_slash:
        return f"{m_slash.group(1)}-{m_slash.group(2)}-{m_slash.group(3)}"

    months = {
        "jan": "01", "january": "01",
        "feb": "02", "february": "02",
        "mar": "03", "march": "03",
        "apr": "04", "april": "04",
        "may": "05",
        "jun": "06", "june": "06",
        "jul": "07", "july": "07",
        "aug": "08", "august": "08",
        "sep": "09", "sept": "09", "september": "09",
        "oct": "10", "october": "10",
        "nov": "11", "november": "11",
        "dec": "12", "december": "12",
    }
    m_named = re.search(
        r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+(\d{1,2}),?\s+(19\d{2}|20\d{2})\b",
        s,
        flags=re.IGNORECASE,
    )
    if m_named:
        mon = months[m_named.group(1).lower()]
        day = int(m_named.group(2))
        yr = m_named.group(3)
        return f"{yr}-{mon}-{day:02d}"

    m_dmy = re.search(
        r"\b(\d{1,2})\s+(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?),?\s+(19\d{2}|20\d{2})\b",
        s,
        flags=re.IGNORECASE,
    )
    if m_dmy:
        day = int(m_dmy.group(1))
        mon = months[m_dmy.group(2).lower()]
        yr = m_dmy.group(3)
        return f"{yr}-{mon}-{day:02d}"
    return ""


def _extract_date_from_text(text: str) -> str:
    return _normalize_date_str(text)


def _extract_date_from_url(url: str) -> str:
    m = re.search(r"/(19\d{2}|20\d{2})/(0[1-9]|1[0-2])/(0[1-9]|[12]\d|3[01])(?:/|$|-|_)", url)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    m2 = re.search(r"\b(20\d{2})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])\b", url)
    if m2:
        return f"{m2.group(1)}-{m2.group(2)}-{m2.group(3)}"
    return ""


def _extract_byline_date(soup: BeautifulSoup) -> str:
    text = soup.get_text(" ", strip=True)[:3000]
    m = re.search(
        r"(?:published|posted|updated|date)[:\s on]+([A-Za-z0-9,\-/ ]{6,25})",
        text,
        flags=re.IGNORECASE,
    )
    if m:
        return _normalize_date_str(m.group(1))
    return ""


def _parse_http_date(raw_hdr: str) -> str:
    if not raw_hdr:
        return ""
    try:
        dt = email.utils.parsedate_to_datetime(raw_hdr)
        return dt.strftime("%Y-%m-%d")
    except Exception:
        return _normalize_date_str(raw_hdr)


def _compute_age_days(iso_date: str) -> int | None:
    if not iso_date or not re.match(r"^\d{4}-\d{2}-\d{2}$", iso_date):
        return None
    try:
        pub = datetime.date.fromisoformat(iso_date)
        today = datetime.date.today()
        return max(0, (today - pub).days)
    except Exception:
        return None


def _has_title_date_conflict(title: str, pub_date: str, mod_date: str = "") -> bool:
    if not title or not pub_date:
        return False
    years_in_title = [int(y) for y in re.findall(r"\b(20\d{2})\b", title)]
    if not years_in_title:
        return False
    title_year = max(years_in_title)
    try:
        pub_year = int(pub_date[:4])
        mod_year = int(mod_date[:4]) if mod_date and len(mod_date) >= 4 else pub_year
        effective_year = max(pub_year, mod_year)
        # If headline claims a year >= 2 years newer than both published & modified dates, flag SEO date-jacking
        return (title_year - effective_year) >= 2
    except ValueError:
        return False


def _is_recency_sensitive_query(query: str, max_age_days: int = 0) -> bool:
    if max_age_days > 0:
        return True
    low = (query or "").lower()
    if any(kw in low.split() for kw in RECENCY_KEYWORDS):
        return True
    current_year = datetime.date.today().year
    return str(current_year) in low or str(current_year - 1) in low


def _try_headless_render_fallback(url: str) -> str:
    """Attempt synchronous/async fallback extraction via browser_ops if static fetch hit a JS shell."""
    try:
        import asyncio
        from tools.browser_ops import _extract_rich_page_text, _get_page

        async def _fetch():
            page = await _get_page()
            await page.goto(url, wait_until="domcontentloaded", timeout=15000)
            return await _extract_rich_page_text(page)

        try:
            loop = asyncio.get_running_loop()
            if loop.is_running():
                return ""
        except RuntimeError:
            pass
        return asyncio.run(_fetch())
    except Exception:
        return ""
