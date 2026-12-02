"""Convert observed accessibility/OCR data into the GUI model."""

from dataclasses import replace
from typing import List, Tuple

from .models import BoundingBox, DisplayLayout, GUIWindow, UIElement


def _convert(items, source):
    elements = []
    for item in items:
        x, y, width, height = item["bbox"]
        if width <= 0 or height <= 0:
            continue
        props = dict(item.get("properties") or {})
        for key in ("app", "window", "window_id", "role", "states", "stable_id"):
            if item.get(key) is not None and key not in props:
                props[key] = item[key]
        elements.append(UIElement(
            id=f"{source}-{item['id']}",
            text=item.get("text", ""),
            type=item.get("type", "text"),
            bounds=BoundingBox(x, y, width, height),
            source=source,
            properties=props,
        ))
    return elements


def get_atspi_elements():
    from tools.gui_ops import _get_atspi_elements
    return _convert(_get_atspi_elements(), "atspi")


def get_ocr_elements(image):
    from tools.gui_ops import _ocr_image
    return _convert(_ocr_image(image), "ocr") if image is not None else []


def rescale_ocr_elements(
    ocr_elements: List[UIElement],
    image_size: Tuple[int, int],
    layout: DisplayLayout,
) -> List[UIElement]:
    """Normalize HiDPI screenshot OCR coordinates into logical desktop coordinates."""
    if not ocr_elements or not image_size or layout is None:
        return ocr_elements
    img_w, img_h = int(image_size[0]), int(image_size[1])
    virt_w, virt_h = int(layout.virtual_width), int(layout.virtual_height)
    if img_w <= 0 or img_h <= 0 or virt_w <= 0 or virt_h <= 0:
        return ocr_elements

    scale_x = img_w / float(virt_w)
    scale_y = img_h / float(virt_h)
    if not (1.15 <= scale_x <= 4.0 and 1.15 <= scale_y <= 4.0 and abs(scale_x - scale_y) <= 0.15):
        return ocr_elements

    scaled: List[UIElement] = []
    for el in ocr_elements:
        b = el.bounds
        nx = int(round(b.x / scale_x))
        ny = int(round(b.y / scale_y))
        nw = max(1, int(round(b.width / scale_x)))
        nh = max(1, int(round(b.height / scale_y)))
        props = dict(el.properties or {})
        props["hidpi_scale"] = round(scale_x, 3)
        scaled.append(replace(el, bounds=BoundingBox(nx, ny, nw, nh), properties=props))
    return scaled


def assign_elements_to_windows(
    elements: List[UIElement],
    windows: List[GUIWindow],
) -> List[UIElement]:
    """Attach owning window title, window_id, and app_name to each UIElement."""
    if not elements or not windows:
        return elements

    attributed: List[UIElement] = []
    for el in elements:
        props = dict(el.properties or {})
        el_app = str(props.get("app") or "").strip().lower()
        el_win = str(props.get("window") or "").strip().lower()
        el_win_id = str(props.get("window_id") or "").strip()
        cx, cy = el.bounds.center_x, el.bounds.center_y

        matched_win = None
        # 1. Match by explicit window_id or window title
        for w in windows:
            if el_win_id and w.id == el_win_id:
                matched_win = w
                break
            if el_win and w.title and w.title.strip().lower() == el_win:
                w_app = (w.app_name or "").strip().lower()
                if not el_app or not w_app or (el_app in w_app or w_app in el_app):
                    if _contains(w.bounds, cx, cy) or matched_win is None:
                        matched_win = w

        # 2. Match by spatial containment (respecting existing app tag if present)
        if matched_win is None:
            candidates = []
            for w in windows:
                if not _contains(w.bounds, cx, cy):
                    continue
                w_app = (w.app_name or "").strip().lower()
                if el_app:
                    if w_app and (el_app in w_app or w_app in el_app):
                        candidates.append((0 if w.is_active else 1, w.bounds.width * w.bounds.height, w))
                else:
                    if w.on_active_workspace:
                        candidates.append((0 if w.is_active else 1, w.bounds.width * w.bounds.height, w))
            if candidates:
                candidates.sort(key=lambda item: (item[0], item[1]))
                matched_win = candidates[0][2]

        # 3. Fallback if element has app tag matching a single window of that app
        if matched_win is None and el_app:
            app_wins = [
                w for w in windows
                if w.app_name and (el_app in w.app_name.lower() or w.app_name.lower() in el_app)
            ]
            if len(app_wins) == 1:
                matched_win = app_wins[0]

        if matched_win is not None:
            if not props.get("window") and matched_win.title:
                props["window"] = matched_win.title
            if not props.get("window_id") and matched_win.id:
                props["window_id"] = matched_win.id
            if not props.get("app") and matched_win.app_name:
                props["app"] = matched_win.app_name
            attributed.append(replace(el, properties=props))
        else:
            attributed.append(el)

    return attributed


def merge_elements(atspi, ocr):
    merged = list(atspi)
    for element in ocr:
        ocr_text = element.text.casefold().strip()
        is_dup = False
        for existing in atspi:
            if not (
                existing.bounds.x <= element.bounds.center_x < existing.bounds.x + existing.bounds.width
                and existing.bounds.y <= element.bounds.center_y < existing.bounds.y + existing.bounds.height
            ):
                continue
            ex_text = existing.text.casefold().strip()
            if ex_text == ocr_text or (
                min(len(ex_text), len(ocr_text)) >= 3 and (ex_text in ocr_text or ocr_text in ex_text)
            ):
                is_dup = True
                break
        if is_dup:
            continue
        merged.append(replace(element, source="merged"))
    return merged


def _contains(bounds: BoundingBox, x: int, y: int) -> bool:
    return (
        bounds.width > 0
        and bounds.height > 0
        and bounds.x <= x <= bounds.x + bounds.width
        and bounds.y <= y <= bounds.y + bounds.height
    )
