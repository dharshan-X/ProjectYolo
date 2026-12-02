"""Grounding engine for GUI elements using accessibility IDs, text, window context, and spatial bounds."""

import difflib
import re
from typing import List, Optional, Tuple

from tools.gui.config import GUIConfig
from tools.gui.models import BoundingBox, GroundingResult, GUIWindow, UIElement

_ROLE_WORDS = frozenset({
    "button", "btn", "menu", "item", "icon", "link", "tab",
    "field", "input", "box", "checkbox", "option", "label",
    "region", "panel", "area",
})

_INTERACTIVE_ELEMENT_TYPES = frozenset({
    "button", "button_or_menu", "push button", "toggle button",
    "link", "url", "input", "entry", "password text", "text",
    "menu item", "check menu item", "radio menu item",
    "checkbox", "check box", "radio button", "combo box",
    "page tab", "slider", "spin button", "list item", "icon",
    "canvas_region",
})

_EXPLICIT_ID_RE = re.compile(
    r"^(?:atspi|ocr|merged|canvas)-[a-z0-9_-]+$|^atspi:[^\s]+$",
    re.IGNORECASE,
)


def normalized_text(text: str) -> str:
    return (text or "").lower().strip()


def normalize_element_id(raw_id: Optional[str]) -> Optional[str]:
    """Normalize an explicit element_id or ID query string if it matches an element ID pattern."""
    if not raw_id:
        return None
    cleaned = raw_id.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1].strip()
    if cleaned.lower().startswith("id:"):
        cleaned = cleaned[3:].strip()
    elif cleaned.startswith("#"):
        cleaned = cleaned[1:].strip()
    lower = cleaned.lower()
    if _EXPLICIT_ID_RE.match(lower) or raw_id.strip().lower().startswith("id:"):
        return lower
    return None


def resolve_by_element_id(
    element_id: str,
    elements: List[UIElement],
) -> Optional[UIElement]:
    """Locate a UIElement by its direct ID or stable AT-SPI identifier."""
    norm_id = normalize_element_id(element_id) or (element_id or "").strip().lower()
    if not norm_id:
        return None
    for el in elements:
        el_id = (el.id or "").strip().lower()
        if el_id and el_id == norm_id:
            return el
        stable_id = str((el.properties or {}).get("stable_id") or "").strip().lower()
        if stable_id and stable_id == norm_id:
            return el
    return None


def parse_explicit_coordinates(query_text: str) -> Optional[Tuple[int, int]]:
    """Parse explicit coordinate queries like 'coords:500,400', '(500, 400)', or 'x=500, y=400'."""
    q = (query_text or "").strip()
    if not q:
        return None
    patterns = (
        r"^(?:coords?|point|pos|position)\s*[:=]?\s*\(?\s*(-?\d+)\s*,\s*(-?\d+)\s*\)?$",
        r"^\(\s*(-?\d+)\s*,\s*(-?\d+)\s*\)$",
        r"^x\s*=\s*(-?\d+)\s*[,;\s]\s*y\s*=\s*(-?\d+)$",
        r"^(-?\d+)\s*,\s*(-?\d+)$",
    )
    for pat in patterns:
        m = re.match(pat, q, flags=re.IGNORECASE)
        if m:
            return int(m.group(1)), int(m.group(2))
    return None


def compute_safe_hit_point(
    element: UIElement,
    window: Optional[GUIWindow] = None,
    screen_size: Optional[Tuple[int, int]] = None,
) -> Tuple[int, int]:
    """Compute a safe click coordinate inside element bounds, parent window bounds, and screen bounds."""
    b = element.bounds
    cx, cy = b.center_x, b.center_y

    # Inset slightly from 1px borders on larger widgets
    pad_x = min(4, max(1, b.width // 6)) if b.width >= 6 else 0
    pad_y = min(4, max(1, b.height // 6)) if b.height >= 6 else 0
    min_x = b.x + pad_x
    max_x = max(min_x, b.x + b.width - 1 - pad_x)
    min_y = b.y + pad_y
    max_y = max(min_y, b.y + b.height - 1 - pad_y)

    # Intersect with parent window bounds if the element overlaps the window
    if window is not None and window.bounds.width > 8 and window.bounds.height > 8:
        wb = window.bounds
        w_min_x, w_max_x = wb.x + 2, wb.x + wb.width - 3
        w_min_y, w_max_y = wb.y + 2, wb.y + wb.height - 3
        if min_x <= w_max_x and max_x >= w_min_x and min_y <= w_max_y and max_y >= w_min_y:
            min_x = max(min_x, w_min_x)
            max_x = min(max_x, w_max_x)
            min_y = max(min_y, w_min_y)
            max_y = min(max_y, w_max_y)

    # Clamp to virtual screen bounds and avoid (0, 0) hot-corner trigger
    sw, sh = screen_size if screen_size and screen_size[0] > 0 and screen_size[1] > 0 else _get_screen_dimensions()
    if sw > 4 and sh > 4:
        min_x = max(1, min(sw - 2, min_x))
        max_x = max(min_x, min(sw - 2, max_x))
        min_y = max(1, min(sh - 2, min_y))
        max_y = max(min_y, min(sh - 2, max_y))

    safe_x = max(min_x, min(max_x, cx))
    safe_y = max(min_y, min(max_y, cy))
    return safe_x, safe_y


def extract_inline_window_qualifier(query_text: str) -> Tuple[str, Optional[str]]:
    """Extract inline window qualifiers such as 'Save in Notes' or 'Close @ Preferences'."""
    q = (query_text or "").strip()
    if not q:
        return q, None
    for pattern in (
        r"^(.+?)\s+(?:in|inside|on)\s+window\s+['\"]?([^'\"]+)['\"]?$",
        r"^(.+?)\s+@\s*['\"]?([^'\"]+)['\"]?$",
        r"^(.+?)\s+in\s+['\"]([^'\"]+)['\"]$",
        r"^(.+?)\s+in\s+([A-Z][\w\s.-]{1,40})$",
    ):
        m = re.match(pattern, q)
        if m:
            core = m.group(1).strip()
            win_hint = m.group(2).strip()
            if core and win_hint:
                return core, win_hint
    return q, None


def compute_text_score(target_text: str, element_text: str, aliases: Optional[List[str]] = None) -> float:
    best = _compute_single_text_score(target_text, element_text)
    if aliases and best < 1.0:
        for alias in aliases:
            best = max(best, _compute_single_text_score(target_text, str(alias)))
    return best


def ground_element(
    query_text: str,
    elements: List[UIElement],
    config: GUIConfig,
    active_window: Optional[GUIWindow] = None,
    element_id: Optional[str] = None,
) -> GroundingResult:
    """Ground an element using direct IDs, coordinates, text similarity, spatial hints, and window context."""
    # 1. Explicit coordinate grounding (works even if elements list is only canvas/sparse)
    explicit_coords = parse_explicit_coordinates(query_text)
    if explicit_coords is not None:
        cx, cy = explicit_coords
        synthetic = UIElement(
            id=f"coords-{cx}-{cy}",
            text=f"({cx}, {cy})",
            type="coordinate",
            bounds=BoundingBox(x=max(0, cx - 4), y=max(0, cy - 4), width=8, height=8),
            source="coordinate",
            confidence=1.0,
            properties={
                "app": active_window.app_name if active_window else None,
                "window": active_window.title if active_window else None,
                "window_id": active_window.id if active_window else None,
            },
        )
        sx, sy = compute_safe_hit_point(synthetic, active_window)
        synthetic.bounds = BoundingBox(x=max(0, sx - 4), y=max(0, sy - 4), width=8, height=8)
        return GroundingResult(
            target=synthetic,
            confidence=1.0,
            margin=1.0,
            status="success",
            candidates=[synthetic],
        )

    if not elements:
        return GroundingResult(
            target=None,
            confidence=0.0,
            margin=0.0,
            status="not_found",
            reason="No elements available",
        )

    # 2. Direct element_id or query ID lookup
    lookup_id = element_id or normalize_element_id(query_text)
    if lookup_id:
        matched_el = resolve_by_element_id(lookup_id, elements)
        if matched_el is not None:
            return GroundingResult(
                target=matched_el,
                confidence=1.0,
                margin=1.0,
                status="success",
                candidates=[matched_el],
            )

    q_clean = (query_text or "").strip().lower()
    for el in elements:
        el_id = (el.id or "").strip().lower()
        if el_id and el_id == q_clean and el_id != (el.text or "").strip().lower():
            return GroundingResult(
                target=el,
                confidence=1.0,
                margin=1.0,
                status="success",
                candidates=[el],
            )

    # 3. Check for inline window qualifier (e.g., "Save in Editor B")
    core_query, inline_win_hint = extract_inline_window_qualifier(query_text)
    has_inline_win_match = False
    if inline_win_hint:
        wh_low = inline_win_hint.lower()
        has_inline_win_match = any(
            wh_low in str((e.properties or {}).get("window") or "").lower()
            or wh_low in str((e.properties or {}).get("app") or "").lower()
            or wh_low == str((e.properties or {}).get("window_id") or "").lower()
            for e in elements
        )

    screen_w, screen_h = _get_screen_dimensions()
    query_lower = (query_text or "").lower()
    targets_self_app = "yolo" in query_lower or "ciel" in query_lower

    scored_candidates = []

    for el in elements:
        props = el.properties or {}
        aliases = props.get("aliases") if isinstance(props.get("aliases"), list) else None

        # 1. Text Score
        text_score = compute_text_score(query_text, el.text, aliases=aliases)
        if has_inline_win_match and core_query:
            text_score = max(text_score, compute_text_score(core_query, el.text, aliases=aliases))
        score = config.weight_text * text_score

        # 2. Role Score
        el_type = el.type.lower()
        is_interactive = el_type in _INTERACTIVE_ELEMENT_TYPES and not (
            el_type == "text" and el.source in {"ocr", "merged"}
        )
        role_score = 1.0 if is_interactive else 0.5
        score += config.weight_role * role_score

        # 3. Window & Multi-Window Disambiguation Score
        window_score, window_bonus = _compute_window_context_score(
            el,
            active_window=active_window,
            inline_win_hint=inline_win_hint if has_inline_win_match else None,
        )
        score += config.weight_window * window_score + window_bonus

        el_app = str(props.get("app", "") or "").lower()
        if el_app in {"yolo-desktop", "yolo_desktop"} and not targets_self_app:
            score = max(0.0, score - 0.25)

        # 4. Spatial hints from query_text
        spatial_score = 0.0
        words = set(re.findall(r"\b\w+\b", query_lower))
        if "top" in words and el.bounds.center_y < screen_h * 0.4:
            spatial_score += 0.5
        if "bottom" in words and el.bounds.center_y > screen_h * 0.6:
            spatial_score += 0.5
        if "left" in words and el.bounds.center_x < screen_w * 0.4:
            spatial_score += 0.5
        if "right" in words and el.bounds.center_x > screen_w * 0.6:
            spatial_score += 0.5
        if not words.intersection({"top", "bottom", "left", "right"}):
            spatial_score = 0.5

        score += config.weight_spatial * spatial_score
        score += config.weight_context * text_score

        scored_candidates.append((score, text_score, el))

    scored_candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)

    top_score, top_text_score, top_el = scored_candidates[0]
    second_score = scored_candidates[1][0] if len(scored_candidates) > 1 else 0.0
    second_text_score = scored_candidates[1][1] if len(scored_candidates) > 1 else 0.0
    second_el = scored_candidates[1][2] if len(scored_candidates) > 1 else None

    margin = top_score - second_score

    if top_score < config.min_match_confidence:
        return GroundingResult(
            target=None,
            confidence=top_score,
            margin=margin,
            status="not_found",
            candidates=[el for _, _, el in scored_candidates[:5]],
            reason=f"Confidence {top_score:.2f} below threshold {config.min_match_confidence}",
        )

    is_unique_exact_match = top_text_score == 1.0 and second_text_score < 1.0
    is_interactive_over_static = (
        second_el is not None
        and top_text_score >= 0.95
        and top_el.type.lower() in _INTERACTIVE_ELEMENT_TYPES
        and second_el.type.lower() not in _INTERACTIVE_ELEMENT_TYPES
    )
    is_colocated_same_control = False
    if second_el is not None:
        tb, sb = top_el.bounds, second_el.bounds
        same_text_row = (
            normalized_text(top_el.text) == normalized_text(second_el.text)
            and abs(tb.center_y - sb.center_y) <= 24
            and abs(tb.center_x - sb.center_x) <= max(tb.width, sb.width, 64)
        )
        contained_same_row = (
            second_text_score >= 0.75
            and abs(tb.center_y - sb.center_y) <= 20
            and (
                (sb.x <= tb.center_x <= sb.x + sb.width and sb.y <= tb.center_y <= sb.y + sb.height)
                or (tb.x <= sb.center_x <= tb.x + tb.width and tb.y <= sb.center_y <= tb.y + tb.height)
            )
        )
        is_colocated_same_control = same_text_row or contained_same_row

    if (
        len(scored_candidates) > 1
        and margin < config.min_match_margin
        and not is_unique_exact_match
        and not is_interactive_over_static
        and not is_colocated_same_control
    ):
        return GroundingResult(
            target=None,
            confidence=top_score,
            margin=margin,
            status="ambiguous",
            candidates=[el for _, _, el in scored_candidates[:5]],
            reason=f"Ambiguous match. Margin {margin:.2f} below threshold {config.min_match_margin}",
        )

    return GroundingResult(
        target=top_el,
        confidence=top_score,
        margin=margin,
        status="success",
        candidates=[el for _, _, el in scored_candidates[:5]],
    )


def _strip_role_words(text: str) -> str:
    tokens = [w for w in re.findall(r"\b\w+\b", text.lower()) if w not in _ROLE_WORDS]
    return " ".join(tokens).strip()


def _compute_single_text_score(target_text: str, element_text: str) -> float:
    t_text = normalized_text(target_text)
    e_text = normalized_text(element_text)

    if not t_text or not e_text:
        return 0.0
    if t_text == e_text:
        return 1.0

    t_core = _strip_role_words(t_text)
    e_core = _strip_role_words(e_text)
    if t_core and e_core and t_core == e_core:
        return 0.95

    if re.search(r"(?:^|\b)" + re.escape(t_text) + r"(?:\b|$)", e_text):
        ratio = len(t_text) / max(len(e_text), 1)
        return 0.82 + 0.12 * ratio

    if len(e_text) >= 2 and re.search(r"(?:^|\b)" + re.escape(e_text) + r"(?:\b|$)", t_text):
        ratio = len(e_text) / max(len(t_text), 1)
        return 0.80 + 0.12 * ratio

    if len(t_text) >= 4 and t_text in e_text:
        ratio = len(t_text) / max(len(e_text), 1)
        return max(0.75, 0.70 + 0.20 * ratio)

    matcher = difflib.SequenceMatcher(None, t_text, e_text)
    return matcher.ratio()


def _compute_window_context_score(
    el: UIElement,
    active_window: Optional[GUIWindow],
    inline_win_hint: Optional[str] = None,
) -> Tuple[float, float]:
    """Return (window_score 0..1, bonus) prioritizing exact window title/ID over app_name."""
    props = el.properties or {}
    el_app = str(props.get("app", "") or "").strip().lower()
    el_win = str(props.get("window", "") or "").strip().lower()
    el_win_id = str(props.get("window_id", "") or "").strip().lower()

    bonus = 0.0
    if inline_win_hint:
        wh = inline_win_hint.strip().lower()
        if (
            (el_win and (wh == el_win or wh in el_win))
            or (el_win_id and wh == el_win_id)
            or (el_app and (wh == el_app or wh in el_app))
        ):
            bonus += 0.18
        elif el_win or el_app or el_win_id:
            bonus -= 0.18

    if active_window is None or active_window.bounds.width <= 0 or active_window.bounds.height <= 0:
        return 0.75, bonus

    aw = active_window.bounds
    aw_id = (active_window.id or "").strip().lower()
    aw_title = (active_window.title or "").strip().lower()
    aw_app = (active_window.app_name or "").strip().lower()
    in_bounds = (
        aw.x <= el.bounds.center_x <= aw.x + aw.width
        and aw.y <= el.bounds.center_y <= aw.y + aw.height
    )

    # 1. Exact window ID or window title match/mismatch (distinguishes two windows of the same app!)
    if el_win_id and aw_id:
        if el_win_id == aw_id:
            return 1.0, bonus + 0.08
        return 0.15, bonus - 0.10

    if el_win and aw_title:
        if el_win == aw_title:
            return (1.0, bonus + 0.08) if in_bounds else (0.85, bonus)
        return 0.15, bonus - 0.10

    # 2. App name + spatial bounds check
    if aw_app and el_app:
        if aw_app in el_app or el_app in aw_app:
            if in_bounds:
                return 1.0, bonus + 0.05
            return 0.35, bonus - 0.08
        if el_app == "gnome-shell" and aw_app != "gnome-shell":
            return (0.5 if not in_bounds else 0.35), bonus
        return 0.25, bonus

    if in_bounds:
        return 1.0, bonus
    return 0.3, bonus


def _get_screen_dimensions() -> Tuple[int, int]:
    try:
        from tools.gui.backend import get_display_layout
        layout = get_display_layout()
        if layout.virtual_width > 0 and layout.virtual_height > 0:
            return layout.virtual_width, layout.virtual_height
    except Exception:
        pass
    return 1920, 1080
