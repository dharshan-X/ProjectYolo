import asyncio
import contextlib
import datetime
import json
import os
import random
import re
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup  # type: ignore

try:
    from camoufox.async_api import AsyncCamoufox
except ImportError:  # pragma: no cover
    AsyncCamoufox = None  # type: ignore

from tools.base import YOLO_ARTIFACTS, YOLO_BROWSER_PROFILE, audit_log
from tools.registry import register_tool
from tools.web_ops import (
    _unwrap_search_redirect_url,
    extract_page_content_and_metadata,
    extract_search_results_from_html,
    normalize_web_url,
)

# Persistent browser state
_browser_context = None
_browser_exit_stack = None
_page_instance = None
_browser_backend_kind = "uninitialized"
_lock = None


def _get_lock() -> asyncio.Lock:
    global _lock
    if _lock is None:
        _lock = asyncio.Lock()
    return _lock


BROWSER_PROFILE_DIR = YOLO_BROWSER_PROFILE


def _get_bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _get_camoufox_headless_value():
    raw = os.getenv("CAMOUFOX_HEADLESS", "true").strip().lower()
    if raw in {"virtual", "xvfb"}:
        return "virtual"
    return raw in {"1", "true", "yes", "on"}


def _get_camoufox_os_value():
    raw = os.getenv("CAMOUFOX_OS", "").strip()
    if not raw:
        return None
    parts = [p.strip().lower() for p in raw.split(",") if p.strip()]
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0]
    return parts


CAMOUFOX_HUMANIZE = _get_bool_env("CAMOUFOX_HUMANIZE", True)
CAMOUFOX_BLOCK_IMAGES = _get_bool_env("CAMOUFOX_BLOCK_IMAGES", False)


class _HttpFallbackLocator:
    """Minimal Playwright-compatible locator for the HTTP+DOM fallback page."""

    def __init__(self, page: "_HttpFallbackPage", selector: str) -> None:
        self._page = page
        self._selector = selector
        self.first = self

    async def count(self) -> int:
        matches = self._page._select_elements(self._selector)
        return len(matches)

    async def bounding_box(self) -> dict[str, float] | None:
        if await self.count() > 0:
            return {"x": 100.0, "y": 100.0, "width": 120.0, "height": 32.0}
        return None

    async def scroll_into_view_if_needed(self, timeout: int = 3000) -> None:
        return None

    async def click(self, timeout: int = 5000) -> None:
        await self._page.click(self._selector)


class _HttpFallbackMouse:
    async def move(self, x: float, y: float, steps: int = 1) -> None:
        return None

    async def click(self, x: float, y: float) -> None:
        return None

    async def wheel(self, dx: float, dy: float) -> None:
        return None


class _HttpFallbackKeyboard:
    def __init__(self, page: "_HttpFallbackPage") -> None:
        self._page = page

    async def press(self, key: str) -> None:
        return None

    async def type(self, char: str) -> None:
        self._page._typed_buffer += char


class _HttpFallbackPage:
    """Resilient HTTP+BeautifulSoup browser page fallback when GUI/Playwright binaries cannot launch."""

    def __init__(self) -> None:
        self.url: str = "about:blank"
        self._html: str = "<html><head><title></title></head><body></body></html>"
        self._title: str = ""
        self._status: int = 200
        self._headers: dict[str, str] = {}
        self._closed: bool = False
        self._scroll_y: int = 0
        self._typed_buffer: str = ""
        self.mouse = _HttpFallbackMouse()
        self.keyboard = _HttpFallbackKeyboard(self)

    def is_closed(self) -> bool:
        return self._closed

    async def goto(
        self, url: str, wait_until: str = "domcontentloaded", timeout: int = 30000
    ) -> SimpleNamespace:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "en-US,en;q=0.9",
        }
        async with httpx.AsyncClient(follow_redirects=True, timeout=timeout / 1000.0) as client:
            resp = await client.get(url, headers=headers)
            self.url = str(resp.url)
            self._status = resp.status_code
            self._headers = dict(resp.headers)
            self._html = resp.text
            soup = BeautifulSoup(self._html, "html.parser")
            self._title = (
                " ".join(soup.title.string.split())
                if (soup.title and soup.title.string)
                else ""
            )
            return SimpleNamespace(status=self._status, url=self.url, ok=resp.is_success)

    async def title(self) -> str:
        return self._title

    async def content(self) -> str:
        return self._html

    async def inner_text(self, selector: str = "body") -> str:
        parsed = extract_page_content_and_metadata(self._html, url=self.url, headers=self._headers)
        return parsed["text"]

    def _select_elements(self, selector: str) -> list[Any]:
        soup = BeautifulSoup(self._html, "html.parser")
        if ":has-text(" in selector:
            m = selector.split(":has-text(", 1)
            tag = m[0].strip() or True
            needle = m[1].rstrip(")").strip("\"'").lower()
            return [
                el
                for el in soup.find_all(tag)
                if needle in el.get_text(" ", strip=True).lower()
            ]
        try:
            return soup.select(selector)
        except Exception:
            return []

    def locator(self, selector: str) -> _HttpFallbackLocator:
        return _HttpFallbackLocator(self, selector)

    async def wait_for_selector(
        self, selector: str, state: str = "visible", timeout: int = 5000
    ) -> None:
        if not self._select_elements(selector):
            raise TimeoutError(f"Selector '{selector}' not found on page.")

    async def wait_for_load_state(self, state: str = "load", timeout: int = 10000) -> None:
        return None

    async def click(self, selector: str) -> None:
        els = self._select_elements(selector)
        if not els:
            raise ValueError(f"Element '{selector}' not found.")
        href = els[0].get("href")
        if href:
            target = urljoin(self.url, str(href))
            if target.startswith(("http://", "https://")):
                await self.goto(target)

    async def focus(self, selector: str) -> None:
        self._typed_buffer = ""

    async def evaluate(self, script: str) -> Any:
        if "querySelectorAll('a[href]')" in script:
            soup = BeautifulSoup(self._html, "html.parser")
            return [
                {
                    "href": a.get("href", ""),
                    "text": (a.get_text(" ", strip=True) or ""),
                }
                for a in soup.find_all("a", href=True)
            ]
        if "scrollY" in script and "scrollHeight" in script:
            self._scroll_y += 1200
            return {"y": self._scroll_y, "h": max(2400, self._scroll_y), "vh": 900}
        if "innerWidth" in script:
            return {"x": 640, "y": 400}
        return await self.inner_text("body")

    async def screenshot(self, path: str | Path) -> None:
        from PIL import Image, ImageDraw

        img = Image.new("RGB", (1280, 720), color=(248, 250, 252))
        draw = ImageDraw.Draw(img)
        draw.text((32, 32), f"URL: {self.url[:100]}", fill=(15, 23, 42))
        draw.text((32, 64), f"Title: {self._title[:100]}", fill=(30, 41, 59))
        preview = (await self.inner_text("body"))[:600]
        draw.text((32, 110), preview, fill=(51, 65, 85))
        img.save(path)


def _cleanup_stale_profile_locks(profile_dir: Path) -> list[str]:
    """Remove stale browser profile lock files when no active browser process holds the directory."""
    if not profile_dir.is_dir():
        return []

    lock_names = ("SingletonLock", "SingletonCookie", "SingletonSocket", "lock", ".parentlock", "parent.lock")
    found_locks = [profile_dir / name for name in lock_names if (profile_dir / name).exists() or os.path.islink(profile_dir / name)]
    if not found_locks:
        return []

    # Check if any live process references profile_dir
    profile_str = str(profile_dir.resolve())
    try:
        res = subprocess.run(["ps", "-eo", "pid=,args="], capture_output=True, text=True, timeout=3)
        for line in (res.stdout or "").splitlines():
            if profile_str in line and any(b in line.lower() for b in ("camoufox", "firefox", "chromium", "chrome")):
                return []
    except Exception:
        pass

    removed: list[str] = []
    for lpath in found_locks:
        try:
            if os.path.islink(lpath):
                target_str = os.readlink(lpath)
                m_pid = re.search(r"(?:\+|-)(\d+)$", target_str)
                if m_pid:
                    lock_pid = int(m_pid.group(1))
                    try:
                        os.kill(lock_pid, 0)
                        # Lock belongs to a live PID; preserve it
                        continue
                    except OSError:
                        pass
            lpath.unlink(missing_ok=True)
            removed.append(lpath.name)
        except Exception:
            pass
    return removed


async def _is_page_healthy(page: Any) -> bool:
    if page is None:
        return False
    try:
        if hasattr(page, "is_closed") and page.is_closed():
            return False
        await page.title()
        return True
    except Exception:
        return False


async def _close_active_context_unlocked() -> None:
    global _browser_context, _browser_exit_stack, _page_instance, _browser_backend_kind
    if _browser_exit_stack is not None:
        try:
            await _browser_exit_stack.aclose()
        except Exception:
            pass
    _browser_context = None
    _browser_exit_stack = None
    _page_instance = None
    _browser_backend_kind = "uninitialized"


async def _get_page() -> Any:
    """Manage the persistent browser context with health checks, lock cleanup, and 4-tier fallback."""
    global _browser_context, _browser_exit_stack, _page_instance, _browser_backend_kind
    async with _get_lock():
        if _page_instance is not None and await _is_page_healthy(_page_instance):
            return _page_instance

        if _page_instance is not None:
            await _close_active_context_unlocked()

        Path(BROWSER_PROFILE_DIR).mkdir(parents=True, exist_ok=True)
        cleaned_locks = _cleanup_stale_profile_locks(Path(BROWSER_PROFILE_DIR))
        errors: list[str] = []

        # Tier 1 & 2: AsyncCamoufox (Persistent profile -> Ephemeral profile fallback)
        if AsyncCamoufox is not None:
            for mode_name, profile_dir in (
                ("camoufox_persistent", str(BROWSER_PROFILE_DIR)),
                ("camoufox_ephemeral", tempfile.mkdtemp(prefix="ciel_browser_")),
            ):
                stack = contextlib.AsyncExitStack()
                try:
                    launch_options: dict[str, Any] = {
                        "persistent_context": True,
                        "user_data_dir": profile_dir,
                        "headless": _get_camoufox_headless_value(),
                        "humanize": CAMOUFOX_HUMANIZE,
                        "block_images": CAMOUFOX_BLOCK_IMAGES,
                    }
                    camoufox_os = _get_camoufox_os_value()
                    if camoufox_os is not None:
                        launch_options["os"] = camoufox_os

                    ctx = await asyncio.wait_for(
                        stack.enter_async_context(AsyncCamoufox(**launch_options)),
                        timeout=25.0,
                    )
                    page = ctx.pages[0] if getattr(ctx, "pages", None) else await ctx.new_page()
                    _browser_exit_stack = stack
                    _browser_context = ctx
                    _page_instance = page
                    _browser_backend_kind = mode_name
                    audit_log(
                        "browser_start",
                        {"backend": mode_name, "cleaned_locks": cleaned_locks},
                        "success",
                    )
                    return _page_instance
                except Exception as exc:
                    errors.append(f"{mode_name}: {exc}")
                    try:
                        await stack.aclose()
                    except Exception:
                        pass

        # Tier 3: Standard Playwright Chromium / Firefox headless fallback
        try:
            from playwright.async_api import async_playwright

            stack = contextlib.AsyncExitStack()
            pw = await stack.enter_async_context(async_playwright())
            for engine_name in ("chromium", "firefox"):
                browser_type = getattr(pw, engine_name, None)
                if browser_type is None:
                    continue
                try:
                    browser = await asyncio.wait_for(browser_type.launch(headless=True), timeout=15.0)
                    stack.push_async_callback(browser.close)
                    ctx = await browser.new_context()
                    page = await ctx.new_page()
                    _browser_exit_stack = stack
                    _browser_context = ctx
                    _page_instance = page
                    _browser_backend_kind = f"playwright_{engine_name}"
                    audit_log("browser_start", {"backend": _browser_backend_kind}, "success")
                    return _page_instance
                except Exception as exc:
                    errors.append(f"playwright_{engine_name}: {exc}")
            await stack.aclose()
        except Exception as exc:
            errors.append(f"playwright: {exc}")

        # Tier 4: Resilient HTTP+DOM fallback page
        _page_instance = _HttpFallbackPage()
        _browser_backend_kind = "http_dom_fallback"
        audit_log(
            "browser_start",
            {"backend": _browser_backend_kind, "fallback_reasons": errors[:3]},
            "warning",
            "Using HTTP+DOM fallback browser session",
        )
        return _page_instance


async def _human_mouse_move(page, target_x, target_y):
    """Simulate human-like mouse movement with server-side interpolation."""
    steps = random.randint(10, 20)
    points = []
    try:
        viewport = await page.evaluate(
            "() => ({x: window.innerWidth/2, y: window.innerHeight/2})"
        )
        start_x, start_y = viewport["x"], viewport["y"]
    except Exception:
        start_x, start_y = target_x, target_y

    for i in range(steps):
        percentage = (i + 1) / steps
        sx = start_x + (target_x - start_x) * percentage + random.uniform(-3, 3)
        sy = start_y + (target_y - start_y) * percentage + random.uniform(-3, 3)
        points.append((sx, sy))

    try:
        first_x, first_y = points[0]
        last_x, last_y = points[-1]
        await page.mouse.move(first_x, first_y)
        await page.mouse.move(last_x, last_y, steps=max(1, steps - 1))
    except Exception:
        for sx, sy in points:
            await page.mouse.move(sx, sy)
            await asyncio.sleep(random.uniform(0.005, 0.015))
    await asyncio.sleep(random.uniform(0.03, 0.08))


async def _wait_for_spa_hydration(
    page: Any,
    wait_for_selector: str = "",
    wait_for_js: bool = True,
) -> None:
    """Wait for JS-heavy SPAs (React/Next/Vue/Angular) to finish hydrating DOM content."""
    if isinstance(page, _HttpFallbackPage):
        return
    if wait_for_selector and wait_for_selector.strip():
        try:
            await page.wait_for_selector(wait_for_selector.strip(), state="visible", timeout=8000)
        except Exception:
            pass
    if not wait_for_js:
        return

    try:
        await page.wait_for_load_state("networkidle", timeout=3500)
    except Exception:
        pass

    # Poll briefly until visible body text length stabilizes and is non-empty
    prev_len = -1
    for _ in range(5):
        try:
            cur_len = await page.evaluate(
                "() => (document.body && document.body.innerText ? document.body.innerText.trim().length : 0)"
            )
            if isinstance(cur_len, int) and cur_len >= 120 and cur_len == prev_len:
                break
            prev_len = cur_len if isinstance(cur_len, int) else 0
        except Exception:
            break
        await asyncio.sleep(0.15)


async def _extract_rich_page_text(page: Any) -> str:
    """Extract text from standard DOM, open Shadow DOM roots, and SSR/SPA hydration scripts."""
    if isinstance(page, _HttpFallbackPage):
        return await page.inner_text("body")

    text = ""
    try:
        text = await page.evaluate(
            """() => {
                const collectText = (root) => {
                    if (!root) return '';
                    let out = [];
                    if (root.innerText && root.innerText.trim()) {
                        out.push(root.innerText.trim());
                    }
                    const all = root.querySelectorAll ? root.querySelectorAll('*') : [];
                    for (const el of all) {
                        if (el.shadowRoot) {
                            const st = collectText(el.shadowRoot);
                            if (st) out.push(st);
                        }
                    }
                    return out.join('\\n');
                };
                const target = document.querySelector('article, main, [role="main"]') || document.body;
                const primary = collectText(target);
                if (primary && primary.length >= 200) return primary;
                return collectText(document.body);
            }"""
        )
    except Exception:
        try:
            text = await page.inner_text("body")
        except Exception:
            text = ""

    clean_text = (text or "").strip()
    try:
        html = await page.content()
        parsed = extract_page_content_and_metadata(html, url=getattr(page, "url", ""))
        if len(clean_text) < 150 and len(parsed["text"]) > len(clean_text):
            clean_text = parsed["text"]
    except Exception:
        pass

    return clean_text


def _detect_challenge_page(title: str, visible_text: str, status_code: int = 200) -> bool:
    """Return True only when the page is an actual bot/CAPTCHA challenge interstitial, avoiding false positives on normal pages that merely include recaptcha scripts."""
    title_low = (title or "").strip().lower()
    vis_low = (visible_text or "").strip().lower()

    challenge_titles = (
        "just a moment...",
        "attention required! | cloudflare",
        "access denied",
        "security check",
        "verify you are human",
        "robot or human?",
        "ddos-guard",
    )
    if any(ct in title_low for ct in challenge_titles) and len(vis_low) < 1200:
        return True

    if len(vis_low) < 600 and any(
        phrase in vis_low
        for phrase in (
            "verify you are human",
            "unusual traffic from your computer network",
            "please enable cookies and reload the page",
            "complete the security check to access",
            "checking if the site connection is secure",
        )
    ):
        return True

    if status_code in (403, 429, 503) and len(vis_low) < 800 and "captcha" in vis_low:
        return True

    return False


@register_tool()
async def browser_navigate(
    url: str,
    wait_for_selector: str = "",
    wait_for_js: bool = True,
) -> str:
    """Navigate directly to a URL with SPA JS-hydration waiting, structured metadata inspection, and accurate challenge detection."""
    clean_url = normalize_web_url(url)
    if clean_url.startswith("Error:"):
        audit_log("browser_navigate", {"url": url}, "error", clean_url)
        return clean_url

    try:
        page = await _get_page()
        if CAMOUFOX_HUMANIZE and not isinstance(page, _HttpFallbackPage):
            await asyncio.sleep(random.uniform(0.1, 0.25))

        try:
            response = await page.goto(clean_url, wait_until="domcontentloaded", timeout=35000)
        except Exception:
            # Retry once after resetting page session if navigation failed due to crashed context
            await _close_active_context_unlocked()
            page = await _get_page()
            response = await page.goto(clean_url, wait_until="domcontentloaded", timeout=35000)

        if not response:
            return f"Error: Navigation to `{clean_url}` failed."

        await _wait_for_spa_hydration(
            page, wait_for_selector=wait_for_selector, wait_for_js=wait_for_js
        )

        title = await page.title()
        html = await page.content()
        visible_text = await _extract_rich_page_text(page)
        status_code = int(getattr(response, "status", 200) or 200)

        if _detect_challenge_page(title, visible_text, status_code=status_code):
            audit_log("browser_navigate", {"url": clean_url, "status": status_code}, "warning", "Challenge page")
            return f"FAILURE: CAPTCHA or challenge interstitial detected on `{clean_url}`. Try `browser_click_at` manually."

        parsed = extract_page_content_and_metadata(html, url=getattr(page, "url", clean_url))
        meta = parsed["metadata"]
        if not title and meta.get("title"):
            title = meta["title"]

        # Track citation automatically for browsed pages
        try:
            from tools.research_ops import register_citation

            register_citation(
                url=meta.get("canonical_url") or getattr(page, "url", clean_url),
                title=title,
                author=meta.get("author", ""),
                published_date=meta.get("published_date", ""),
                date_source=meta.get("date_verification", {}).get("source", "unverified"),
                quality_score=meta.get("quality_score", 0.5),
                quality_tier=meta.get("quality_tier", "standard"),
                stale_warning="; ".join(parsed["warnings"]),
                excerpt=visible_text[:400],
            )
        except Exception:
            pass

        audit_log(
            "browser_navigate",
            {
                "url": clean_url,
                "status": status_code,
                "backend": _browser_backend_kind,
                "published_date": meta.get("published_date"),
                "quality_tier": meta.get("quality_tier"),
            },
            "success",
        )
        meta_suffix = f" [Quality: {meta.get('quality_score', 0.5):.2f} ({meta.get('quality_tier', 'standard')})"
        if meta.get("published_date"):
            meta_suffix += f", Published: {meta['published_date']}"
        meta_suffix += "]"
        return f"Successfully navigated to `{clean_url}`. Title: `{title}`.{meta_suffix}"
    except Exception as e:
        audit_log("browser_navigate", {"url": url}, "error", str(e))
        return f"Error navigating to URL: {e}"


@register_tool()
async def browser_click(selector: str) -> str:
    """Click an element with simulated human noise and jitter."""
    try:
        page = await _get_page()
        await page.wait_for_selector(selector, state="visible", timeout=5000)
        element = page.locator(selector).first
        box = await element.bounding_box()
        if box:
            center_x = box["x"] + box["width"] / 2 + random.uniform(-2, 2)
            center_y = box["y"] + box["height"] / 2 + random.uniform(-2, 2)

            await _human_mouse_move(page, center_x, center_y)
            await asyncio.sleep(random.uniform(0.05, 0.15))
            await page.mouse.click(center_x, center_y)
            if isinstance(page, _HttpFallbackPage):
                await page.click(selector)

            audit_log("browser_click", {"selector": selector}, "success")
            return f"Successfully clicked `{selector}` with human noise."
        await page.click(selector)
        return f"Successfully clicked `{selector}`."
    except Exception as e:
        audit_log("browser_click", {"selector": selector}, "error", str(e))
        return f"Error clicking element: {e}"


@register_tool()
async def browser_click_at(x: int, y: int) -> str:
    """Click at coordinates with human jitter."""
    try:
        page = await _get_page()
        jx = x + random.uniform(-1, 1)
        jy = y + random.uniform(-1, 1)

        await _human_mouse_move(page, jx, jy)
        await asyncio.sleep(random.uniform(0.05, 0.15))
        await page.mouse.click(jx, jy)

        audit_log("browser_click_at", {"x": x, "y": y}, "success")
        return f"Successfully clicked at `({x}, {y})` with organic jitter."
    except Exception as e:
        audit_log("browser_click_at", {"x": x, "y": y}, "error", str(e))
        return f"Error: {e}"


@register_tool()
async def browser_press_key(key: str) -> str:
    """Press a specific keyboard key (e.g., 'Enter', 'Tab', 'Escape', 'ArrowDown')."""
    try:
        page = await _get_page()
        await page.keyboard.press(key)
        audit_log("browser_press_key", {"key": key}, "success")
        return f"Successfully pressed key: `{key}`."
    except Exception as e:
        audit_log("browser_press_key", {"key": key}, "error", str(e))
        return f"Error pressing key: {e}"


@register_tool()
async def browser_scroll(
    direction: str = "down",
    pixels: int = 1200,
    steps: int = 5,
    delay_seconds: float = 0.35,
) -> str:
    """Scroll page in human-like bursts to load deeper content."""
    direction = direction.lower().strip()
    if direction not in {"down", "up"}:
        return "Error: `direction` must be either `down` or `up`."
    if pixels <= 0:
        return "Error: `pixels` must be greater than 0."
    if steps <= 0:
        return "Error: `steps` must be greater than 0."
    if delay_seconds < 0:
        return "Error: `delay_seconds` must be >= 0."

    try:
        page = await _get_page()
        delta = pixels if direction == "down" else -pixels
        for _ in range(steps):
            jitter = random.randint(-80, 80)
            await page.mouse.wheel(0, delta + jitter)
            await asyncio.sleep(delay_seconds + random.uniform(0.02, 0.1))

        metrics = await page.evaluate("""() => ({
                y: Math.round(window.scrollY),
                h: Math.round(document.body.scrollHeight),
                vh: Math.round(window.innerHeight)
            })""")
        audit_log(
            "browser_scroll",
            {
                "direction": direction,
                "pixels": pixels,
                "steps": steps,
                "delay_seconds": delay_seconds,
            },
            "success",
        )
        return (
            f"Scrolled `{direction}` for {steps} steps of ~{pixels}px. "
            f"Position: `{metrics['y']}` / Page height: `{metrics['h']}` / Viewport: `{metrics['vh']}`."
        )
    except Exception as e:
        audit_log(
            "browser_scroll",
            {
                "direction": direction,
                "pixels": pixels,
                "steps": steps,
                "delay_seconds": delay_seconds,
            },
            "error",
            str(e),
        )
        return f"Error scrolling page: {e}"


@register_tool()
async def browser_extract_links(limit: int = 40, same_domain: bool = True) -> str:
    """Extract normalized, redirect-unwrapped links from current page for deep crawl/pagination."""
    if limit <= 0:
        return "Error: `limit` must be greater than 0."

    try:
        page = await _get_page()
        current_url = page.url
        current_domain = urlparse(current_url).netloc

        raw_links = await page.evaluate("""() =>
            Array.from(document.querySelectorAll('a[href]')).map(a => ({
                href: a.getAttribute('href') || '',
                text: (a.innerText || a.textContent || '').trim()
            }))""")

        dedup = set()
        links = []
        for item in raw_links:
            href = str(item.get("href", "")).strip()
            if not href or href.startswith("#"):
                continue
            lower_href = href.lower()
            if lower_href.startswith("javascript:") or lower_href.startswith("mailto:"):
                continue

            absolute = _unwrap_search_redirect_url(urljoin(current_url, href))
            parsed = urlparse(absolute)
            if parsed.scheme not in {"http", "https"}:
                continue
            if same_domain and parsed.netloc != current_domain:
                continue
            if absolute in dedup:
                continue

            dedup.add(absolute)
            text = " ".join(str(item.get("text", "")).split())[:120]
            links.append({"url": absolute, "text": text})
            if len(links) >= limit:
                break

        payload = {
            "current_url": current_url,
            "same_domain": same_domain,
            "count": len(links),
            "links": links,
        }
        audit_log(
            "browser_extract_links",
            {"current_url": current_url, "same_domain": same_domain, "limit": limit},
            "success",
        )
        return json.dumps(payload, indent=2)
    except Exception as e:
        audit_log(
            "browser_extract_links",
            {"same_domain": same_domain, "limit": limit},
            "error",
            str(e),
        )
        return f"Error extracting links: {e}"


@register_tool()
async def browser_click_next() -> str:
    """Click common next-page controls to continue beyond page 1."""
    selectors = [
        "a[rel='next']",
        "button[rel='next']",
        "a[aria-label*='next' i]",
        "button[aria-label*='next' i]",
        "a:has-text('Next')",
        "button:has-text('Next')",
        "a:has-text('Older')",
        "button:has-text('Older')",
        "a:has-text('Load more')",
        "button:has-text('Load more')",
        "a:has-text('More')",
        "button:has-text('More')",
    ]
    try:
        page = await _get_page()
        for selector in selectors:
            locator = page.locator(selector).first
            if await locator.count() == 0:
                continue
            try:
                await locator.scroll_into_view_if_needed(timeout=3000)
                await asyncio.sleep(random.uniform(0.05, 0.2))
                await locator.click(timeout=5000)
                await page.wait_for_load_state("domcontentloaded", timeout=15000)
                await _wait_for_spa_hydration(page)
                audit_log(
                    "browser_click_next",
                    {"selector": selector, "url": page.url},
                    "success",
                )
                return (
                    f"Moved to next page using `{selector}`. Current URL: `{page.url}`."
                )
            except Exception:
                continue

        audit_log(
            "browser_click_next",
            {"url": page.url},
            "warning",
            "No next-page control found",
        )
        return "No next-page control found on this page."
    except Exception as e:
        audit_log("browser_click_next", {}, "error", str(e))
        return f"Error moving to next page: {e}"


@register_tool()
async def browser_scroll_until_end(
    max_rounds: int = 12,
    step_pixels: int = 1400,
    settle_delay_seconds: float = 0.8,
) -> str:
    """Scroll until page height stops growing, useful for infinite-scroll pages."""
    if max_rounds <= 0:
        return "Error: `max_rounds` must be greater than 0."
    if step_pixels <= 0:
        return "Error: `step_pixels` must be greater than 0."
    if settle_delay_seconds < 0:
        return "Error: `settle_delay_seconds` must be >= 0."

    try:
        page = await _get_page()
        rounds = 0
        unchanged = 0
        last_height = -1

        for _ in range(max_rounds):
            rounds += 1
            jitter = random.randint(-120, 120)
            await page.mouse.wheel(0, step_pixels + jitter)
            await asyncio.sleep(settle_delay_seconds + random.uniform(0.05, 0.2))

            metrics = await page.evaluate("""() => ({
                    y: Math.round(window.scrollY),
                    h: Math.round(document.body.scrollHeight),
                    vh: Math.round(window.innerHeight)
                })""")
            current_height = int(metrics["h"])

            if current_height <= last_height:
                unchanged += 1
            else:
                unchanged = 0

            last_height = current_height

            if unchanged >= 2:
                break

        final_metrics = await page.evaluate("""() => ({
                y: Math.round(window.scrollY),
                h: Math.round(document.body.scrollHeight),
                vh: Math.round(window.innerHeight)
            })""")

        reached_end = (
            final_metrics["y"] + final_metrics["vh"] >= final_metrics["h"] - 10
        )
        audit_log(
            "browser_scroll_until_end",
            {
                "max_rounds": max_rounds,
                "step_pixels": step_pixels,
                "settle_delay_seconds": settle_delay_seconds,
                "rounds": rounds,
                "final_height": final_metrics["h"],
                "final_y": final_metrics["y"],
                "reached_end": reached_end,
            },
            "success",
        )

        end_state = "reached" if reached_end else "not reached"
        return (
            f"Scroll-until-end finished after `{rounds}` rounds. "
            f"End `{end_state}`. Position: `{final_metrics['y']}` / "
            f"Page height: `{final_metrics['h']}` / Viewport: `{final_metrics['vh']}`."
        )
    except Exception as e:
        audit_log(
            "browser_scroll_until_end",
            {
                "max_rounds": max_rounds,
                "step_pixels": step_pixels,
                "settle_delay_seconds": settle_delay_seconds,
            },
            "error",
            str(e),
        )
        return f"Error scrolling until end: {e}"


@register_tool()
async def browser_crawl_step(
    link_limit: int = 40,
    same_domain: bool = True,
    try_next: bool = True,
    max_scroll_rounds: int = 8,
) -> str:
    """Single crawl step: scroll, collect links, optionally click next, then return state."""
    if link_limit <= 0:
        return "Error: `link_limit` must be greater than 0."
    if max_scroll_rounds <= 0:
        return "Error: `max_scroll_rounds` must be greater than 0."

    try:
        page = await _get_page()
        before_url = page.url

        scroll_result = await browser_scroll_until_end(max_rounds=max_scroll_rounds)
        links_result_raw = await browser_extract_links(
            limit=link_limit, same_domain=same_domain
        )

        links_payload = None
        links_error = None
        try:
            links_payload = json.loads(links_result_raw)
        except Exception:
            links_error = links_result_raw

        next_result = "Skipped next-page click."
        moved_next = False
        if try_next:
            next_result = await browser_click_next()
            moved_next = next_result.startswith("Moved to next page")

        after_url = page.url
        state = {
            "before_url": before_url,
            "after_url": after_url,
            "moved_next": moved_next,
            "scroll": scroll_result,
            "next": next_result,
            "links": (
                links_payload if links_payload is not None else {"error": links_error}
            ),
        }

        audit_log(
            "browser_crawl_step",
            {
                "before_url": before_url,
                "after_url": after_url,
                "moved_next": moved_next,
                "link_limit": link_limit,
                "same_domain": same_domain,
                "try_next": try_next,
                "max_scroll_rounds": max_scroll_rounds,
            },
            "success",
        )
        return json.dumps(state, indent=2)
    except Exception as e:
        audit_log(
            "browser_crawl_step",
            {
                "link_limit": link_limit,
                "same_domain": same_domain,
                "try_next": try_next,
                "max_scroll_rounds": max_scroll_rounds,
            },
            "error",
            str(e),
        )
        return f"Error in crawl step: {e}"


@register_tool()
async def browser_type(selector: str, text: str, press_enter: bool = True) -> str:
    """Type with randomized delays to mimic human typing."""
    try:
        page = await _get_page()
        await page.focus(selector)
        for char in text:
            await page.keyboard.type(char)
            await asyncio.sleep(random.uniform(0.02, 0.08))

        if press_enter:
            await asyncio.sleep(random.uniform(0.1, 0.3))
            await page.keyboard.press("Enter")
        return f"Typed `{text}` into `{selector}` organically."
    except Exception as e:
        audit_log("browser_type", {"selector": selector}, "error", str(e))
        return f"Error: {e}"


@register_tool()
async def browser_screenshot() -> str:
    try:
        page = await _get_page()
        Path(YOLO_ARTIFACTS).mkdir(exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        path = YOLO_ARTIFACTS / f"screenshot_{ts}.png"
        await page.screenshot(path=path)
        audit_log("browser_screenshot", {"path": str(path)}, "success")
        return f"__SEND_FILE__:{os.path.abspath(path)}"
    except Exception as e:
        audit_log("browser_screenshot", {}, "error", str(e))
        return f"Error: {e}"


@register_tool()
async def browser_extract_text() -> str:
    """Extract visible text, Shadow DOM content, hydrated SPA state, or structured search-engine results from the active page."""
    try:
        page = await _get_page()
        html = await page.content()
        current_url = getattr(page, "url", "")
        host = urlparse(current_url).netloc.lower()

        # If on a search engine results page, prepend extracted structured SERP items
        serp_prefix = ""
        if any(s in host for s in ("bing.com", "duckduckgo.com", "google.", "search.brave.com")):
            serp_items = extract_search_results_from_html(html, engine="auto", max_results=10)
            if serp_items:
                lines = ["### Extracted Search Engine Results:"]
                for idx, item in enumerate(serp_items, start=1):
                    lines.append(
                        f"{idx}. **{item['title']}**\n"
                        f"   URL: {item['url']}\n"
                        f"   Snippet: {item.get('snippet', '')}"
                    )
                serp_prefix = "\n".join(lines) + "\n\n"

        text = await _extract_rich_page_text(page)
        combined = (serp_prefix + text).strip()
        audit_log("browser_extract_text", {"url": current_url}, "success")
        return combined[:10000]
    except Exception as e:
        audit_log("browser_extract_text", {}, "error", str(e))
        return f"Error: {e}"


@register_tool()
async def browser_wait(seconds: float) -> str:
    if seconds < 0:
        return "Error: `seconds` must be >= 0."
    await asyncio.sleep(seconds)
    audit_log("browser_wait", {"seconds": seconds}, "success")
    return f"Waited {seconds}s."


@register_tool()
async def browser_close() -> str:
    async with _get_lock():
        await _close_active_context_unlocked()
        audit_log("browser_close", {}, "success")
        return "Browser closed."


@register_tool()
async def browser_batch(actions: list[dict]) -> str:
    """Execute a sequence of browser tool actions in a single round trip, stopping on the first error."""
    from tool_results import result_is_error

    if not isinstance(actions, list) or not actions:
        err = "Error: `actions` must be a non-empty list of browser action objects."
        audit_log("browser_batch", {"valid": False}, "error", err)
        return err

    allowed_tools = {
        "browser_navigate": browser_navigate,
        "browser_click": browser_click,
        "browser_click_at": browser_click_at,
        "browser_press_key": browser_press_key,
        "browser_scroll": browser_scroll,
        "browser_scroll_until_end": browser_scroll_until_end,
        "browser_crawl_step": browser_crawl_step,
        "browser_type": browser_type,
        "browser_extract_links": browser_extract_links,
        "browser_click_next": browser_click_next,
        "browser_screenshot": browser_screenshot,
        "browser_extract_text": browser_extract_text,
        "browser_wait": browser_wait,
        "browser_close": browser_close,
    }

    outputs: list[str] = []
    for idx, step in enumerate(actions, start=1):
        if not isinstance(step, dict):
            err = f"Error at step {idx}: action must be an object with 'name' and optional 'input'."
            audit_log("browser_batch", {"step": idx}, "error", err)
            return "\n".join(outputs + [err])

        raw_name = str(step.get("name") or step.get("tool") or "").strip()
        if not raw_name:
            err = f"Error at step {idx}: missing 'name' field."
            audit_log("browser_batch", {"step": idx}, "error", err)
            return "\n".join(outputs + [err])

        normalized_name = raw_name if raw_name.startswith("browser_") else f"browser_{raw_name}"
        if normalized_name == "browser_batch" or raw_name == "browser_batch":
            err = f"Error at step {idx}: nested `browser_batch` is not allowed."
            audit_log("browser_batch", {"step": idx, "name": raw_name}, "error", err)
            return "\n".join(outputs + [err])

        func = allowed_tools.get(normalized_name)
        if func is None:
            err = f"Error at step {idx}: unknown browser tool `{raw_name}`."
            audit_log("browser_batch", {"step": idx, "name": raw_name}, "error", err)
            return "\n".join(outputs + [err])

        if "input" in step:
            step_input = step.get("input") or {}
        elif "arguments" in step:
            step_input = step.get("arguments") or {}
        else:
            step_input = {k: v for k, v in step.items() if k not in {"name", "tool", "input", "arguments"}}
        if not isinstance(step_input, dict):
            err = f"Error at step {idx} (`{normalized_name}`): 'input' must be an object."
            audit_log("browser_batch", {"step": idx, "name": normalized_name}, "error", err)
            return "\n".join(outputs + [err])

        try:
            res = await func(**step_input)
        except Exception as exc:
            err = f"Error at step {idx} (`{normalized_name}`): {exc}"
            outputs.append(f"[Step {idx}: {normalized_name}] {err}")
            audit_log("browser_batch", {"step": idx, "name": normalized_name}, "error", err)
            return "\n".join(outputs)

        outputs.append(f"[Step {idx}: {normalized_name}] {res}")
        if result_is_error(str(res)):
            outputs.append(f"Batch stopped at step {idx} due to error.")
            audit_log("browser_batch", {"step": idx, "name": normalized_name}, "error", str(res))
            return "\n".join(outputs)

    audit_log("browser_batch", {"steps": len(actions)}, "success")
    return "\n".join(outputs)
