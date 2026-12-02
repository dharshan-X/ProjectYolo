"""Multi-modal visual and accessibility state verification after GUI actions."""

import json
import os
from typing import Any, Dict, List, Optional, Tuple

from tools.gui.image_fallback import compute_pixel_diff_percent, open_image_safe
from tools.gui.models import GUIState, UIElement

try:
    from PIL import Image
except ImportError:
    Image = None  # type: ignore


def verify_transition(
    state_before: GUIState,
    state_after: GUIState,
    target: Optional[UIElement] = None,
    action_type: Optional[str] = None,
    target_xy: Optional[Tuple[int, int]] = None,
) -> Tuple[bool, str]:
    """
    Verification engine for GUI actions.
    Detects observed focus, element text, geometry, property, local ROI pixel, or global pixel changes.
    """
    details = verify_transition_detailed(
        state_before=state_before,
        state_after=state_after,
        target=target,
        action_type=action_type,
        target_xy=target_xy,
    )
    return bool(details["changed"]), str(details["message"])


def verify_transition_detailed(
    state_before: GUIState,
    state_after: GUIState,
    target: Optional[UIElement] = None,
    action_type: Optional[str] = None,
    target_xy: Optional[Tuple[int, int]] = None,
) -> Dict[str, Any]:
    """Return structured multi-channel transition verification details."""
    channels: List[str] = []
    messages: List[str] = []

    before_w = state_before.active_window.title if state_before.active_window else None
    after_w = state_after.active_window.title if state_after.active_window else None

    # 1. Active window focus or window list change
    if before_w != after_w:
        channels.append("window_focus")
        messages.append(f"Window focus changed from '{before_w}' to '{after_w}'")

    before_wins = [(w.id, w.title, w.bounds) for w in (state_before.windows or [])]
    after_wins = [(w.id, w.title, w.bounds) for w in (state_after.windows or [])]
    if before_wins != after_wins and "window_focus" not in channels:
        channels.append("window_set")
        messages.append("Desktop window list or window geometry changed.")

    # 2. Target element state / property transition
    if target is not None:
        state_msg = _check_target_element_transition(target, state_after.elements)
        if state_msg:
            channels.append("target_state")
            messages.append(state_msg)

    # 3. Element tree transition
    before_elements = [(e.text, e.type, e.bounds, e.properties) for e in state_before.elements]
    after_elements = [(e.text, e.type, e.bounds, e.properties) for e in state_after.elements]
    if before_elements != after_elements:
        channels.append("elements")
        if not messages:
            messages.append("Visible UI elements changed; verify the requested outcome in the new state.")

    # 4. Visual pixel verification (Global + Local Target ROI)
    global_pct = 0.0
    roi_pct = 0.0
    if (
        state_before.screenshot_path
        and state_after.screenshot_path
        and state_before.screenshot_path != state_after.screenshot_path
        and os.path.exists(state_before.screenshot_path)
        and os.path.exists(state_after.screenshot_path)
    ):
        try:
            img_a = open_image_safe(state_before.screenshot_path, pil_image_mod=Image)
            img_b = open_image_safe(state_after.screenshot_path, pil_image_mod=Image)
            global_pct = round(compute_pixel_diff_percent(img_a, img_b), 3)

            roi_box = _build_target_roi(target, target_xy)
            if roi_box is not None:
                roi_pct = round(
                    compute_pixel_diff_percent(img_a, img_b, roi=roi_box, sample_size=(128, 128)),
                    3,
                )

            if global_pct >= 0.25:
                channels.append("global_pixel_diff")
                if not messages:
                    messages.append(
                        f"Screen visual content changed ({global_pct:.2f}% pixel delta); verify outcome in the new state."
                    )
            elif roi_pct >= 0.80:
                channels.append("roi_pixel_diff")
                if not messages:
                    messages.append(
                        f"Target region visual content changed ({roi_pct:.2f}% ROI pixel delta); verify outcome in the new state."
                    )
        except Exception:
            pass

    changed = len(channels) > 0
    primary_message = messages[0] if messages else "No observable UI transition was detected."
    return {
        "changed": changed,
        "message": primary_message,
        "channels": channels,
        "global_pixel_delta": global_pct,
        "roi_pixel_delta": roi_pct,
        "active_window_before": before_w,
        "active_window_after": after_w,
    }


def format_error(reason: str, message: str, context: Optional[Dict[str, Any]] = None) -> str:
    return json.dumps({
        "status": "error",
        "reason": reason,
        "message": message,
        "context": context or {},
    })


def _build_target_roi(
    target: Optional[UIElement],
    target_xy: Optional[Tuple[int, int]],
) -> Optional[Tuple[int, int, int, int]]:
    pad = 64
    if target is not None and target.bounds.width > 0 and target.bounds.height > 0:
        b = target.bounds
        return (max(0, b.x - pad), max(0, b.y - pad), max(96, b.width + 2 * pad), max(96, b.height + 2 * pad))
    if target_xy is not None:
        tx, ty = int(target_xy[0]), int(target_xy[1])
        return (max(0, tx - pad), max(0, ty - pad), 2 * pad, 2 * pad)
    return None


def _check_target_element_transition(
    target_before: UIElement,
    elements_after: List[UIElement],
) -> Optional[str]:
    t_id = (target_before.id or "").strip().lower()
    t_stable = str((target_before.properties or {}).get("stable_id") or "").strip().lower()
    before_states = set((target_before.properties or {}).get("states") or [])

    matched_after = None
    for el in elements_after:
        if t_stable and str((el.properties or {}).get("stable_id") or "").strip().lower() == t_stable:
            matched_after = el
            break
        if t_id and (el.id or "").strip().lower() == t_id:
            if abs(el.bounds.center_x - target_before.bounds.center_x) <= 48 and abs(
                el.bounds.center_y - target_before.bounds.center_y
            ) <= 48:
                matched_after = el
                break

    if matched_after is None:
        return None

    after_states = set((matched_after.properties or {}).get("states") or [])
    if before_states != after_states:
        added = sorted(after_states - before_states)
        removed = sorted(before_states - after_states)
        return f"Target element '{target_before.text}' accessibility states changed (added={added}, removed={removed})."

    if (matched_after.text or "") != (target_before.text or ""):
        return f"Target element text changed from '{target_before.text}' to '{matched_after.text}'."

    return None
