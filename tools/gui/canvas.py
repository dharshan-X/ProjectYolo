"""Canvas and 3D viewport support for OpenGL/Vulkan applications such as Blender."""

from typing import Dict, List, Optional, Tuple

from tools.gui.models import BoundingBox, GUIWindow, UIElement

_CANVAS_APPS = frozenset({
    "blender",
    "gimp",
    "inkscape",
    "krita",
    "godot",
    "freecad",
    "kdenlive",
    "darktable",
    "natron",
    "resolve",
})

_BLENDER_REGIONS: Tuple[Tuple[str, str, float, float, float, float, Tuple[str, ...]], ...] = (
    ("topbar", "Top Bar", 0.0, 0.0, 1.0, 0.04, ("top bar", "menu bar", "file menu bar")),
    ("header", "Viewport Header", 0.0, 0.04, 0.78, 0.04, ("viewport header", "header", "mode header")),
    ("toolbar", "Tool Shelf", 0.0, 0.08, 0.06, 0.67, ("tool shelf", "toolbar", "t-panel", "left tools")),
    ("viewport", "3D Viewport", 0.06, 0.08, 0.66, 0.67, ("3d viewport", "viewport", "3d view", "canvas", "scene viewport")),
    ("sidebar", "Sidebar N-Panel", 0.72, 0.08, 0.06, 0.67, ("sidebar", "n-panel", "transform sidebar", "view sidebar")),
    ("outliner", "Outliner", 0.78, 0.04, 0.22, 0.28, ("outliner", "scene collection", "hierarchy")),
    ("properties", "Properties Panel", 0.78, 0.32, 0.22, 0.68, ("properties panel", "properties", "modifiers", "render properties")),
    ("timeline", "Timeline", 0.0, 0.75, 0.78, 0.25, ("timeline", "dope sheet", "playback", "animation timeline")),
)

_GENERIC_CANVAS_REGIONS: Tuple[Tuple[str, str, float, float, float, float, Tuple[str, ...]], ...] = (
    ("center", "Canvas Center", 0.20, 0.15, 0.60, 0.70, ("canvas center", "canvas", "viewport center", "drawing area")),
    ("top-left", "Canvas Top Left", 0.05, 0.08, 0.40, 0.40, ("canvas top left", "top left quadrant")),
    ("top-right", "Canvas Top Right", 0.55, 0.08, 0.40, 0.40, ("canvas top right", "top right quadrant")),
    ("bottom-left", "Canvas Bottom Left", 0.05, 0.52, 0.40, 0.40, ("canvas bottom left", "bottom left quadrant")),
    ("bottom-right", "Canvas Bottom Right", 0.55, 0.52, 0.40, 0.40, ("canvas bottom right", "bottom right quadrant")),
)


def is_blender_window(window: Optional[GUIWindow]) -> bool:
    """Return True when the window belongs to Blender."""
    if window is None:
        return False
    app = (window.app_name or "").lower()
    title = (window.title or "").lower()
    return "blender" in app or title == "blender" or title.startswith("blender ") or " - blender" in title


def is_canvas_window(window: Optional[GUIWindow], elements: Optional[List[UIElement]] = None) -> bool:
    """Return True when a window is a known canvas app or has a large surface with minimal AT-SPI widgets."""
    if window is None:
        return False
    if is_blender_window(window):
        return True

    app = (window.app_name or "").lower()
    title = (window.title or "").lower()
    app_tail = app.rsplit(".", 1)[-1] if "." in app else app
    for token in _CANVAS_APPS:
        if token in app or token == app_tail or token in title:
            return True

    wb = window.bounds
    if wb.width < 400 or wb.height < 300 or elements is None:
        return False

    atspi_in_win = [
        e for e in elements
        if e.source == "atspi" and _point_in_bounds(e.bounds.center_x, e.bounds.center_y, wb)
    ]
    return len(atspi_in_win) == 0


def synthesize_canvas_elements(
    windows: List[GUIWindow],
    existing_elements: List[UIElement],
) -> List[UIElement]:
    """Generate addressable viewport and panel landmarks for canvas windows."""
    synthesized: List[UIElement] = []
    existing_ids = {(e.id or "").lower() for e in existing_elements if e.id}

    canvas_windows = [w for w in windows if w.on_active_workspace and is_canvas_window(w, existing_elements)]
    if not canvas_windows:
        return synthesized

    multi_win = len(canvas_windows) > 1
    for idx, win in enumerate(canvas_windows):
        wb = win.bounds
        if wb.width <= 40 or wb.height <= 40:
            continue

        is_primary = win.is_active or idx == 0
        if is_blender_window(win):
            for key, label, rx, ry, rw, rh, aliases in _BLENDER_REGIONS:
                el_id = f"canvas-blender-{key}" if is_primary and not multi_win else f"canvas-{win.id}-blender-{key}"
                if el_id.lower() in existing_ids:
                    continue
                synthesized.append(_make_region_element(el_id, label, key, aliases, win, rx, ry, rw, rh))
                existing_ids.add(el_id.lower())
                if is_primary and multi_win and f"canvas-blender-{key}" not in existing_ids:
                    primary_id = f"canvas-blender-{key}"
                    synthesized.append(_make_region_element(primary_id, label, key, aliases, win, rx, ry, rw, rh))
                    existing_ids.add(primary_id)

        for key, label, rx, ry, rw, rh, aliases in _GENERIC_CANVAS_REGIONS:
            el_id = f"canvas-{key}" if is_primary and not multi_win else f"canvas-{win.id}-{key}"
            if el_id.lower() in existing_ids:
                continue
            synthesized.append(_make_region_element(el_id, label, key, aliases, win, rx, ry, rw, rh))
            existing_ids.add(el_id.lower())
            if is_primary and multi_win and f"canvas-{key}" not in existing_ids:
                primary_id = f"canvas-{key}"
                synthesized.append(_make_region_element(primary_id, label, key, aliases, win, rx, ry, rw, rh))
                existing_ids.add(primary_id)

    return synthesized


def resolve_canvas_coordinates(
    window: Optional[GUIWindow],
    rel_x: float,
    rel_y: float,
    screen_size: Tuple[int, int] = (1920, 1080),
) -> Tuple[int, int]:
    """Convert normalized (0..1) or percentage (0..100) coordinates into clamped screen coordinates."""
    rx = rel_x / 100.0 if rel_x > 1.0 else rel_x
    ry = rel_y / 100.0 if rel_y > 1.0 else rel_y
    rx = max(0.01, min(0.99, float(rx)))
    ry = max(0.01, min(0.99, float(ry)))

    if window is not None and window.bounds.width > 10 and window.bounds.height > 10:
        wb = window.bounds
        x = int(round(wb.x + wb.width * rx))
        y = int(round(wb.y + wb.height * ry))
        return (
            max(wb.x + 2, min(wb.x + wb.width - 3, x)),
            max(wb.y + 2, min(wb.y + wb.height - 3, y)),
        )

    sw, sh = max(100, screen_size[0]), max(100, screen_size[1])
    x = int(round(sw * rx))
    y = int(round(sh * ry))
    return max(2, min(sw - 3, x)), max(2, min(sh - 3, y))


def requires_cursor_preposition(
    target: Optional[UIElement],
    window: Optional[GUIWindow],
    action_type: str,
) -> bool:
    """Return True if the action requires hovering the cursor over the target region before emitting input."""
    if action_type not in {"press_key", "scroll"}:
        return False
    if target is not None:
        if target.source == "canvas" or target.type == "canvas_region":
            return True
        props = target.properties or {}
        if props.get("is_canvas") or "blender" in str(props.get("app", "")).lower():
            return True
    return is_canvas_window(window)


def _make_region_element(
    el_id: str,
    label: str,
    region_key: str,
    aliases: Tuple[str, ...],
    win: GUIWindow,
    rx: float,
    ry: float,
    rw: float,
    rh: float,
) -> UIElement:
    wb = win.bounds
    x = int(round(wb.x + wb.width * rx))
    y = int(round(wb.y + wb.height * ry))
    w = max(8, int(round(wb.width * rw)))
    h = max(8, int(round(wb.height * rh)))
    props: Dict[str, object] = {
        "app": win.app_name or ("Blender" if is_blender_window(win) else win.title),
        "window": win.title,
        "window_id": win.id,
        "canvas_region": region_key,
        "aliases": list(aliases),
        "is_canvas": True,
    }
    return UIElement(
        id=el_id,
        text=label,
        type="canvas_region",
        bounds=BoundingBox(x=x, y=y, width=w, height=h),
        source="canvas",
        confidence=0.95,
        properties=props,
    )


def _point_in_bounds(x: int, y: int, box: BoundingBox) -> bool:
    return box.x <= x < box.x + box.width and box.y <= y < box.y + box.height
