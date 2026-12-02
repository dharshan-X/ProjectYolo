import json
import os
import re
import subprocess
import time
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from tools.registry import register_tool
from tools.base import YOLO_ARTIFACTS, audit_log, resolve_and_verify_path
from tools.gui.image_fallback import (
    FallbackImage,
    create_synthetic_desktop_image,
    open_image_safe,
)

"""
GUI Perception & Interaction Engine — UI-TARS-inspired.

Approach borrowed from ByteDance's UI-TARS:
  1. Perceive-before-act: always screenshot & OCR before interacting
  2. Set-of-Mark (SoM) overlay: draw numbered bounding boxes on detected elements
  3. Grounded actions: click by element description, not blind coordinates
  4. State-transition detection: diff before/after screenshots to confirm changes

Dependencies:
  pip:  pyautogui, pytesseract, opencv-python-headless, pillow
  sys:  tesseract-ocr  (apt install tesseract-ocr  /  pacman -S tesseract)
"""

# --------------- optional imports with graceful degradation ---------------
try:
    import Xlib.xauth
    import Xlib.error
    orig_get_best_auth = Xlib.xauth.Xauthority.get_best_auth
    def patched_get_best_auth(self, family, address, dispno, types=(b"MIT-MAGIC-COOKIE-1",)):
        try:
            return orig_get_best_auth(self, family, address, dispno, types)
        except Xlib.error.XNoAuthError:
            if dispno != '':
                try:
                    return orig_get_best_auth(self, family, address, '', types)
                except Xlib.error.XNoAuthError:
                    pass
            raise
    Xlib.xauth.Xauthority.get_best_auth = patched_get_best_auth
except Exception:
    pass

try:
    import pyautogui  # type: ignore

    pyautogui.FAILSAFE = False
except Exception:
    pyautogui = None  # type: ignore

try:
    import pytesseract  # type: ignore
except ImportError:
    pytesseract = None  # type: ignore

try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = None  # type: ignore
    np = None  # type: ignore

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    Image = None  # type: ignore
    ImageDraw = None  # type: ignore
    ImageFont = None  # type: ignore

try:
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi
    if hasattr(Atspi, "set_timeout"):
        Atspi.set_timeout(250, 500)
except (ImportError, ValueError):
    Atspi = None



# ======================================================================
# Constants
# ======================================================================
_SOM_COLORS = [
    (255, 0, 0),
    (0, 200, 0),
    (0, 100, 255),
    (255, 165, 0),
    (148, 0, 211),
    (0, 206, 209),
    (255, 20, 147),
    (50, 205, 50),
    (255, 215, 0),
    (30, 144, 255),
    (220, 20, 60),
    (0, 128, 128),
]

_ARTIFACTS_DIR = YOLO_ARTIFACTS


def _ts() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _check_pyautogui():
    if pyautogui is None:
        raise ImportError("pyautogui is not installed. `pip install pyautogui pillow`")


def _check_ocr():
    if pytesseract is None:
        raise ImportError("pytesseract is not installed. `pip install pytesseract`")
    # Check that the tesseract binary exists
    try:
        subprocess.run(["tesseract", "--version"], capture_output=True, check=True)
    except FileNotFoundError:
        raise ImportError(
            "tesseract-ocr binary not found on PATH. "
            "Install it: `sudo apt install tesseract-ocr` or `sudo pacman -S tesseract`"
        ) from None


def _is_blank_screenshot_pil(img: Any) -> bool:
    """Return True when a PIL image is effectively a blank/black placeholder."""
    try:
        rgb = img.convert("RGB")
        width, height = rgb.size
        if width <= 0 or height <= 0:
            return True

        step_x = max(1, width // 32)
        step_y = max(1, height // 32)
        distinct_colors = set()
        sample_count = 0

        for y in range(0, height, step_y):
            for x in range(0, width, step_x):
                distinct_colors.add(rgb.getpixel((x, y)))
                sample_count += 1
                if len(distinct_colors) > 4:
                    break
            if len(distinct_colors) > 4:
                break

        if sample_count == 0:
            return True

        # A true blank fallback tends to be a single near-black pixel value.
        if len(distinct_colors) == 1:
            only_color = next(iter(distinct_colors))
            return sum(only_color) <= 12

        return False
    except Exception:
        return True


def _is_blank_screenshot_image(path_or_img: Any) -> bool:
    """Return True when a saved image file, PIL Image, or FallbackImage is effectively blank/black."""
    if isinstance(path_or_img, FallbackImage) or (
        Image is not None and isinstance(path_or_img, Image.Image)
    ):
        return _is_blank_screenshot_pil(path_or_img)

    if hasattr(path_or_img, "getpixel") and hasattr(path_or_img, "size"):
        return _is_blank_screenshot_pil(path_or_img)

    if not isinstance(path_or_img, (str, Path)) or not os.path.exists(str(path_or_img)):
        return True

    try:
        img = open_image_safe(str(path_or_img), pil_image_mod=Image)
        return _is_blank_screenshot_pil(img)
    except Exception:
        return True



# ======================================================================
# 1) Original low-level primitives  (unchanged API)
# ======================================================================


@register_tool()
def gui_mouse_move(x: int, y: int, duration: float = 0.0) -> str:
    """Move the mouse cursor to a specific (x, y) coordinate."""
    try:
        from tools.gui.platform.factory import get_platform_backend

        backend = get_platform_backend()
        if hasattr(backend, "emit_move"):
            backend.emit_move(x, y, duration=duration)
        elif hasattr(backend, "emit_click"):
            backend.emit_click(x, y, clicks=0)
        elif pyautogui is not None:
            pyautogui.moveTo(x, y, duration=duration)
        else:
            raise RuntimeError("No suitable backend available to move mouse")

        audit_log("gui_mouse_move", {"x": x, "y": y}, "success", "Mouse moved")
        return f"Moved mouse to ({x}, {y})"
    except Exception as e:
        audit_log("gui_mouse_move", {"x": x, "y": y}, "error", str(e))
        return f"Error: {e}"


@register_tool()
def gui_mouse_click(
    button: str = "left",
    clicks: int = 1,
    x: Optional[int] = None,
    y: Optional[int] = None,
) -> str:
    """Click the mouse at the current position, or at the specified (x, y) coordinates if provided."""
    try:
        from tools.gui.platform.factory import get_platform_backend

        target_x = int(x) if x is not None else None
        target_y = int(y) if y is not None else None

        backend = get_platform_backend()
        if target_x is not None and target_y is not None:
            backend.emit_click(x=target_x, y=target_y, button=button, clicks=clicks)
            audit_log(
                "gui_mouse_click",
                {"button": button, "clicks": clicks, "x": target_x, "y": target_y},
                "success",
                f"Mouse clicked at ({target_x}, {target_y})",
            )
            return f"Clicked {button} button {clicks} time(s) at ({target_x}, {target_y})"
        else:
            backend.emit_click(x=None, y=None, button=button, clicks=clicks)
            audit_log(
                "gui_mouse_click",
                {"button": button, "clicks": clicks},
                "success",
                "Mouse clicked",
            )
            return f"Clicked {button} button {clicks} time(s)"
    except Exception as e:
        audit_log(
            "gui_mouse_click",
            {"button": button, "clicks": clicks, "x": x, "y": y},
            "error",
            str(e),
        )
        return f"Error: {e}"


@register_tool()
def gui_type_text(text: str, interval: float = 0.0) -> str:
    """Type a string of characters."""
    try:
        from tools.gui.platform.factory import get_platform_backend

        get_platform_backend().emit_type(text, interval=interval)
        audit_log("gui_type_text", {"text_len": len(text)}, "success", "Text typed")
        return f"Typed text of length {len(text)}"
    except Exception as e:
        audit_log("gui_type_text", {}, "error", str(e))
        return f"Error: {e}"


@register_tool()
def gui_press_key(key: str) -> str:
    """Press a single key or a combination (e.g., 'enter', 'ctrl+c')."""
    try:
        from tools.gui.platform.factory import get_platform_backend

        get_platform_backend().emit_key(key)
        audit_log("gui_press_key", {"key": key}, "success", "Key pressed")
        return f"Pressed key(s): {key}"
    except Exception as e:
        audit_log("gui_press_key", {"key": key}, "error", str(e))
        return f"Error: {e}"


def gui_mouse_scroll(clicks: int, x: Optional[int] = None, y: Optional[int] = None) -> str:
    """Scroll the mouse wheel. Positive clicks scroll up, negative scroll down."""
    try:
        from tools.gui.platform.factory import get_platform_backend

        target_x = int(x) if x is not None else 0
        target_y = int(y) if y is not None else 0
        get_platform_backend().emit_scroll(clicks=clicks, x=target_x, y=target_y)
        audit_log("gui_mouse_scroll", {"clicks": clicks, "x": target_x, "y": target_y}, "success", "Mouse scrolled")
        return f"Scrolled mouse {clicks} click(s) at ({target_x}, {target_y})"
    except Exception as e:
        audit_log("gui_mouse_scroll", {"clicks": clicks, "x": x, "y": y}, "error", str(e))
        return f"Error: {e}"


def gui_mouse_drag(start_x: int, start_y: int, end_x: int, end_y: int, duration: float = 0.5) -> str:
    """Drag mouse cursor from (start_x, start_y) to (end_x, end_y)."""
    try:
        from tools.gui.platform.factory import get_platform_backend

        get_platform_backend().emit_drag(start_x=start_x, start_y=start_y, end_x=end_x, end_y=end_y, duration=duration)
        audit_log(
            "gui_mouse_drag",
            {"start_x": start_x, "start_y": start_y, "end_x": end_x, "end_y": end_y, "duration": duration},
            "success",
            "Mouse dragged",
        )
        return f"Dragged mouse from ({start_x}, {start_y}) to ({end_x}, {end_y})"
    except Exception as e:
        audit_log(
            "gui_mouse_drag",
            {"start_x": start_x, "start_y": start_y, "end_x": end_x, "end_y": end_y},
            "error",
            str(e),
        )
        return f"Error: {e}"


@register_tool()
def gui_screenshot(save_path: str = "screenshot.png", confirm_func: Optional[Any] = None) -> str:
    """Take a screenshot using the active platform backend with Pillow-free fallback."""
    try:
        from tools.gui.platform.factory import get_platform_backend

        target = str(resolve_and_verify_path(save_path, confirm_func=confirm_func))
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        backend = get_platform_backend()
        img = None
        try:
            img = backend.take_screenshot(save_path=target)
        except Exception:
            w, h = 1920, 1080
            try:
                layout = backend.get_display_layout()
                if layout and layout.virtual_width > 0 and layout.virtual_height > 0:
                    w, h = layout.virtual_width, layout.virtual_height
            except Exception:
                pass
            try:
                wins = backend.get_active_windows()
            except Exception:
                wins = []
            img = create_synthetic_desktop_image(w, h, wins)

        if not os.path.exists(target) and img is not None:
            try:
                img.save(target)
            except Exception:
                w, h = getattr(img, "size", (1280, 720))
                raw = img.tobytes() if hasattr(img, "tobytes") else None
                FallbackImage(w, h, raw).save(target)
        audit_log(
            "gui_screenshot",
            {"path": target},
            "success",
            "Screenshot taken",
        )
        return f"Screenshot saved to {target}"
    except Exception as e:
        audit_log("gui_screenshot", {"path": save_path}, "error", str(e))
        return f"Error taking screenshot: {e}"



@register_tool()
def gui_send_screenshot() -> str:
    """Take a screenshot of the current screen and send it directly to the UI as an artifact."""
    try:
        ts = _ts()
        path = _ARTIFACTS_DIR / f"gui_share_{ts}.png"
        gui_screenshot(str(path))
        return f"__SEND_FILE__:{path.resolve()}"
    except Exception as e:
        return f"Error sending screenshot: {e}"


@register_tool()
def gui_get_screen_size() -> str:
    """Get the screen resolution. Uses platform backend, pyautogui, or xrandr as fallback."""
    try:
        from tools.gui.platform.factory import get_platform_backend
        layout = get_platform_backend().get_display_layout()
        if layout and layout.virtual_width > 0 and layout.virtual_height > 0:
            return f"Screen size is {layout.virtual_width}x{layout.virtual_height}"
    except Exception:
        pass
    _check_pyautogui()
    try:
        width, height = pyautogui.size()
        return f"Screen size is {width}x{height}"
    except Exception:
        try:
            output = subprocess.check_output(
                "xrandr | grep '*' | awk '{print $1}'", shell=True, text=True
            )
            res = output.strip().split("\n")[0]
            return f"Screen size is {res} (via xrandr)"
        except Exception as e:
            return f"Error: {e}"


# ======================================================================
# 2) Perception helpers (internal)
# ======================================================================


def _save_image_resilient(img: Any, save_path: str) -> None:
    """Save a PIL Image or FallbackImage to save_path even when PIL's PNG encoder is unavailable."""
    Path(save_path).parent.mkdir(parents=True, exist_ok=True)
    try:
        img.save(save_path)
    except Exception:
        rgb = img.convert("RGB") if hasattr(img, "convert") else img
        w, h = getattr(rgb, "size", (1280, 720))
        raw = rgb.tobytes() if hasattr(rgb, "tobytes") else None
        FallbackImage(w, h, raw).save(save_path)


def _raw_x11_take_screenshot(save_path: Optional[str] = None) -> Any:
    """Direct X11/PyAutoGUI/CLI screen capture with Pillow-free FallbackImage support."""
    pag_error: Optional[Exception] = None

    if pyautogui is not None and hasattr(pyautogui, "screenshot"):
        try:
            img = pyautogui.screenshot()
            if img is None:
                raise RuntimeError("PyAutoGUI screenshot returned None")
            if save_path:
                _save_image_resilient(img, save_path)
                if _is_blank_screenshot_image(save_path):
                    raise RuntimeError(
                        "PyAutoGUI capture produced a blank image; display capture is unavailable in this environment."
                    )
            else:
                if _is_blank_screenshot_image(img):
                    raise RuntimeError(
                        "PyAutoGUI capture produced a blank image; display capture is unavailable in this environment."
                    )
            return img
        except Exception as e:
            pag_error = e
    else:
        pag_error = ImportError("pyautogui is not installed")

    # Secondary Python capture: PIL.ImageGrab when available
    if Image is not None:
        try:
            from PIL import ImageGrab  # type: ignore

            grabbed = ImageGrab.grab()
            if grabbed is not None and not _is_blank_screenshot_image(grabbed):
                if save_path:
                    _save_image_resilient(grabbed, save_path)
                return grabbed
        except Exception:
            pass

    if os.name != "nt":
        import shutil
        import tempfile

        temp_path = save_path or os.path.join(
            tempfile.gettempdir(), f"screenshot_{os.getpid()}_{int(time.time() * 1000)}.png"
        )
        if save_path:
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)

        cli_commands: List[List[str]] = [["scrot", temp_path]]
        if shutil.which("maim"):
            cli_commands.append(["maim", temp_path])
        if shutil.which("import"):
            cli_commands.append(["import", "-window", "root", temp_path])
        if shutil.which("gnome-screenshot"):
            cli_commands.append(["gnome-screenshot", "-f", temp_path])
        if shutil.which("ffmpeg"):
            display = os.getenv("DISPLAY", ":0")
            cli_commands.append(
                ["ffmpeg", "-y", "-loglevel", "error", "-f", "x11grab", "-i", display, "-frames:v", "1", temp_path]
            )

        last_cli_err: Optional[Exception] = None
        for cmd in cli_commands:
            try:
                subprocess.run(cmd, check=True, capture_output=True, timeout=4)
                if _is_blank_screenshot_image(temp_path):
                    raise RuntimeError(
                        f"{cmd[0]} produced a blank screenshot; the Linux display session appears to be headless or not authorized for capture."
                    )
                img = open_image_safe(temp_path, pil_image_mod=Image)
                if not save_path:
                    try:
                        os.remove(temp_path)
                    except Exception:
                        pass
                return img
            except Exception as cli_err:
                last_cli_err = cli_err

        raise RuntimeError(
            f"Screenshot failed. PyAutoGUI error: {pag_error}. Scrot error: {last_cli_err}"
        ) from (last_cli_err or pag_error)

    raise RuntimeError(f"Screenshot failed: {pag_error}") from pag_error


def _take_screenshot_pil(save_path: Optional[str] = None) -> "Image.Image":
    """Capture the screen via active platform backend."""
    from tools.gui.platform.factory import get_platform_backend

    return get_platform_backend().take_screenshot(save_path=save_path)



def _parse_tesseract_data(
    data: Optional[Dict[str, Any]],
    region: Optional[Tuple[int, int, int, int]] = None,
    start_idx: int = 0,
) -> List[Dict[str, Any]]:
    if not data or "text" not in data:
        return []

    elements: List[Dict[str, Any]] = []
    n = len(data["text"])
    idx = start_idx

    current_line: List[str] = []
    current_bbox: Optional[List[int]] = None
    current_line_num = -1
    current_block_num = -1

    def _flush_line():
        nonlocal idx, current_line, current_bbox, current_line_num, current_block_num
        if current_line and current_bbox:
            merged_text = " ".join(current_line)
            if merged_text.strip():
                bx, by, bw, bh = current_bbox
                if region:
                    bx += region[0]
                    by += region[1]
                elements.append(
                    {
                        "id": idx,
                        "text": merged_text,
                        "type": _classify_element(merged_text),
                        "bbox": [bx, by, bw, bh],
                        "center": [bx + bw // 2, by + bh // 2],
                    }
                )
                idx += 1
        current_line = []
        current_bbox = None
        current_line_num = -1
        current_block_num = -1

    for i in range(n):
        text = (data["text"][i] or "").strip()
        conf = float(data["conf"][i]) if str(data["conf"][i]) != "-1" else 0
        line_num = data["line_num"][i]
        block_num = data["block_num"][i]
        x, y, w, h = (
            data["left"][i],
            data["top"][i],
            data["width"][i],
            data["height"][i],
        )

        if conf < 30 or not text:
            _flush_line()
            continue

        if (
            block_num != current_block_num
            or line_num != current_line_num
            or current_bbox is None
        ):
            _flush_line()
            current_line = [text]
            current_bbox = [x, y, w, h]
            current_line_num = line_num
            current_block_num = block_num
        else:
            current_line.append(text)
            new_right = max(current_bbox[0] + current_bbox[2], x + w)
            new_bottom = max(current_bbox[1] + current_bbox[3], y + h)
            current_bbox[0] = min(current_bbox[0], x)
            current_bbox[1] = min(current_bbox[1], y)
            current_bbox[2] = new_right - current_bbox[0]
            current_bbox[3] = new_bottom - current_bbox[1]

    _flush_line()
    return elements


def _ocr_image(
    pil_img: "Image.Image",
    region: Optional[Tuple[int, int, int, int]] = None,
) -> List[Dict[str, Any]]:
    """
    Run Tesseract OCR on a PIL Image or FallbackImage and return a list of detected elements.
    Each element: {id, text, type, bbox: [x, y, w, h], center: [cx, cy]}
    """
    _check_ocr()

    if region:
        pil_img = pil_img.crop(
            (region[0], region[1], region[0] + region[2], region[1] + region[3])
        )

    if isinstance(pil_img, FallbackImage) and Image is not None:
        try:
            pil_img = Image.frombytes("RGB", pil_img.size, pil_img.tobytes())
        except Exception:
            pass

    data = pytesseract.image_to_data(pil_img, output_type=pytesseract.Output.DICT)
    elements = _parse_tesseract_data(data, region=region, start_idx=0)

    # Dark-theme / canvas contrast enhancement pass when standard OCR yields sparse text
    if len(elements) <= 2 and Image is not None:
        try:
            from PIL import ImageOps  # type: ignore

            gray = pil_img.convert("L") if hasattr(pil_img, "convert") else None
            if gray is not None and hasattr(gray, "tobytes"):
                raw = gray.tobytes()
                step = max(1, len(raw) // 512)
                samples = raw[::step]
                mean_lum = sum(samples) / max(1, len(samples))
                if mean_lum < 95:
                    enhanced = ImageOps.autocontrast(ImageOps.invert(gray))
                    alt_data = pytesseract.image_to_data(enhanced, output_type=pytesseract.Output.DICT)
                    alt_elements = _parse_tesseract_data(alt_data, region=region, start_idx=len(elements))
                    existing_texts = {e["text"].strip().lower() for e in elements}
                    for cand in alt_elements:
                        if cand["text"].strip().lower() not in existing_texts:
                            cand["id"] = len(elements)
                            elements.append(cand)
                            existing_texts.add(cand["text"].strip().lower())
        except Exception:
            pass

    return elements


def _get_atspi_elements(region: Optional[Tuple[int, int, int, int]] = None) -> List[Dict[str, Any]]:
    """Traverse the AT-SPI2 accessibility tree to find interactive UI elements.

    Performance/quality improvements over the naive approach:
      - MAX_DEPTH / MAX_ELEMENTS caps to prevent unbounded traversal
      - Compositor noise names (Wayland surface, X11 window …) are skipped
      - Structural container roles are traversed but never emitted
      - Expanded set of interactive roles covers toggle buttons, headings,
        sliders, dialogs, alerts, list items, images, etc.
      - Generic unnamed elements (text='button') are dropped
      - Default region bounds the search to screen dimensions to filter off-screen noise
    """
    if Atspi is None:
        return []

    if hasattr(Atspi, "set_timeout"):
        try:
            Atspi.set_timeout(250, 500)
        except Exception:
            pass

    try:
        desktop = Atspi.get_desktop(0)
    except Exception:
        return []

    if not desktop:
        return []

    # Set default region to screen bounds to filter out off-screen elements
    if region is None:
        screen_w, screen_h = 0, 0
        try:
            from tools.gui.platform.factory import get_platform_backend
            layout = get_platform_backend().get_display_layout()
            screen_w, screen_h = layout.virtual_width, layout.virtual_height
        except Exception:
            pass
        if screen_w <= 0 or screen_h <= 0:
            try:
                import pyautogui
                screen_w, screen_h = pyautogui.size()
            except Exception:
                screen_w, screen_h = 1920, 1080
        region = (0, 0, screen_w, screen_h)

    # ---- tuning knobs ----
    MAX_ELEMENTS = 500
    MAX_DEPTH = 30

    # Names produced by the Wayland/X11 compositor that have zero
    # informational value for GUI interaction.
    _COMPOSITOR_NOISE = frozenset({
        "wayland window", "wayland surface", "wayland surface container",
        "x11 window", "main stage", "stop screen sharing",
    })

    # Stalled background portals/daemons that hang D-Bus inspection and contain no user UI.
    _SKIP_APP_PREFIXES = (
        "xdg-desktop-portal",
        "at-spi",
        "mutter-x11-frames",
    )

    # Structural container roles — traverse children but never emit.
    _CONTAINER_ROLES = frozenset({
        Atspi.Role.PANEL, Atspi.Role.FILLER, Atspi.Role.SCROLL_PANE,
        Atspi.Role.VIEWPORT, Atspi.Role.REDUNDANT_OBJECT,
        Atspi.Role.SECTION, Atspi.Role.BLOCK_QUOTE, Atspi.Role.WINDOW,
        Atspi.Role.FRAME, Atspi.Role.APPLICATION, Atspi.Role.DOCUMENT_WEB,
        Atspi.Role.DOCUMENT_FRAME, Atspi.Role.INTERNAL_FRAME,
        Atspi.Role.EMBEDDED, Atspi.Role.SEPARATOR,
        Atspi.Role.TREE, Atspi.Role.TABLE, Atspi.Role.TREE_TABLE,
        Atspi.Role.LIST, Atspi.Role.SCROLL_BAR,
        Atspi.Role.STATUS_BAR, Atspi.Role.SPLIT_PANE,
        Atspi.Role.LAYERED_PANE, Atspi.Role.GLASS_PANE,
    })

    # Roles that represent actionable or readable UI elements.
    _INTERACTIVE_ROLES = frozenset({
        Atspi.Role.PUSH_BUTTON, Atspi.Role.TOGGLE_BUTTON,
        Atspi.Role.MENU_ITEM, Atspi.Role.CHECK_MENU_ITEM,
        Atspi.Role.RADIO_MENU_ITEM,
        Atspi.Role.TEXT, Atspi.Role.ENTRY, Atspi.Role.PASSWORD_TEXT,
        Atspi.Role.LINK, Atspi.Role.CHECK_BOX, Atspi.Role.RADIO_BUTTON,
        Atspi.Role.COMBO_BOX, Atspi.Role.LABEL, Atspi.Role.HEADING,
        Atspi.Role.PAGE_TAB, Atspi.Role.TABLE_CELL, Atspi.Role.SLIDER,
        Atspi.Role.SPIN_BUTTON, Atspi.Role.LIST_ITEM,
        Atspi.Role.MENU, Atspi.Role.MENU_BAR, Atspi.Role.TOOL_BAR,
        Atspi.Role.IMAGE, Atspi.Role.ICON,
        Atspi.Role.DIALOG, Atspi.Role.ALERT,
    })

    # Generic display-text values that give the agent no useful info.
    _GENERIC_NAMES = frozenset({
        "text", "label", "button", "push button", "toggle button",
        "image", "icon", "panel", "menu", "menu bar", "menu item",
        "check menu item", "radio menu item", "tool bar", "status bar",
        "list", "list item", "page tab", "table cell", "frame",
        "dialog", "window", "check box", "radio button", "combo box",
        "entry", "password text", "scroll bar", "slider", "spin button",
        "link", "heading", "alert", "unknown", "filler", "section",
    })

    raw_elements: List[Dict[str, Any]] = []
    win_seq = 0

    def _extract_node_states(state_set: Any) -> List[str]:
        states: List[str] = []
        if state_set is None or not hasattr(Atspi, "StateType"):
            return states
        for label, attr in (
            ("focused", "FOCUSED"),
            ("checked", "CHECKED"),
            ("selected", "SELECTED"),
            ("expanded", "EXPANDED"),
            ("enabled", "ENABLED"),
            ("sensitive", "SENSITIVE"),
            ("active", "ACTIVE"),
            ("editable", "EDITABLE"),
        ):
            st_enum = getattr(Atspi.StateType, attr, None)
            if st_enum is not None:
                try:
                    if state_set.contains(st_enum):
                        states.append(label)
                except Exception:
                    pass
        return states

    def traverse(
        node: Any,
        depth: int = 0,
        current_app: str = "",
        current_window: str = "",
        current_window_id: str = "",
        win_origin: Tuple[int, int] = (0, 0),
    ) -> None:
        nonlocal win_seq
        if not node or len(raw_elements) >= MAX_ELEMENTS or depth > MAX_DEPTH:
            return

        try:
            state = node.get_state_set()
            if state.contains(Atspi.StateType.DEFUNCT):
                return

            if depth >= 2 and hasattr(Atspi.StateType, "SHOWING") and not state.contains(Atspi.StateType.SHOWING):
                return

            name = (node.get_name() or "").strip()
            name_lower = name.lower()

            # Skip portal/daemon application nodes completely to prevent D-Bus hangs.
            if depth <= 1 and name_lower.startswith(_SKIP_APP_PREFIXES):
                return

            role = node.get_role()

            if depth == 1 or role == Atspi.Role.APPLICATION:
                if name:
                    current_app = name

            if role in (Atspi.Role.FRAME, Atspi.Role.WINDOW, Atspi.Role.DIALOG):
                if name and name_lower not in _COMPOSITOR_NOISE:
                    current_window = name
                    win_seq += 1
                    current_window_id = f"atspi-win-{win_seq}"
                elif not current_window_id:
                    win_seq += 1
                    current_window_id = f"atspi-win-{win_seq}"
                if name_lower not in _COMPOSITOR_NOISE and current_app.lower() != "gnome-shell":
                    try:
                        w_ext = node.get_extents(Atspi.CoordType.SCREEN)
                        wx, wy = int(w_ext.x), int(w_ext.y)
                        if (
                            wx == 0
                            and wy == 0
                            and w_ext.width >= 800
                            and region
                            and region[3] > w_ext.height
                            and (region[3] - w_ext.height) <= 64
                        ):
                            wy = int(region[3] - w_ext.height)
                        win_origin = (wx, wy)
                    except Exception:
                        pass

            # Skip compositor noise — still traverse children.
            if name and name_lower in _COMPOSITOR_NOISE:
                for i in range(node.get_child_count()):
                    traverse(
                        node.get_child_at_index(i),
                        depth + 1,
                        current_app,
                        current_window,
                        current_window_id,
                        win_origin,
                    )
                return

            # Container roles — pass through to children without emitting.
            if role in _CONTAINER_ROLES:
                for i in range(node.get_child_count()):
                    traverse(
                        node.get_child_at_index(i),
                        depth + 1,
                        current_app,
                        current_window,
                        current_window_id,
                        win_origin,
                    )
                return

            is_visible = state.contains(Atspi.StateType.VISIBLE)
            if hasattr(Atspi.StateType, "SHOWING"):
                is_visible = is_visible and state.contains(Atspi.StateType.SHOWING)

            # Check interactive roles
            if role in _INTERACTIVE_ROLES and is_visible:
                display_text = name or node.get_role_name()
                # Drop generic unnamed entries (e.g. text="button", "menu item").
                if display_text and display_text.lower() not in _GENERIC_NAMES:
                    try:
                        extents = node.get_extents(Atspi.CoordType.SCREEN)
                        x, y, w, h = int(extents.x), int(extents.y), int(extents.width), int(extents.height)
                        if x == 0 and y == 0 and hasattr(Atspi.CoordType, "WINDOW"):
                            w_ext = node.get_extents(Atspi.CoordType.WINDOW)
                            wx, wy = int(w_ext.x), int(w_ext.y)
                            if wx != 0 or wy != 0 or win_origin != (0, 0):
                                x = max(0, win_origin[0] + wx)
                                y = max(0, win_origin[1] + wy)
                                if w <= 0 and w_ext.width > 0:
                                    w = int(w_ext.width)
                                if h <= 0 and w_ext.height > 0:
                                    h = int(w_ext.height)
                    except Exception:
                        x, y, w, h = 0, 0, 0, 0

                    if w > 2 and h > 2:
                        cx, cy = x + w // 2, y + h // 2
                        in_region = True
                        if region:
                            rx, ry, rw, rh = region
                            if (
                                x + w <= rx
                                or x >= rx + rw
                                or y + h <= ry
                                or y >= ry + rh
                                or not (rx <= cx < rx + rw and ry <= cy < ry + rh)
                            ):
                                in_region = False

                        if in_region:
                            role_name = node.get_role_name()
                            if role in (Atspi.Role.PUSH_BUTTON, Atspi.Role.TOGGLE_BUTTON,
                                        Atspi.Role.MENU_ITEM, Atspi.Role.CHECK_MENU_ITEM,
                                        Atspi.Role.RADIO_MENU_ITEM):
                                elem_type = "button_or_menu"
                            elif role == Atspi.Role.TEXT:
                                elem_type = "text"
                            else:
                                elem_type = role_name
                            node_states = _extract_node_states(state)
                            stable_id = (
                                f"atspi:{(current_app or 'app').lower()}:"
                                f"{(current_window or current_window_id or 'win').lower()}:"
                                f"{(role_name or elem_type).lower()}:{display_text.lower()}"
                            )
                            raw_elements.append({
                                "text": display_text,
                                "type": elem_type,
                                "role": role_name,
                                "app": current_app or None,
                                "window": current_window or None,
                                "window_id": current_window_id or None,
                                "states": node_states,
                                "stable_id": stable_id,
                                "bbox": [x, y, w, h],
                                "center": [cx, cy],
                            })

            # Always traverse children (unless we already returned above).
            for i in range(node.get_child_count()):
                traverse(
                    node.get_child_at_index(i),
                    depth + 1,
                    current_app,
                    current_window,
                    current_window_id,
                    win_origin,
                )

        except RecursionError:
            return
        except Exception:
            # Individual node failures should not abort the whole traversal.
            pass

    traverse(desktop)

    # Deduplicate same-label overlapping controls or decorative icon+label pairs in the same window/row
    def _type_priority(t: str) -> int:
        tl = (t or "").lower()
        if tl in ("button_or_menu", "push button", "toggle button", "list item", "page tab", "entry", "check box", "radio button", "combo box"):
            return 3
        if tl in ("label", "text", "heading", "link"):
            return 2
        if tl in ("image", "icon"):
            return 1
        return 2

    deduped: List[Dict[str, Any]] = []
    for cand in raw_elements:
        c_text = cand["text"].strip().lower()
        c_app = (cand.get("app") or "").lower()
        c_win = (cand.get("window") or "").lower()
        c_win_id = str(cand.get("window_id") or "")
        cx, cy, cw, ch = cand["bbox"]
        ccx, ccy = cand["center"]
        replaced = False
        is_dup = False
        for i, existing in enumerate(deduped):
            if existing["text"].strip().lower() != c_text or (existing.get("app") or "").lower() != c_app:
                continue
            e_win = (existing.get("window") or "").lower()
            e_win_id = str(existing.get("window_id") or "")
            if (c_win and e_win and c_win != e_win) or (c_win_id and e_win_id and c_win_id != e_win_id):
                continue
            ex, ey, ew, eh = existing["bbox"]
            ecx, ecy = existing["center"]
            overlaps_box = not (cx + cw <= ex or cx >= ex + ew or cy + ch <= ey or cy >= ey + eh)
            same_row_icon = (
                abs(ccy - ecy) <= 20
                and max(0, max(cx - (ex + ew), ex - (cx + cw))) <= 40
                and (_type_priority(cand["type"]) == 1 or _type_priority(existing["type"]) == 1)
            )
            if overlaps_box or same_row_icon:
                is_dup = True
                c_key = (_type_priority(cand["type"]), cw * ch)
                e_key = (_type_priority(existing["type"]), ew * eh)
                if c_key > e_key:
                    deduped[i] = cand
                    replaced = True
                break
        if not is_dup and not replaced:
            deduped.append(cand)

    elements: List[Dict[str, Any]] = []
    for idx, item in enumerate(deduped):
        item_copy = dict(item)
        item_copy["id"] = idx
        elements.append(item_copy)
    return elements


def _classify_element(text: str) -> str:
    """Heuristic element type classification."""
    t = text.strip().lower()
    if not t:
        return "unknown"
    # Single word, title case → likely button or menu item
    if len(t.split()) == 1 and text[0].isupper():
        return "button_or_menu"
    # URL-like
    if re.match(r"https?://", t) or ".com" in t or ".org" in t:
        return "url"
    # Path-like
    if "/" in t and " " not in t:
        return "path"
    # Numeric
    if re.match(r"^[\d.,:%]+$", t):
        return "numeric"
    # Short capitalized phrase → label/heading
    if len(t) < 40 and text[0].isupper():
        return "label"
    return "text"


def _normalize_x11_win_id(raw_id: str) -> Optional[int]:
    val = (raw_id or "").strip().lower()
    if not val:
        return None
    try:
        return int(val, 16) if val.startswith("0x") else int(val)
    except ValueError:
        return None


def _get_x11_active_window_int() -> Optional[int]:
    try:
        out = subprocess.check_output(
            ["xprop", "-root", "_NET_ACTIVE_WINDOW"], text=True, timeout=1.5, stderr=subprocess.DEVNULL
        )
        m = re.search(r"0x[0-9a-fA-F]+", out)
        if m:
            val = _normalize_x11_win_id(m.group(0))
            if val:
                return val
    except Exception:
        pass
    try:
        out = subprocess.check_output(
            ["xdotool", "getactivewindow"], text=True, timeout=1.5, stderr=subprocess.DEVNULL
        )
        return _normalize_x11_win_id(out.strip())
    except Exception:
        return None


def _raw_x11_get_active_windows() -> List[Dict[str, Any]]:
    """Query the window manager for the list of visible windows directly via wmctrl/xdotool/win32."""
    windows = []
    if os.name == "nt":
        try:
            import pygetwindow as gw  # type: ignore

            active_win = gw.getActiveWindow()
            active_hwnd = str(getattr(active_win, "_hWnd", "")) if active_win else ""
            for w in gw.getAllWindows():
                if w.visible and w.title:
                    hwnd = str(w._hWnd)
                    windows.append(
                        {
                            "id": hwnd,
                            "x": w.left,
                            "y": w.top,
                            "w": w.width,
                            "h": w.height,
                            "title": w.title,
                            "is_active": bool(active_hwnd and hwnd == active_hwnd),
                            "on_active_workspace": True,
                        }
                    )
        except ImportError:
            pass
        except Exception:
            pass
        return windows

    active_win_int = _get_x11_active_window_int()

    try:
        # Prefer wmctrl -l -G -x to capture WM_CLASS (app_name) alongside geometry and workspace
        used_wm_class = True
        try:
            out = subprocess.check_output(["wmctrl", "-l", "-G", "-x"], text=True, timeout=3)
        except Exception:
            used_wm_class = False
            out = subprocess.check_output(["wmctrl", "-l", "-G"], text=True, timeout=3)

        for line in out.strip().splitlines():
            if used_wm_class:
                parts = line.split(None, 8)
                if len(parts) >= 9:
                    wid = parts[0]
                    desktop = parts[1]
                    wm_class = parts[6]
                    title = parts[8]
                    app_name = wm_class.split(".")[-1] if "." in wm_class else wm_class
                    wid_int = _normalize_x11_win_id(wid)
                    windows.append(
                        {
                            "id": wid,
                            "x": int(parts[2]),
                            "y": int(parts[3]),
                            "w": int(parts[4]),
                            "h": int(parts[5]),
                            "title": title,
                            "app_name": app_name or None,
                            "workspace": desktop,
                            "on_active_workspace": desktop in ("0", "-1"),
                            "is_active": bool(active_win_int is not None and wid_int == active_win_int),
                        }
                    )
                    continue

            parts = line.split(None, 8)
            if len(parts) >= 8:
                wid = parts[0]
                desktop = parts[1]
                title = parts[8] if len(parts) >= 9 else parts[7]
                wid_int = _normalize_x11_win_id(wid)
                windows.append(
                    {
                        "id": wid,
                        "x": int(parts[2]),
                        "y": int(parts[3]),
                        "w": int(parts[4]),
                        "h": int(parts[5]),
                        "title": title,
                        "workspace": desktop,
                        "on_active_workspace": desktop in ("0", "-1"),
                        "is_active": bool(active_win_int is not None and wid_int == active_win_int),
                    }
                )
    except Exception:
        # Fallback: xdotool
        try:
            out = subprocess.check_output(
                ["xdotool", "search", "--onlyvisible", "--name", ""],
                text=True,
                timeout=3,
            )
            for wid in out.strip().splitlines()[:20]:
                try:
                    name = subprocess.check_output(
                        ["xdotool", "getwindowname", wid], text=True, timeout=1
                    ).strip()
                    geo = subprocess.check_output(
                        ["xdotool", "getwindowgeometry", "--shell", wid],
                        text=True,
                        timeout=1,
                    )
                    vals = dict(re.findall(r"(\w+)=(\d+)", geo))
                    wid_int = _normalize_x11_win_id(wid)
                    windows.append(
                        {
                            "id": wid,
                            "x": int(vals.get("X", 0)),
                            "y": int(vals.get("Y", 0)),
                            "w": int(vals.get("WIDTH", 0)),
                            "h": int(vals.get("HEIGHT", 0)),
                            "title": name,
                            "on_active_workspace": True,
                            "is_active": bool(active_win_int is not None and wid_int == active_win_int),
                        }
                    )
                except Exception:
                    pass
        except Exception:
            pass

    if windows and not any(w.get("is_active") for w in windows):
        windows[0]["is_active"] = True
    return windows


def _get_active_windows() -> List[Dict[str, Any]]:
    """Query the window manager for the list of visible windows via active platform backend."""
    from tools.gui.platform.factory import get_platform_backend

    return get_platform_backend().get_active_windows()



def _draw_som_overlay(
    pil_img: "Image.Image",
    elements: List[Dict[str, Any]],
    save_path: str,
) -> str:
    """Draw Set-of-Mark (SoM) numbered bounding boxes on the image and save."""
    if ImageDraw is None:
        return ""

    overlay = pil_img.copy()
    draw = ImageDraw.Draw(overlay)

    # Try to load a bold font
    font = None
    font_paths = []
    if os.name == "nt":
        font_paths = [
            "C:/Windows/Fonts/arialbd.ttf",
            "C:/Windows/Fonts/segoeuib.ttf",
        ]
    else:
        font_paths = [
            "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ]

    for p in font_paths:
        try:
            font = ImageFont.truetype(p, 14)
            break
        except Exception:
            continue

    if font is None:
        font = ImageFont.load_default()  # type: ignore

    for elem in elements:
        color = _SOM_COLORS[elem["id"] % len(_SOM_COLORS)]
        bx, by, bw, bh = elem["bbox"]
        # Draw rectangle
        draw.rectangle([bx, by, bx + bw, by + bh], outline=color, width=2)
        # Draw label background
        label = f"[{elem['id']}]"
        label_w = len(label) * 9
        draw.rectangle([bx, by - 18, bx + label_w, by], fill=color)
        draw.text((bx + 2, by - 16), label, fill=(255, 255, 255), font=font)

    overlay.save(save_path)
    return save_path


def _fuzzy_match(query: str, text: str) -> float:
    """Return similarity score 0-1 between query and text."""
    q = query.lower().strip()
    t = text.lower().strip()
    if q == t:
        return 1.0
    # Exact substring match → high score
    if q in t or t in q:
        return 0.95
    return SequenceMatcher(None, q, t).ratio()


def _spatial_score_modifier(query: str, cx: int, cy: int) -> float:
    """Analyze query for spatial hints (top, bottom, left, right, dock, etc.) and return a score modifier."""
    q = query.lower()
    modifier = 0.0

    try:
        import pyautogui
        screen_w, screen_h = pyautogui.size()
    except Exception:
        screen_w, screen_h = 0, 0

    if screen_w <= 0 or screen_h <= 0:
        try:
            from tools.gui.platform.factory import get_platform_backend
            layout = get_platform_backend().get_display_layout()
            screen_w, screen_h = layout.virtual_width, layout.virtual_height
        except Exception:
            screen_w, screen_h = 1920, 1080

    if screen_w <= 0:
        screen_w = 1920
    if screen_h <= 0:
        screen_h = 1080

    # Dock/Taskbar/Panel check
    if "dock" in q or "taskbar" in q or "panel" in q:
        if cy > screen_h * 0.75 or cx < screen_w * 0.15:
            modifier += 0.15
        else:
            modifier -= 0.15

    # Bottom check
    if "bottom" in q:
        if cy > screen_h * 0.6:
            modifier += 0.1
        elif cy < screen_h * 0.4:
            modifier -= 0.1

    # Top check
    if "top" in q:
        if cy < screen_h * 0.4:
            modifier += 0.1
        elif cy > screen_h * 0.6:
            modifier -= 0.1

    # Left check
    if "left" in q:
        if cx < screen_w * 0.4:
            modifier += 0.1
        elif cx > screen_w * 0.6:
            modifier -= 0.1

    # Right check
    if "right" in q:
        if cx > screen_w * 0.6:
            modifier += 0.1
        elif cx < screen_w * 0.4:
            modifier -= 0.1

    # Center/Middle check
    if "center" in q or "middle" in q:
        if (screen_w * 0.25 < cx < screen_w * 0.75) and (screen_h * 0.25 < cy < screen_h * 0.75):
            modifier += 0.1
        else:
            modifier -= 0.1

    # Coordinate matching check (e.g. "position 805,801")
    coord_matches = re.findall(r"(\d+)\s*,\s*(\d+)", q)
    if coord_matches:
        for mx_str, my_str in coord_matches:
            mx, my = int(mx_str), int(my_str)
            dist = ((cx - mx) ** 2 + (cy - my) ** 2) ** 0.5
            if dist < 50:
                modifier += 0.3
            elif dist < 150:
                modifier += 0.15
            else:
                modifier -= 0.2

    return modifier



# ======================================================================
# 3) New perception-grounded tools (UI-TARS-inspired)
# ======================================================================


@register_tool()
def gui_analyze_screen(
    save_path: str = "",
    region: str = "",
) -> str:
    """
    Perceive the current screen state — the MANDATORY first step before any GUI action.

    Returns structured JSON with:
      - screen_size: [width, height]
      - windows: list of visible windows with titles and positions
      - elements: list of detected text elements with id, text, type, bbox, center
      - screenshot_path: path to the raw screenshot
      - annotated_path: path to the SoM-annotated screenshot

    Parameters:
      save_path: optional custom save path for screenshots
      region: optional "x,y,w,h" to analyze a specific screen region
    """
    _check_pyautogui()
    ts = _ts()

    # Parse region
    parsed_region = None
    if region:
        try:
            parts = [int(x.strip()) for x in region.split(",")]
            if len(parts) == 4:
                parsed_region = tuple(parts)
        except ValueError:
            pass

    # Paths
    raw_path = save_path or str(_ARTIFACTS_DIR / f"screen_{ts}.png")
    annotated_path = str(Path(raw_path).with_stem(Path(raw_path).stem + "_som"))

    try:
        # Capture screenshot
        pil_img = _take_screenshot_pil(raw_path)
        screen_w, screen_h = pil_img.size

        # Try AT-SPI2 first
        elements = _get_atspi_elements(parsed_region)
        if not elements:
            # Fallback to OCR to detect elements
            elements = _ocr_image(pil_img, parsed_region)  # type: ignore

        # Get window list
        windows = _get_active_windows()

        # Draw SoM overlay
        som_path = ""
        if elements:
            som_path = _draw_som_overlay(pil_img, elements, annotated_path)

        # Compress representations to avoid token limits
        compressed_windows = [
            f"[{w['id']}] {w['title'][:40].strip() or 'unnamed'} @ ({w['x']},{w['y']}) {w['w']}x{w['h']}"
            for w in windows[:15]
        ]

        compressed_elements = [
            f"[{e['id']}] '{e['text'][:40]}' ({e['type']}) @ ({e['center'][0]},{e['center'][1]})"
            for e in elements[:80]
        ]

        result = {
            "screen_size": [screen_w, screen_h],
            "element_count": len(elements),
            "windows": compressed_windows,
            "elements": compressed_elements,
            "screenshot_path": raw_path,
            "annotated_path": som_path,
        }

        audit_log(
            "gui_analyze_screen",
            {"region": region},
            "success",
            f"{len(elements)} elements detected",
        )
        return json.dumps(result, separators=(",", ":"))

    except Exception as e:
        audit_log("gui_analyze_screen", {"region": region}, "error", str(e))
        return json.dumps({"error": str(e)})


@register_tool()
def gui_find_element(description: str) -> str:
    """
    Find a GUI element by natural language description.

    Captures a screenshot, runs OCR, and fuzzy-matches the description against
    all detected text elements. Returns the best match with coordinates.

    If no match is found, returns the full list of visible elements so the
    agent can pick the closest one — preventing hallucination.
    """
    _check_pyautogui()

    try:
        ts = _ts()
        raw_path = str(_ARTIFACTS_DIR / f"find_{ts}.png")
        pil_img = _take_screenshot_pil(raw_path)
        
        # Try AT-SPI2 first
        elements = _get_atspi_elements()
        if not elements:
            elements = _ocr_image(pil_img)

        if not elements:
            return json.dumps(
                {
                    "found": False,
                    "reason": "No text elements detected on screen. Screen may be blank or OCR failed.",
                    "screenshot_path": raw_path,
                }
            )

        # Score all elements against description
        scored = []
        for elem in elements:
            text_score = _fuzzy_match(description, elem["text"])
            spatial_modifier = _spatial_score_modifier(description, elem["center"][0], elem["center"][1])
            total_score = text_score + spatial_modifier
            scored.append((total_score, text_score, elem))

        scored.sort(key=lambda x: x[0], reverse=True)
        best_total_score, best_text_score, best_elem = scored[0]

        if best_text_score >= 0.4:
            result = {
                "found": True,
                "match": best_elem,
                "confidence": round(best_text_score, 3),
                "center_x": best_elem["center"][0],
                "center_y": best_elem["center"][1],
            }
            audit_log(
                "gui_find_element",
                {"description": description},
                "success",
                f"Found '{best_elem['text']}' (confidence={best_text_score:.2f})",
            )
        else:
            result = {
                "found": False,
                "reason": f"No element matching '{description}' found on screen.",
                "best_candidate": {
                    "text": best_elem["text"],
                    "score": round(best_text_score, 3),
                },
                "visible_elements": [
                    {"id": e["id"], "text": e["text"], "type": e["type"]}
                    for e in elements[:30]
                ],
                "screenshot_path": raw_path,
            }
            audit_log(
                "gui_find_element",
                {"description": description},
                "not_found",
                f"Best: '{best_elem['text']}' ({best_text_score:.2f})",
            )

        return json.dumps(result, indent=2)

    except Exception as e:
        audit_log("gui_find_element", {"description": description}, "error", str(e))
        return json.dumps({"error": str(e)})


@register_tool()
def gui_click_element(
    description: str,
    button: str = "left",
    clicks: int = 1,
) -> str:
    """
    Perception-grounded click: find an element by description, then click its center.

    Flow: screenshot → OCR → fuzzy-match → move mouse → click.
    Returns what was clicked and exact coordinates. If the element is not found,
    returns the visible elements list instead of guessing.
    """
    _check_pyautogui()

    try:
        # Find the element
        find_result_raw = gui_find_element(description)
        find_result = json.loads(find_result_raw)

        if not find_result.get("found"):
            audit_log(
                "gui_click_element",
                {"description": description},
                "not_found",
                "Element not visible",
            )
            return json.dumps(
                {
                    "clicked": False,
                    "reason": find_result.get("reason", "Element not found on screen."),
                    "visible_elements": find_result.get("visible_elements", []),
                    "screenshot_path": find_result.get("screenshot_path", ""),
                },
                indent=2,
            )

        cx = find_result["center_x"]
        cy = find_result["center_y"]
        matched_text = find_result["match"]["text"]

        # Move and click via platform backend (Wayland/Hyprland safe)
        try:
            from tools.gui.platform.factory import get_platform_backend
            get_platform_backend().emit_click(cx, cy, button=button, clicks=clicks)
        except Exception:
            pyautogui.moveTo(cx, cy, duration=0.15)
            time.sleep(0.05)
            pyautogui.click(cx, cy, button=button, clicks=clicks)

        result = {
            "clicked": True,
            "element_text": matched_text,
            "coordinates": [cx, cy],
            "button": button,
            "clicks": clicks,
            "confidence": find_result["confidence"],
        }
        audit_log(
            "gui_click_element",
            {"description": description, "x": cx, "y": cy},
            "success",
            f"Clicked '{matched_text}' at ({cx},{cy})",
        )
        return json.dumps(result, indent=2)

    except Exception as e:
        audit_log("gui_click_element", {"description": description}, "error", str(e))
        return json.dumps({"error": str(e)})


@register_tool()
def gui_observe_transition(
    action_description: str = "",
    wait_seconds: float = 1.0,
) -> str:
    """
    Detect screen state changes by comparing before/after snapshots.

    Takes a 'before' screenshot + element map, waits, then takes an 'after'
    snapshot. Returns a structured diff showing new, removed, and changed elements.
    """
    _check_pyautogui()

    try:
        ts = _ts()

        # BEFORE state
        before_path = str(_ARTIFACTS_DIR / f"transition_before_{ts}.png")
        pil_before = _take_screenshot_pil(before_path)
        elements_before = _ocr_image(pil_before)
        texts_before = {e["text"] for e in elements_before}

        # Wait for the transition to complete
        time.sleep(max(0.2, min(wait_seconds, 10.0)))

        # AFTER state
        after_path = str(_ARTIFACTS_DIR / f"transition_after_{ts}.png")
        pil_after = _take_screenshot_pil(after_path)
        elements_after = _ocr_image(pil_after)
        texts_after = {e["text"] for e in elements_after}

        # Compute diff
        new_elements = [e for e in elements_after if e["text"] not in texts_before]
        removed_elements = [e for e in elements_before if e["text"] not in texts_after]

        # Check overall visual change using image comparison
        visual_changed = False
        change_percent = 0.0
        if cv2 is not None and np is not None:
            arr_before = np.array(pil_before)
            arr_after = np.array(pil_after)
            if arr_before.shape == arr_after.shape:
                diff = cv2.absdiff(arr_before, arr_after)
                change_percent = float(
                    round((np.count_nonzero(diff) / diff.size) * 100, 2)
                )
                visual_changed = bool(change_percent > 1.0)

        result = {
            "action": action_description,
            "visual_changed": visual_changed,
            "pixel_change_percent": change_percent,
            "elements_before_count": len(elements_before),
            "elements_after_count": len(elements_after),
            "new_elements": [
                {"text": e["text"], "type": e["type"], "center": e["center"]}
                for e in new_elements[:20]
            ],
            "removed_elements": [
                {"text": e["text"], "type": e["type"]} for e in removed_elements[:20]
            ],
            "before_screenshot": before_path,
            "after_screenshot": after_path,
        }

        audit_log(
            "gui_observe_transition",
            {"action": action_description},
            "success",
            f"changed={visual_changed}, new={len(new_elements)}, removed={len(removed_elements)}",
        )
        return json.dumps(result, indent=2)

    except Exception as e:
        audit_log(
            "gui_observe_transition", {"action": action_description}, "error", str(e)
        )
        return json.dumps({"error": str(e)})


@register_tool()
def gui_scroll_screen(
    direction: str = "down",
    amount: int = 3,
    region: str = "",
) -> str:
    """
    Scroll the screen and return what is now visible via OCR.

    Unlike blind scrolling, this returns the actual post-scroll screen content
    so the agent knows what appeared/disappeared.
    """
    _check_pyautogui()

    try:
        scroll_val = -amount if direction == "down" else amount
        try:
            from tools.gui.platform.factory import get_platform_backend
            get_platform_backend().emit_scroll(scroll_val, 0, 0)
        except Exception:
            if pyautogui is not None:
                pyautogui.scroll(scroll_val)
        time.sleep(0.5)  # Wait for scroll animation

        # Capture and analyze post-scroll state
        ts = _ts()
        raw_path = str(_ARTIFACTS_DIR / f"scroll_{ts}.png")
        pil_img = _take_screenshot_pil(raw_path)

        parsed_region = None
        if region:
            try:
                parts = [int(x.strip()) for x in region.split(",")]
                if len(parts) == 4:
                    parsed_region = tuple(parts)
            except ValueError:
                pass

        elements = _ocr_image(pil_img, parsed_region)  # type: ignore

        result = {
            "scrolled": direction,
            "amount": amount,
            "visible_text_elements": len(elements),
            "elements": [
                {
                    "id": e["id"],
                    "text": e["text"],
                    "type": e["type"],
                    "center": e["center"],
                }
                for e in elements[:40]
            ],
            "screenshot_path": raw_path,
        }

        audit_log(
            "gui_scroll_screen",
            {"direction": direction, "amount": amount},
            "success",
            f"{len(elements)} elements visible after scroll",
        )
        return json.dumps(result, indent=2)

    except Exception as e:
        audit_log("gui_scroll_screen", {"direction": direction}, "error", str(e))
        return json.dumps({"error": str(e)})


@register_tool()
def gui_read_text_at(x: int, y: int, width: int, height: int) -> str:
    """
    Read (OCR) the text at a specific screen region.

    Crops the region, runs OCR, and returns the exact text found.
    Prevents the agent from hallucinating text content.
    """
    _check_pyautogui()
    _check_ocr()

    try:
        ts = _ts()
        raw_path = str(_ARTIFACTS_DIR / f"readtext_{ts}.png")
        pil_img = _take_screenshot_pil(raw_path)

        region = (x, y, width, height)
        elements = _ocr_image(pil_img, region)

        full_text = " ".join(e["text"] for e in elements)

        result = {
            "region": {"x": x, "y": y, "width": width, "height": height},
            "text": full_text,
            "elements": elements[:20],
            "screenshot_path": raw_path,
        }

        audit_log(
            "gui_read_text_at",
            {"x": x, "y": y, "w": width, "h": height},
            "success",
            f"Read {len(full_text)} chars",
        )
        return json.dumps(result, indent=2)

    except Exception as e:
        audit_log("gui_read_text_at", {"x": x, "y": y}, "error", str(e))
        return json.dumps({"error": str(e)})
