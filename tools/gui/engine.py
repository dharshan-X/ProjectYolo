"""Observe actual desktop state and wait for bounded UI stability."""

import time
import uuid

from tools.base import YOLO_ARTIFACTS
from .backend import get_display_layout
from .canvas import synthesize_canvas_elements
from .models import BoundingBox, GUIState, GUIWindow
from .perception import (
    assign_elements_to_windows,
    get_atspi_elements,
    get_ocr_elements,
    merge_elements,
    rescale_ocr_elements,
)


def _get_active_windows():
    from tools.gui_ops import _get_active_windows as _raw_get
    return _raw_get()


def _save_image_resilient(image, path):
    from tools.gui_ops import _save_image_resilient as _raw_save
    return _raw_save(image, path)


def _take_screenshot_pil():
    from tools.gui_ops import _take_screenshot_pil as _raw_take
    return _raw_take()


def capture_state(config):
    layout = get_display_layout()
    windows = []
    for window in _get_active_windows():
        windows.append(GUIWindow(
            id=str(window.get("id", "")),
            title=window.get("title", ""),
            bounds=BoundingBox(window.get("x", 0), window.get("y", 0), window.get("w", 0), window.get("h", 0)),
            is_active=bool(window.get("is_active", window.get("active", False))),
            app_name=window.get("app_name"),
            workspace=window.get("workspace"),
            on_active_workspace=bool(window.get("on_active_workspace", True)),
        ))

    elements = get_atspi_elements() if config.enable_atspi else []
    capture_error = None
    try:
        image = _take_screenshot_pil()
    except Exception as exc:
        image = None
        capture_error = exc
    if image is None and not elements and not windows:
        raise RuntimeError(f"No screen or accessibility observation available: {capture_error or 'empty capture'}")

    ocr = []
    if config.enable_ocr and image is not None:
        try:
            ocr = get_ocr_elements(image)
            img_size = getattr(image, "size", None)
            if img_size:
                ocr = rescale_ocr_elements(ocr, img_size, layout)
        except Exception:
            if not elements and not windows:
                raise

    merged = merge_elements(elements, ocr)
    attributed = assign_elements_to_windows(merged, windows)
    canvas_elements = synthesize_canvas_elements(windows, attributed)
    if canvas_elements:
        limit = max(0, config.max_elements - len(canvas_elements))
        elements = attributed[:limit] + canvas_elements
    else:
        elements = attributed[:config.max_elements]

    state_id = uuid.uuid4().hex
    screenshot_path = None
    if config.save_debug_artifacts and image is not None:
        directory = YOLO_ARTIFACTS / "gui"
        directory.mkdir(parents=True, exist_ok=True)
        screenshot_path = str(directory / f"{state_id}.png")
        _save_image_resilient(image, screenshot_path)
    return GUIState(
        state_id=state_id,
        timestamp=time.time(),
        screenshot_path=screenshot_path,
        annotated_path=None,
        windows=windows,
        active_window=next((window for window in windows if window.is_active), None),
        elements=elements,
        layout=layout,
    )


def wait_for_stability(config):
    deadline = time.monotonic() + max(0, config.action_timeout_seconds)
    previous = None
    stable_polls = 0
    while time.monotonic() < deadline:
        elements = get_atspi_elements() if config.enable_atspi else []
        signature = tuple((e.text, e.type, e.bounds.x, e.bounds.y, e.bounds.width, e.bounds.height) for e in elements)
        if not signature:
            try:
                image = _take_screenshot_pil()
                signature = image.resize((64, 64)).tobytes()
            except Exception:
                return False
        stable_polls = stable_polls + 1 if signature == previous else 1
        if stable_polls >= max(1, config.stability_required_polls):
            return True
        previous = signature
        time.sleep(max(0.01, config.stability_poll_seconds))
    return False
