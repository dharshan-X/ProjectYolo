"""Grounded high-level GUI observation, search, window management, and action execution."""

import json
import math
from typing import Any, Dict, List, Optional, Tuple

from tools.base import audit_log
from tools.gui.backend import (
    emit_click,
    emit_drag,
    emit_key,
    emit_move,
    emit_scroll,
    emit_type,
    focus_window,
)
from tools.gui.canvas import (
    is_canvas_window,
    requires_cursor_preposition,
    resolve_canvas_coordinates,
)
from tools.gui.config import GUIConfig
from tools.gui.engine import capture_state, wait_for_stability
from tools.gui.grounding import (
    compute_safe_hit_point,
    extract_inline_window_qualifier,
    ground_element,
    normalize_element_id,
)
from tools.gui.models import (
    BoundingBox,
    GroundingResult,
    GUIErrorReason,
    GUIState,
    GUIWindow,
    UIElement,
)
from tools.gui.verification import format_error, verify_transition_detailed
from tools.registry import register_tool

_LAST_ID_SNAPSHOT: Dict[str, UIElement] = {}
_LAST_TARGET_WINDOW: Optional[str] = None

_WINDOW_ALIASES = {
    "console": "kgx",
    "kgx": "console",
    "terminal": "gnome-terminal",
    "files": "nautilus",
    "nautilus": "files",
    "web": "epiphany",
    "epiphany": "web",
    "document viewer": "evince",
    "evince": "document viewer",
    "image viewer": "loupe",
    "loupe": "image viewer",
    "text editor": "texteditor",
    "vscode": "code",
    "code": "vscode",
    "blender": "org.blender.blender",
    "gimp": "org.gimp.gimp",
    "inkscape": "org.inkscape.inkscape",
    "krita": "org.kde.krita",
}

_VALID_ACTIONS = frozenset({
    "click",
    "double_click",
    "type",
    "scroll",
    "press_key",
    "drag",
    "orbit",
    "pan",
    "zoom",
})


@register_tool()
def gui_focus_window(window: str, config: Optional[GUIConfig] = None) -> str:
    """Focus and bring to the foreground a desktop window matching title, app name, or id."""
    global _LAST_TARGET_WINDOW
    config = config or GUIConfig.load()
    try:
        focused = focus_window(window)
        if focused:
            _LAST_TARGET_WINDOW = window
            wait_for_stability(config)
        state = capture_state(config)
        if not focused:
            audit_log("gui_focus_window", {"window": window}, "error", "Window not found")
            return format_error(
                GUIErrorReason.ELEMENT_NOT_FOUND.value,
                f"Could not find or focus window matching '{window}'",
                {
                    "available_windows": [
                        {
                            "id": w.id,
                            "title": w.title,
                            "app": w.app_name,
                            "workspace": w.workspace,
                            "on_active_workspace": w.on_active_workspace,
                        }
                        for w in state.windows
                    ]
                },
            )
        res = _format_success({
            "focused_query": window,
            "active_window": state.active_window.title if state.active_window else None,
            "state_id": state.state_id,
            "windows": [
                {
                    "id": w.id,
                    "title": w.title,
                    "active": w.is_active,
                    "app": w.app_name,
                    "workspace": w.workspace,
                    "on_active_workspace": w.on_active_workspace,
                }
                for w in state.windows
            ],
        })
        audit_log("gui_focus_window", {"window": window}, "success", "Window focused")
        return res
    except Exception as e:
        audit_log("gui_focus_window", {"window": window}, "error", str(e))
        return format_error(GUIErrorReason.BACKEND_ERROR.value, str(e))


@register_tool()
def gui_observe(config: Optional[GUIConfig] = None, window: Optional[str] = None) -> str:
    global _LAST_TARGET_WINDOW
    if isinstance(config, str):
        window, config = config, None
    config = config or GUIConfig.load()
    try:
        if window:
            _LAST_TARGET_WINDOW = window
            try:
                focus_window(window)
                wait_for_stability(config)
            except Exception:
                pass
        state = capture_state(config)
        _LAST_ID_SNAPSHOT.clear()
        for e in state.elements:
            if e.id:
                _LAST_ID_SNAPSHOT[e.id.strip().lower()] = e
            stable_id = str((e.properties or {}).get("stable_id") or "").strip().lower()
            if stable_id:
                _LAST_ID_SNAPSHOT[stable_id] = e
        target_win = _select_grounding_window(state, window)
        elements = _filter_elements_for_state(state, target_win, explicit_window=bool(window))
        res = _format_success({
            "state_id": state.state_id,
            "active_window": state.active_window.title if state.active_window else None,
            "element_count": len(elements),
            "windows": [
                {
                    "id": w.id,
                    "title": w.title,
                    "active": w.is_active,
                    "app": w.app_name,
                    "workspace": w.workspace,
                    "on_active_workspace": w.on_active_workspace,
                    "bounds": [w.bounds.x, w.bounds.y, w.bounds.width, w.bounds.height],
                }
                for w in state.windows
            ],
            "elements": [_serialize_element(e) for e in elements[: config.max_elements]],
        })
        audit_log("gui_observe", {"window": window} if window else {}, "success", "Screen observed successfully")
        return res
    except Exception as e:
        audit_log("gui_observe", {"window": window} if window else {}, "error", str(e))
        return format_error(GUIErrorReason.BACKEND_ERROR.value, str(e))


@register_tool()
def gui_find(
    query: str = "",
    config: Optional[GUIConfig] = None,
    window: Optional[str] = None,
    element_id: Optional[str] = None,
) -> str:
    global _LAST_TARGET_WINDOW
    if isinstance(config, str):
        window, config = config, None
    config = config or GUIConfig.load()
    effective_query = query or element_id or ""
    if not window and effective_query:
        _, inline_win = extract_inline_window_qualifier(effective_query)
        if inline_win:
            window = inline_win
    try:
        if window:
            _LAST_TARGET_WINDOW = window
            try:
                focus_window(window)
                wait_for_stability(config)
            except Exception:
                pass
        state = capture_state(config)
        target_win = _select_grounding_window(state, window)
        elements = _filter_elements_for_state(state, target_win, explicit_window=bool(window))
        lookup_token = element_id or effective_query
        ground_res = _resolve_snapshot_element(lookup_token, elements, state.elements, target_win=target_win)
        if ground_res is None:
            ground_res = ground_element(effective_query, elements, config, target_win, element_id=element_id)
            if (
                ground_res.status == "not_found"
                and len(elements) < len(state.elements)
                and (element_id is not None or _extract_explicit_id(effective_query) is not None)
            ):
                ground_res = ground_element(effective_query, state.elements, config, target_win, element_id=element_id)

        if ground_res.status == "not_found":
            audit_log("gui_find", {"query": effective_query, "window": window}, "error", ground_res.reason or "Element not found")
            return format_error(
                GUIErrorReason.ELEMENT_NOT_FOUND.value,
                ground_res.reason or "Element not found",
                {
                    "candidates": [c.text for c in ground_res.candidates],
                    "candidate_elements": [_serialize_element(c) for c in ground_res.candidates],
                    "active_window": state.active_window.title if state.active_window else None,
                },
            )

        if ground_res.status == "ambiguous":
            audit_log("gui_find", {"query": effective_query, "window": window}, "error", "Ambiguous match")
            return format_error(
                GUIErrorReason.AMBIGUOUS_MATCH.value,
                ground_res.reason or "Multiple candidates match the query too closely",
                {
                    "candidates": [c.text for c in ground_res.candidates],
                    "candidate_elements": [_serialize_element(c) for c in ground_res.candidates],
                },
            )

        el = ground_res.target
        if el.id:
            _LAST_ID_SNAPSHOT[el.id.strip().lower()] = el
        explicit_id = _extract_explicit_id(lookup_token)
        if explicit_id:
            _LAST_ID_SNAPSHOT[explicit_id] = el
        screen_dims = (state.layout.virtual_width, state.layout.virtual_height) if state.layout else (1920, 1080)
        hit_x, hit_y = compute_safe_hit_point(el, target_win, screen_size=screen_dims)
        target_payload = _serialize_element(el)
        target_payload["center"] = [hit_x, hit_y]
        target_payload["confidence"] = ground_res.confidence
        res = _format_success({
            "state_id": state.state_id,
            "target": target_payload,
        })
        audit_log("gui_find", {"query": effective_query, "found": el.text}, "success", "Element found")
        return res
    except Exception as e:
        audit_log("gui_find", {"query": effective_query}, "error", str(e))
        return format_error(GUIErrorReason.BACKEND_ERROR.value, str(e))


@register_tool()
def gui_action(
    query: str,
    action_type: str,
    action_args: Optional[dict] = None,
    config: Optional[GUIConfig] = None,
    window: Optional[str] = None,
    element_id: Optional[str] = None,
) -> str:
    global _LAST_TARGET_WINDOW
    if isinstance(config, str):
        window, config = config, None
    config = config or GUIConfig.load()
    action_args = action_args or {}
    window = window or action_args.get("window")
    element_id = element_id or action_args.get("element_id")
    effective_query = query or element_id or ""
    if not window and effective_query and action_type != "press_key":
        _, inline_win = extract_inline_window_qualifier(effective_query)
        if inline_win:
            window = inline_win
    try:
        if action_type not in _VALID_ACTIONS:
            return format_error("invalid_action", f"Unknown action: {action_type}")
        if action_type == "drag" and not all(type(action_args.get(k)) is int for k in ("to_x", "to_y")):
            return format_error("invalid_action", "Drag requires integer to_x and to_y coordinates from an observation.")
        if action_type == "type" and not isinstance(action_args.get("text"), str):
            return format_error("invalid_action", "Type requires text.")

        if window:
            _LAST_TARGET_WINDOW = window
            try:
                focus_window(window)
                wait_for_stability(config)
            except Exception:
                pass

        state_before = capture_state(config)
        target_win = _select_grounding_window(state_before, window)
        screen_dims = (
            (state_before.layout.virtual_width, state_before.layout.virtual_height)
            if state_before.layout
            else (1920, 1080)
        )

        target, x, y, ground_err = _ground_action_target(
            effective_query=effective_query,
            element_id=element_id,
            action_type=action_type,
            action_args=action_args,
            state_before=state_before,
            target_win=target_win,
            explicit_window=bool(window),
            config=config,
            screen_dims=screen_dims,
        )
        if ground_err is not None:
            return ground_err

        _ensure_target_window_focused(target, target_win, state_before)
        _execute_grounded_input(action_type, action_args, effective_query, target, target_win, x, y)

        wait_for_stability(config)
        state_after = capture_state(config)
        details = verify_transition_detailed(
            state_before,
            state_after,
            target=target,
            action_type=action_type,
            target_xy=(x, y) if (x is not None and y is not None) else None,
        )
        changed = bool(details["changed"])
        message = str(details["message"])
        if not changed:
            return format_error(
                GUIErrorReason.VERIFICATION_FAILED.value,
                "Input was sent, but the requested outcome is unverified. " + message,
                {
                    "action_sent": True,
                    "state_id": state_after.state_id,
                    "verification_details": details,
                },
            )
        audit_log("gui_action", {"query": effective_query, "action": action_type, "window": window}, "success", message)
        return _format_success({
            "action": action_type,
            "target": target.text if target else effective_query,
            "target_id": target.id if target else element_id,
            "target_window": (target.properties or {}).get("window") if target else (target_win.title if target_win else None),
            "coordinates": [x, y] if (x is not None and y is not None) else None,
            "verification": message,
            "verification_details": details,
            "state_id": state_after.state_id,
        })
    except Exception as e:
        audit_log("gui_action", {"query": effective_query, "action": action_type}, "error", str(e))
        return format_error(GUIErrorReason.BACKEND_ERROR.value, str(e))


def _ground_action_target(
    effective_query: str,
    element_id: Optional[str],
    action_type: str,
    action_args: dict,
    state_before: GUIState,
    target_win: Optional[GUIWindow],
    explicit_window: bool,
    config: GUIConfig,
    screen_dims: Tuple[int, int],
) -> Tuple[Optional[UIElement], Optional[int], Optional[int], Optional[str]]:
    # 1. Explicit pixel or normalized relative coordinates in action_args
    if isinstance(action_args.get("x"), int) and isinstance(action_args.get("y"), int):
        raw_x, raw_y = int(action_args["x"]), int(action_args["y"])
        synthetic = UIElement(
            id=f"coords-{raw_x}-{raw_y}",
            text=effective_query or f"({raw_x}, {raw_y})",
            type="coordinate",
            bounds=BoundingBox(max(0, raw_x - 4), max(0, raw_y - 4), 8, 8),
            source="coordinate",
            properties={"window": target_win.title if target_win else None},
        )
        sx, sy = compute_safe_hit_point(synthetic, target_win, screen_size=screen_dims)
        return synthetic, sx, sy, None

    if isinstance(action_args.get("rel_x"), (int, float)) and isinstance(action_args.get("rel_y"), (int, float)):
        sx, sy = resolve_canvas_coordinates(
            target_win, float(action_args["rel_x"]), float(action_args["rel_y"]), screen_size=screen_dims
        )
        synthetic = UIElement(
            id=f"rel-coords-{sx}-{sy}",
            text=effective_query or f"({sx}, {sy})",
            type="canvas_region",
            bounds=BoundingBox(max(0, sx - 8), max(0, sy - 8), 16, 16),
            source="canvas",
            properties={"window": target_win.title if target_win else None, "is_canvas": True},
        )
        return synthetic, sx, sy, None

    # 2. For press_key without a separate region target, only ground if targeting a canvas region or element_id
    if action_type == "press_key":
        key_arg = action_args.get("key")
        has_region_target = bool(element_id) or (bool(key_arg) and effective_query.strip().lower() != str(key_arg).strip().lower())
        if not has_region_target:
            if is_canvas_window(target_win, state_before.elements):
                cx, cy = resolve_canvas_coordinates(target_win, 0.45, 0.45, screen_size=screen_dims)
                return None, cx, cy, None
            return None, None, None, None

    elements = _filter_elements_for_state(state_before, target_win, explicit_window=explicit_window)
    lookup_token = element_id or effective_query
    grounded = _resolve_snapshot_element(lookup_token, elements, state_before.elements, target_win=target_win)
    if grounded is None:
        grounded = ground_element(effective_query, elements, config, target_win, element_id=element_id)
        if (
            grounded.status == "not_found"
            and len(elements) < len(state_before.elements)
            and (element_id is not None or _extract_explicit_id(effective_query) is not None)
        ):
            grounded = ground_element(effective_query, state_before.elements, config, target_win, element_id=element_id)

    if (grounded.status != "success" or not grounded.target) and action_type in {"orbit", "pan", "zoom"}:
        cx, cy = resolve_canvas_coordinates(target_win, 0.45, 0.45, screen_size=screen_dims)
        fallback_el = UIElement(
            id="canvas-viewport-fallback",
            text=effective_query or "3D Viewport",
            type="canvas_region",
            bounds=BoundingBox(max(0, cx - 32), max(0, cy - 32), 64, 64),
            source="canvas",
            properties={"window": target_win.title if target_win else None, "is_canvas": True},
        )
        return fallback_el, cx, cy, None

    if grounded.status != "success" or not grounded.target:
        if action_type == "press_key":
            return None, None, None, None
        err = format_error(
            "ambiguous_match" if grounded.status == "ambiguous" else "element_not_found",
            grounded.reason or "Could not ground target for action",
            {
                "candidates": [c.text for c in grounded.candidates],
                "candidate_elements": [_serialize_element(c) for c in grounded.candidates],
            }
            if grounded.candidates
            else None,
        )
        return None, None, None, err

    target = grounded.target
    sx, sy = compute_safe_hit_point(target, target_win, screen_size=screen_dims)
    return target, sx, sy, None


def _ensure_target_window_focused(
    target: Optional[UIElement],
    target_win: Optional[GUIWindow],
    state: GUIState,
) -> None:
    """If the target element belongs to an unfocused window while another window is active, focus it first."""
    if not state.windows or len(state.windows) <= 1:
        return
    desired_query = None
    if target is not None:
        props = target.properties or {}
        win_id = str(props.get("window_id") or "").strip()
        win_title = str(props.get("window") or "").strip()
        for w in state.windows:
            if (win_id and w.id == win_id) or (win_title and w.title == win_title):
                if not w.is_active:
                    desired_query = w.id or w.title or w.app_name
                break
    elif target_win is not None and not target_win.is_active:
        desired_query = target_win.id or target_win.title or target_win.app_name

    if desired_query:
        try:
            focus_window(str(desired_query))
        except Exception:
            pass


def _execute_grounded_input(
    action_type: str,
    action_args: dict,
    effective_query: str,
    target: Optional[UIElement],
    target_win: Optional[GUIWindow],
    x: Optional[int],
    y: Optional[int],
) -> None:
    if action_type in {"click", "double_click"}:
        emit_click(
            x,
            y,
            button=action_args.get("button", "left"),
            clicks=2 if action_type == "double_click" else action_args.get("clicks", 1),
        )
    elif action_type == "type":
        emit_click(x, y)
        emit_type(action_args["text"])
    elif action_type == "scroll":
        if x is not None and y is not None and requires_cursor_preposition(target, target_win, "scroll"):
            try:
                emit_move(x, y)
            except Exception:
                pass
        emit_scroll(action_args.get("clicks", -10), x or 0, y or 0)
    elif action_type == "press_key":
        if x is not None and y is not None and requires_cursor_preposition(target, target_win, "press_key"):
            try:
                emit_move(x, y)
            except Exception:
                pass
        emit_key(action_args.get("key", effective_query))
    elif action_type == "drag":
        drag_btn = action_args.get("button")
        if drag_btn and drag_btn != "left":
            emit_drag(
                x,
                y,
                action_args["to_x"],
                action_args["to_y"],
                duration=action_args.get("duration", 0.5),
                button=drag_btn,
            )
        else:
            emit_drag(
                x,
                y,
                action_args["to_x"],
                action_args["to_y"],
                duration=action_args.get("duration", 0.5),
            )
    elif action_type == "orbit":
        dx = int(action_args.get("dx", 120))
        dy = int(action_args.get("dy", -60))
        to_x = int(action_args.get("to_x", (x or 500) + dx))
        to_y = int(action_args.get("to_y", (y or 400) + dy))
        emit_drag(x or 500, y or 400, to_x, to_y, duration=action_args.get("duration", 0.35), button="middle")
    elif action_type == "pan":
        dx = int(action_args.get("dx", 100))
        dy = int(action_args.get("dy", 60))
        to_x = int(action_args.get("to_x", (x or 500) + dx))
        to_y = int(action_args.get("to_y", (y or 400) + dy))
        emit_drag(x or 500, y or 400, to_x, to_y, duration=action_args.get("duration", 0.35), button="middle")
    elif action_type == "zoom":
        clicks = int(action_args.get("clicks", 5))
        if x is not None and y is not None:
            try:
                emit_move(x, y)
            except Exception:
                pass
        emit_scroll(clicks, x or 500, y or 400)


def _format_success(result: dict) -> str:
    return json.dumps({"status": "success", "data": result})


def _serialize_element(e: UIElement) -> Dict[str, Any]:
    props = e.properties or {}
    item: Dict[str, Any] = {
        "id": e.id,
        "text": e.text,
        "type": e.type,
        "app": props.get("app"),
        "window": props.get("window"),
        "window_id": props.get("window_id"),
        "bounds": [e.bounds.x, e.bounds.y, e.bounds.width, e.bounds.height],
    }
    if props.get("states"):
        item["states"] = list(props["states"])
    return item


def _extract_explicit_id(query: Optional[str]) -> Optional[str]:
    return normalize_element_id(query)


def _resolve_snapshot_element(
    query: str,
    filtered_elements: List[UIElement],
    all_elements: List[UIElement],
    target_win: Optional[GUIWindow] = None,
) -> Optional[GroundingResult]:
    q_id = _extract_explicit_id(query)
    if not q_id:
        return None

    prev_el = _LAST_ID_SNAPSHOT.get(q_id)
    if prev_el is None:
        return None

    search_pool = list(filtered_elements) + [e for e in all_elements if e not in filtered_elements]
    prev_text = (prev_el.text or "").strip().lower()
    prev_type = (prev_el.type or "").strip().lower()
    prev_app = str((prev_el.properties or {}).get("app", "") or "").lower()
    prev_win = str((prev_el.properties or {}).get("window", "") or "").lower()
    prev_win_id = str((prev_el.properties or {}).get("window_id", "") or "").lower()

    for el in search_pool:
        el_id = (el.id or "").strip().lower()
        el_stable = str((el.properties or {}).get("stable_id") or "").strip().lower()
        if el_id == q_id or (el_stable and el_stable == q_id):
            same_text = (el.text or "").strip().lower() == prev_text
            same_type = (el.type or "").strip().lower() == prev_type
            dist = math.hypot(
                el.bounds.center_x - prev_el.bounds.center_x,
                el.bounds.center_y - prev_el.bounds.center_y,
            )
            if same_text and same_type and dist <= 64:
                return GroundingResult(
                    target=el,
                    confidence=1.0,
                    margin=1.0,
                    status="success",
                    candidates=[el],
                )
            break

    best_el = None
    best_dist = 65.0
    for el in search_pool:
        if (el.text or "").strip().lower() != prev_text:
            continue
        if (el.type or "").strip().lower() != prev_type:
            continue
        el_app = str((el.properties or {}).get("app", "") or "").lower()
        if prev_app and el_app and prev_app != el_app:
            continue
        el_win = str((el.properties or {}).get("window", "") or "").lower()
        el_win_id = str((el.properties or {}).get("window_id", "") or "").lower()
        if prev_win_id and el_win_id and prev_win_id != el_win_id:
            continue
        if prev_win and el_win and prev_win != el_win:
            continue
        dist = math.hypot(
            el.bounds.center_x - prev_el.bounds.center_x,
            el.bounds.center_y - prev_el.bounds.center_y,
        )
        if dist < best_dist:
            best_dist = dist
            best_el = el

    if best_el is not None:
        return GroundingResult(
            target=best_el,
            confidence=1.0,
            margin=1.0,
            status="success",
            candidates=[best_el],
        )

    return None


def _match_window(windows: List[GUIWindow], query: str) -> Optional[GUIWindow]:
    q = (query or "").strip().lower()
    if not q:
        return None
    q_variants = {q}
    if q in _WINDOW_ALIASES:
        q_variants.add(_WINDOW_ALIASES[q])
    if "." in q:
        q_variants.add(q.rsplit(".", 1)[-1])

    for w in windows:
        app = (w.app_name or "").lower()
        app_tail = app.rsplit(".", 1)[-1] if "." in app else app
        if q_variants & {w.id.lower(), w.title.lower(), app, app_tail}:
            return w
    for w in windows:
        app = (w.app_name or "").lower()
        if any(qv in w.title.lower() or (app and qv in app) for qv in q_variants):
            return w
    return None


def _is_window_occluded_by(inner: GUIWindow, outer: GUIWindow) -> bool:
    ib, ob = inner.bounds, outer.bounds
    if ib.width <= 0 or ib.height <= 0 or ob.width <= 0 or ob.height <= 0:
        return False
    ix1 = max(ib.x, ob.x)
    iy1 = max(ib.y, ob.y)
    ix2 = min(ib.x + ib.width, ob.x + ob.width)
    iy2 = min(ib.y + ib.height, ob.y + ob.height)
    if ix2 <= ix1 or iy2 <= iy1:
        return False
    inter_area = (ix2 - ix1) * (iy2 - iy1)
    inner_area = ib.width * ib.height
    return inter_area >= 0.75 * inner_area


def _filter_elements_for_state(
    state: GUIState,
    target_window: Optional[GUIWindow] = None,
    explicit_window: bool = False,
) -> List[UIElement]:
    elements = list(state.elements)
    if not elements:
        return elements

    # 1. Explicit window scoping: prefer exact window_id / window title + bounds first, then app fallback
    if explicit_window and target_window is not None:
        win_id = (target_window.id or "").strip().lower()
        win_title = (target_window.title or "").strip().lower()
        win_app = (target_window.app_name or "").strip().lower()
        wb = target_window.bounds

        strict_scoped: List[UIElement] = []
        app_scoped: List[UIElement] = []
        for e in elements:
            props = e.properties or {}
            el_app = str(props.get("app", "") or "").strip().lower()
            el_win = str(props.get("window", "") or "").strip().lower()
            el_win_id = str(props.get("window_id", "") or "").strip().lower()
            in_bounds = (
                wb.width > 0
                and wb.height > 0
                and wb.x <= e.bounds.center_x <= wb.x + wb.width
                and wb.y <= e.bounds.center_y <= wb.y + wb.height
            )
            exact_win_match = bool(
                (win_id and el_win_id and win_id == el_win_id)
                or (win_title and el_win and (win_title == el_win or win_title in el_win))
            )
            explicit_other_win = bool(
                (win_id and el_win_id and win_id != el_win_id)
                or (win_title and el_win and win_title != el_win and win_title not in el_win)
            )
            app_match = bool(
                (win_app and el_app and (win_app in el_app or el_app in win_app))
                or exact_win_match
            )

            if exact_win_match or (not explicit_other_win and in_bounds and (app_match or not el_app)):
                strict_scoped.append(e)
            if (el_app or el_win) and (win_app or win_title):
                if app_match and not explicit_other_win:
                    app_scoped.append(e)
            elif in_bounds:
                app_scoped.append(e)

        if strict_scoped:
            return strict_scoped
        if app_scoped:
            return app_scoped

    # 2. Filter out elements belonging exclusively to apps on inactive workspaces
    if any(not w.on_active_workspace for w in state.windows) and any(w.on_active_workspace for w in state.windows):
        active_apps = {(w.app_name or "").lower() for w in state.windows if w.on_active_workspace and w.app_name}
        inactive_apps = {
            (w.app_name or "").lower() for w in state.windows if not w.on_active_workspace and w.app_name
        } - active_apps
        if inactive_apps:
            filtered = []
            for e in elements:
                el_app = str((e.properties or {}).get("app", "") or "").lower()
                if el_app and any(ia in el_app or el_app in ia for ia in inactive_apps) and not any(
                    aa in el_app or el_app in aa for aa in active_apps
                ):
                    continue
                filtered.append(e)
            if filtered:
                elements = filtered

    # 3. Filter out elements belonging to inactive windows occluded by the active window
    fg_win = target_window or state.active_window
    if fg_win is not None and fg_win.is_active and len(state.windows) > 1:
        fg_app = (fg_win.app_name or "").lower()
        fg_id = (fg_win.id or "").lower()
        fg_title = (fg_win.title or "").lower()
        occluded_apps = set()
        occluded_win_ids = set()
        occluded_win_titles = set()
        visible_apps = {fg_app} if fg_app else set()
        for w in state.windows:
            if w.id == fg_win.id:
                continue
            w_app = (w.app_name or "").lower()
            if not w.is_active and _is_window_occluded_by(w, fg_win):
                if w_app:
                    occluded_apps.add(w_app)
                if w.id:
                    occluded_win_ids.add(w.id.lower())
                if w.title and w.title.lower() != fg_title:
                    occluded_win_titles.add(w.title.lower())
            elif w_app:
                visible_apps.add(w_app)
        occluded_apps -= visible_apps
        if occluded_apps or occluded_win_ids or occluded_win_titles:
            filtered = []
            for e in elements:
                props = e.properties or {}
                el_app = str(props.get("app", "") or "").lower()
                el_win = str(props.get("window", "") or "").lower()
                el_win_id = str(props.get("window_id", "") or "").lower()
                if el_win_id and el_win_id in occluded_win_ids and el_win_id != fg_id:
                    continue
                if el_win and el_win in occluded_win_titles and el_win != fg_title:
                    continue
                if el_app and any(oa in el_app or el_app in oa for oa in occluded_apps):
                    continue
                filtered.append(e)
            if filtered:
                elements = filtered

    return elements


def _select_grounding_window(state: GUIState, window_query: Optional[str] = None) -> Optional[GUIWindow]:
    if window_query:
        matched = _match_window(state.windows, window_query)
        if matched:
            return matched

    if _LAST_TARGET_WINDOW:
        sticky = _match_window(state.windows, _LAST_TARGET_WINDOW)
        if sticky and sticky.on_active_workspace:
            return sticky

    aw = state.active_window
    if aw and (aw.app_name or "").lower() in {"yolo-desktop", "yolo_desktop"}:
        other = next(
            (
                w for w in state.windows
                if w.on_active_workspace and (w.app_name or "").lower() not in {"yolo-desktop", "yolo_desktop"}
            ),
            None,
        )
        if other is not None:
            return other
    return aw
