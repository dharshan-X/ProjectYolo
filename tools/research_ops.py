import datetime
import hashlib
import json
import re
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from tools.base import YOLO_RESEARCH_FILE, audit_log
from tools.registry import register_tool
from tools.web_ops import normalize_web_url, score_source_quality

RESEARCH_STATE_FILE = YOLO_RESEARCH_FILE

_state_lock = threading.Lock()
_state_cache: Optional[dict] = None
_queue_set: set = set()
_visited_set: set = set()


def _load_state_locked() -> dict:
    """Load state from disk into the cache (caller must hold _state_lock)."""
    global _state_cache, _queue_set, _visited_set
    if _state_cache is not None:
        return _state_cache

    path = Path(RESEARCH_STATE_FILE)
    if path.exists():
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(state, dict):
                state = {"queue": [], "visited": [], "summaries": [], "citations": {}}
        except Exception:
            state = {"queue": [], "visited": [], "summaries": [], "citations": {}}
    else:
        state = {"queue": [], "visited": [], "summaries": [], "citations": {}}

    state.setdefault("queue", [])
    state.setdefault("visited", [])
    state.setdefault("summaries", [])
    state.setdefault("citations", {})

    _state_cache = state
    _queue_set = set(state["queue"])
    _visited_set = set(state["visited"])
    return state


def _persist_state_locked() -> None:
    """Write the cached state to disk (caller must hold _state_lock)."""
    if _state_cache is None:
        return
    Path(RESEARCH_STATE_FILE).parent.mkdir(parents=True, exist_ok=True)
    Path(RESEARCH_STATE_FILE).write_text(
        json.dumps(_state_cache, indent=2), encoding="utf-8"
    )


def _reset_cache_locked() -> None:
    global _state_cache, _queue_set, _visited_set
    _state_cache = None
    _queue_set = set()
    _visited_set = set()


LOW_SIGNAL_PATH_TOKENS = {
    "login",
    "signin",
    "signup",
    "register",
    "account",
    "privacy",
    "terms",
    "cookies",
    "cookie-policy",
    "about",
    "contact",
}

BINARY_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".svg",
    ".webp",
    ".mp4",
    ".mp3",
    ".zip",
    ".tar",
    ".gz",
    ".exe",
    ".dmg",
}

STOPWORDS = {
    "the",
    "and",
    "for",
    "with",
    "from",
    "that",
    "this",
    "about",
    "into",
    "your",
    "their",
    "latest",
}


def _extract_topic_tokens(topic_hint: str) -> List[str]:
    if not topic_hint:
        return []
    tokens = re.findall(r"[a-zA-Z0-9]{3,}", topic_hint.lower())
    dedup = []
    seen = set()
    for token in tokens:
        if token in STOPWORDS or token in seen:
            continue
        seen.add(token)
        dedup.append(token)
    return dedup


def _is_high_signal_link(
    url: str, text: str, topic_tokens: List[str]
) -> tuple[bool, str]:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        return False, "unsupported_scheme"

    path = parsed.path.lower()
    if any(path.endswith(ext) for ext in BINARY_EXTENSIONS):
        return False, "binary_asset"

    path_parts = {part for part in path.split("/") if part}
    if path_parts.intersection(LOW_SIGNAL_PATH_TOKENS):
        return False, "low_signal_page"

    if topic_tokens:
        haystack = f"{url} {text}".lower()
        if not any(token in haystack for token in topic_tokens):
            return False, "topic_mismatch"

    return True, "ok"


def register_citation(
    url: str,
    title: str = "",
    author: str = "",
    published_date: str = "",
    date_source: str = "unverified",
    quality_score: float = 0.5,
    quality_tier: str = "standard",
    stale_warning: str = "",
    excerpt: str = "",
) -> str:
    """Register or update a source citation in the persistent research ledger and return its citation ID (`[1]`, `[2]`, etc.)."""
    clean_url = normalize_web_url(url)
    if clean_url.startswith("Error:"):
        clean_url = url.strip()

    with _state_lock:
        state = _load_state_locked()
        citations: dict[str, dict[str, Any]] = state.setdefault("citations", {})
        existing = citations.get(clean_url)
        if existing:
            cid = existing["citation_id"]
            if title and not existing.get("title"):
                existing["title"] = title
            if author and not existing.get("author"):
                existing["author"] = author
            if published_date and not existing.get("published_date"):
                existing["published_date"] = published_date
                existing["date_source"] = date_source
            if excerpt:
                existing["excerpt"] = excerpt[:500]
                existing["excerpt_hash"] = hashlib.sha256(excerpt.encode("utf-8")).hexdigest()[:12]
            if stale_warning:
                existing["stale_warning"] = stale_warning
            _persist_state_locked()
            return cid

        next_num = len(citations) + 1
        cid = f"[{next_num}]"
        q_info = score_source_quality(
            url=clean_url,
            title=title,
            snippet=excerpt,
            published_date=published_date,
            author=author,
        )
        citations[clean_url] = {
            "citation_id": cid,
            "index": next_num,
            "url": clean_url,
            "domain": q_info["domain"],
            "title": title or clean_url,
            "author": author,
            "published_date": published_date,
            "date_source": date_source if published_date else "unverified",
            "retrieved_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "quality_score": round(float(quality_score or q_info["score"]), 2),
            "quality_tier": quality_tier if quality_tier != "standard" else q_info["tier"],
            "stale_warning": stale_warning,
            "excerpt": (excerpt or "")[:500],
            "excerpt_hash": (
                hashlib.sha256((excerpt or clean_url).encode("utf-8")).hexdigest()[:12]
            ),
        }
        _persist_state_locked()
        return cid


@register_tool()
def research_enqueue_from_crawl_step(
    crawl_step_output: str,
    topic_hint: str = "",
    max_urls: int = 25,
) -> str:
    """Parse crawl-step JSON, filter low-signal links, rank by source quality, and enqueue high-quality URLs."""
    if max_urls <= 0:
        return "Error: `max_urls` must be greater than 0."

    try:
        payload = json.loads(crawl_step_output)
    except json.JSONDecodeError as e:
        audit_log("research_enqueue_from_crawl_step", {}, "error", f"Invalid JSON: {e}")
        return (
            "Error: `crawl_step_output` must be valid JSON from `browser_crawl_step`."
        )

    links_section = payload.get("links") if isinstance(payload, dict) else None
    if isinstance(links_section, dict):
        raw_links = links_section.get("links", [])
    elif isinstance(links_section, list):
        raw_links = links_section
    else:
        raw_links = []

    if not isinstance(raw_links, list) or not raw_links:
        return "No links found in crawl-step output to enqueue."

    topic_tokens = _extract_topic_tokens(topic_hint)

    candidates: list[tuple[float, str]] = []
    seen_urls = set()
    filtered_counts: Dict[str, int] = {
        "invalid": 0,
        "duplicate": 0,
        "unsupported_scheme": 0,
        "binary_asset": 0,
        "low_signal_page": 0,
        "topic_mismatch": 0,
    }

    for item in raw_links:
        if isinstance(item, str):
            url = item.strip()
            text = ""
        elif isinstance(item, dict):
            url = str(item.get("url") or item.get("href") or "").strip()
            text = " ".join(str(item.get("text", "")).split())
        else:
            filtered_counts["invalid"] += 1
            continue

        if not url:
            filtered_counts["invalid"] += 1
            continue

        normalized_url = url.split("#", 1)[0]
        if normalized_url in seen_urls:
            filtered_counts["duplicate"] += 1
            continue

        is_valid, reason = _is_high_signal_link(normalized_url, text, topic_tokens)
        if not is_valid:
            filtered_counts[reason] = filtered_counts.get(reason, 0) + 1
            continue

        seen_urls.add(normalized_url)
        q_score = score_source_quality(normalized_url, title=text, query=topic_hint)["score"]
        candidates.append((q_score, normalized_url))

    if not candidates:
        audit_log(
            "research_enqueue_from_crawl_step",
            {
                "topic_hint": topic_hint,
                "max_urls": max_urls,
                "filtered": filtered_counts,
            },
            "warning",
            "No links passed filters",
        )
        return (
            "No links passed filters from crawl-step output. "
            f"Filtered counts: {json.dumps(filtered_counts)}"
        )

    candidates.sort(key=lambda x: x[0], reverse=True)
    selected = [u for _, u in candidates[:max_urls]]

    queue_result = research_queue_urls(selected)
    audit_log(
        "research_enqueue_from_crawl_step",
        {
            "topic_hint": topic_hint,
            "max_urls": max_urls,
            "selected": len(selected),
            "filtered": filtered_counts,
        },
        "success",
    )

    preview = "\n".join(f"- {u}" for u in selected[:8])
    return (
        f"Selected {len(selected)} high-signal links from crawl output.\n"
        f"{queue_result}\n"
        "Preview:\n"
        f"{preview}"
    )


@register_tool()
def research_queue_urls(urls: List[str]) -> str:
    """Add a list of discovered URLs to the research queue, ordered by source quality."""
    try:
        scored_urls = sorted(
            urls,
            key=lambda u: score_source_quality(str(u))["score"],
            reverse=True,
        )
        with _state_lock:
            state = _load_state_locked()
            added = 0
            for url in scored_urls:
                if url in _visited_set or url in _queue_set:
                    continue
                state["queue"].append(url)
                _queue_set.add(url)
                added += 1
            if added > 0:
                _persist_state_locked()
            queue_len = len(state["queue"])
        audit_log("research_queue_urls", {"count": added}, "success")
        return f"Added {added} new URLs to the queue. Total in queue: {queue_len}."
    except Exception as e:
        return f"Error queuing URLs: {e}"


@register_tool()
def research_get_next() -> str:
    """Get the next unvisited URL from the queue."""
    try:
        with _state_lock:
            if not Path(RESEARCH_STATE_FILE).exists() and _state_cache is None:
                return "Error: Research queue is empty. Discover URLs first."

            state = _load_state_locked()
            if not state["queue"]:
                return "RESEARCH_COMPLETE: No more URLs in queue."

            url = state["queue"].pop(0)
            _queue_set.discard(url)
            state["visited"].append(url)
            _visited_set.add(url)
            _persist_state_locked()
        return url
    except Exception as e:
        return f"Error getting next URL: {e}"


@register_tool()
def research_store_summary(
    url: str,
    summary: str,
    title: str = "",
    published_date: str = "",
    author: str = "",
) -> str:
    """Store a source-grounded summary with citation tracking, source-quality scoring, and cross-source conflict detection."""
    try:
        cid = register_citation(
            url=url,
            title=title,
            author=author,
            published_date=published_date,
            date_source="summary_metadata" if published_date else "unverified",
            excerpt=summary,
        )
        clean_url = normalize_web_url(url)
        if clean_url.startswith("Error:"):
            clean_url = url.strip()

        with _state_lock:
            state = _load_state_locked()
            cite_meta = state.get("citations", {}).get(clean_url, {})
            conflicts = _detect_summary_conflicts(summary, state["summaries"])
            entry = {
                "citation_id": cid,
                "url": url,
                "canonical_url": clean_url,
                "title": title or cite_meta.get("title", ""),
                "published_date": published_date or cite_meta.get("published_date", ""),
                "author": author or cite_meta.get("author", ""),
                "quality_score": cite_meta.get("quality_score", 0.5),
                "quality_tier": cite_meta.get("quality_tier", "standard"),
                "summary": summary,
                "conflicts": conflicts,
            }
            state["summaries"].append(entry)
            total = len(state["summaries"])
            _persist_state_locked()

        conflict_note = (
            f" Warning: Potential conflict with earlier source ({'; '.join(conflicts)})."
            if conflicts
            else ""
        )
        return (
            f"Summary for `{url}` stored as citation `{cid}` "
            f"[tier={entry['quality_tier']}, score={entry['quality_score']:.2f}]. "
            f"Total sites analyzed: {total}.{conflict_note}"
        )
    except Exception as e:
        return f"Error storing summary: {e}"


@register_tool()
def research_get_all_summaries() -> str:
    """Retrieve the combined summaries, quality rankings, and verified citation bibliography of all sources analyzed so far."""
    try:
        with _state_lock:
            if not Path(RESEARCH_STATE_FILE).exists() and _state_cache is None:
                return "No research data found."
            state = _load_state_locked()
            summaries = list(state["summaries"])
            citations = dict(state.get("citations", {}))

        if not summaries:
            return "Queue is active but no summaries have been stored yet."

        output = ""
        for i, entry in enumerate(summaries, 1):
            cid = entry.get("citation_id", f"[{i}]")
            tier = entry.get("quality_tier", "standard")
            score = entry.get("quality_score", 0.5)
            pub = entry.get("published_date") or "unverified"
            output += (
                f"--- Source {i} {cid}: {entry['url']} "
                f"[Quality: {score:.2f} ({tier}) | Published: {pub}] ---\n"
                f"{entry['summary']}\n"
            )
            if entry.get("conflicts"):
                output += f"[CONFLICT WARNING: {'; '.join(entry['conflicts'])}]\n"
            output += "\n"

        if citations:
            output += "### Verified Citations & Bibliography\n"
            for c in sorted(citations.values(), key=lambda x: x.get("index", 0)):
                date_str = c.get("published_date") or "n.d."
                author_str = f" by {c['author']}" if c.get("author") else ""
                warn_str = f" [WARNING: {c['stale_warning']}]" if c.get("stale_warning") else ""
                output += (
                    f"- {c['citation_id']} **{c.get('title') or c['url']}**{author_str} "
                    f"({date_str}, source={c.get('date_source', 'unverified')}, "
                    f"tier={c.get('quality_tier')}, score={c.get('quality_score'):.2f}) — `{c['url']}`{warn_str}\n"
                )
        return output
    except Exception as e:
        return f"Error retrieving data: {e}"


@register_tool()
def research_citations(
    action: str = "list",
    url: str = "",
    claim: str = "",
) -> str:
    """Inspect tracked research citations, generate a formatted bibliography, or verify a factual claim against tracked non-stale sources."""
    act = (action or "list").strip().lower()
    with _state_lock:
        state = _load_state_locked()
        citations = dict(state.get("citations", {}))
        summaries = list(state.get("summaries", []))

    if act in ("list", "bibliography"):
        if not citations:
            return "No citations tracked yet. Use `browse_url`, `browser_navigate`, or `research_store_summary` to record sources."
        lines = [f"### Tracked Citations ({len(citations)} sources):"]
        for c in sorted(citations.values(), key=lambda x: x.get("index", 0)):
            date_info = (
                f"{c['published_date']} ({c.get('date_source', 'verified')})"
                if c.get("published_date")
                else "unverified date"
            )
            warn = f" ⚠️ {c['stale_warning']}" if c.get("stale_warning") else ""
            lines.append(
                f"- `{c['citation_id']}` **{c.get('title') or c['url']}** — `{c['url']}`\n"
                f"  Tier: `{c.get('quality_tier')}` (`{c.get('quality_score'):.2f}`) | "
                f"Published: `{date_info}` | Retrieved: `{c.get('retrieved_at')}` | Hash: `{c.get('excerpt_hash')}`{warn}"
            )
        audit_log("research_citations", {"action": act, "count": len(citations)}, "success")
        return "\n".join(lines)

    if act == "get":
        if not url.strip():
            return "Error: `url` is required for action='get'."
        norm = normalize_web_url(url)
        item = citations.get(norm) or citations.get(url.strip())
        if not item:
            return f"No tracked citation found for `{url}`."
        return json.dumps(item, indent=2)

    if act == "verify_claim":
        if not claim.strip():
            return "Error: `claim` is required for action='verify_claim'."
        tokens = _extract_topic_tokens(claim)
        if not tokens:
            return "Error: `claim` must contain substantive keywords to verify."

        supporting: list[dict[str, Any]] = []
        for c in citations.values():
            haystack = f"{c.get('title', '')} {c.get('excerpt', '')}".lower()
            for s in summaries:
                if s.get("canonical_url") == c.get("url") or s.get("url") == c.get("url"):
                    haystack += " " + s.get("summary", "").lower()
            overlap = sum(1 for t in tokens if t in haystack)
            if overlap >= max(1, int(len(tokens) * 0.5)):
                supporting.append({**c, "token_overlap": f"{overlap}/{len(tokens)}"})

        if not supporting:
            return f"UNVERIFIED: No tracked citation supports claim: '{claim}'."

        supporting.sort(key=lambda x: float(x.get("quality_score", 0.0)), reverse=True)
        best = supporting[0]
        stale_sources = [s["citation_id"] for s in supporting if s.get("stale_warning")]
        status = (
            "SUPPORTED — VERIFIED (HIGH CONFIDENCE)"
            if best.get("quality_tier") in ("primary", "authoritative") and not stale_sources
            else "SUPPORTED — PARTIALLY VERIFIED"
        )
        lines = [
            f"### Claim Verification: {status}",
            f"- **Claim**: {claim}",
            f"- **Supporting Citations ({len(supporting)})**: {', '.join(s['citation_id'] for s in supporting)}",
        ]
        for s in supporting[:5]:
            lines.append(
                f"  - `{s['citation_id']}` `{s['url']}` (tier=`{s['quality_tier']}`, score=`{s['quality_score']:.2f}`, "
                f"date=`{s.get('published_date') or 'unverified'}`, match=`{s['token_overlap']}`)"
            )
        if stale_sources:
            lines.append(f"- **Warning**: Supporting source(s) {', '.join(stale_sources)} have staleness or date-conflict warnings.")
        return "\n".join(lines)

    return f"Error: Unknown action '{action}'. Valid actions: list, bibliography, get, verify_claim."


@register_tool()
def research_clear() -> str:
    """Clear the persistent research state and queue."""
    try:
        with _state_lock:
            path = Path(RESEARCH_STATE_FILE)
            existed = path.exists()
            if existed:
                path.unlink()
            _reset_cache_locked()
        if existed:
            audit_log("research_clear", {}, "success")
            return "Research state cleared successfully."
        return "No active research state to clear."
    except Exception as e:
        audit_log("research_clear", {}, "error", str(e))
        return f"Error clearing research state: {e}"


def _detect_summary_conflicts(
    new_summary: str, existing_summaries: list[dict[str, Any]]
) -> list[str]:
    """Detect conflicting version numbers or release dates across stored summaries for the same subject."""
    conflicts: list[str] = []
    new_versions = set(re.findall(r"\bv?(\d+\.\d+(?:\.\d+)?)\b", new_summary))
    new_years = set(re.findall(r"\b(20\d{2})\b", new_summary))
    new_tokens = set(_extract_topic_tokens(new_summary))

    if not new_tokens:
        return []

    for prev in existing_summaries:
        prev_text = str(prev.get("summary", ""))
        prev_tokens = set(_extract_topic_tokens(prev_text))
        shared = new_tokens.intersection(prev_tokens)
        if len(shared) < 2:
            continue

        # Check if one summary says "not supported / deprecated / false" while the other says "supported / enabled"
        neg_markers = {"deprecated", "removed", "unsupported", "impossible", "false"}
        pos_markers = {"supported", "introduced", "enabled", "available"}
        new_words = set(re.findall(r"[a-z]+", new_summary.lower()))
        prev_words = set(re.findall(r"[a-z]+", prev_text.lower()))
        if (new_words & neg_markers and prev_words & pos_markers) or (
            new_words & pos_markers and prev_words & neg_markers
        ):
            cid = prev.get("citation_id", prev.get("url", "previous source"))
            conflicts.append(f"contradictory status vs {cid} on {', '.join(sorted(shared)[:3])}")
        elif new_versions and prev_text:
            prev_versions = set(re.findall(r"\bv?(\d+\.\d+(?:\.\d+)?)\b", prev_text))
            if prev_versions and not new_versions.intersection(prev_versions) and len(shared) >= 3:
                cid = prev.get("citation_id", prev.get("url", "previous source"))
                conflicts.append(f"differing version numbers ({sorted(new_versions)[0]} vs {sorted(prev_versions)[0]}) in {cid}")
        elif new_years and prev_text:
            prev_years = set(re.findall(r"\b(20\d{2})\b", prev_text))
            if prev_years and not new_years.intersection(prev_years) and len(shared) >= 4:
                cid = prev.get("citation_id", prev.get("url", "previous source"))
                conflicts.append(f"differing years ({sorted(new_years)[0]} vs {sorted(prev_years)[0]}) in {cid}")

        # Check conflicting numeric quantities attached to the same metric/noun (e.g. '128 shader' vs '64 shader')
        new_quantities = {
            noun: num
            for num, noun in re.findall(r"\b(\d+(?:\.\d+)?)\s+([a-z]{3,})\b", new_summary.lower())
        }
        prev_quantities = {
            noun: num
            for num, noun in re.findall(r"\b(\d+(?:\.\d+)?)\s+([a-z]{3,})\b", prev_text.lower())
        }
        for noun, new_val in new_quantities.items():
            if noun in prev_quantities and prev_quantities[noun] != new_val:
                cid = prev.get("citation_id", prev.get("url", "previous source"))
                conflicts.append(
                    f"conflicting numeric value for '{noun}' ({new_val} vs {prev_quantities[noun]}) in {cid}"
                )
                break

    return conflicts
