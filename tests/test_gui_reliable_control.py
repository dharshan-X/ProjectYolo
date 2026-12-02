"""Tests for Section 1: Reliable visual computer control."""

import json
from types import SimpleNamespace
from unittest import mock

import pytest

from tools.gui import actions, canvas, engine, grounding, perception, verification
from tools.gui.config import GUIConfig
from tools.gui.image_fallback import (
    FallbackImage,
    compute_pixel_diff_percent,
    create_synthetic_desktop_image,
    open_image_safe,
)
from tools.gui.models import BoundingBox, DisplayLayout, GUIState, GUIWindow, UIElement


def _cfg(**overrides) -> GUIConfig:
    cfg = GUIConfig.load()
    for k, v in overrides.items():
        setattr(cfg, k, v)
    return cfg


# ---------------------------------------------------------------------------
# 1. Working screenshots without Pillow/backend failures
# ---------------------------------------------------------------------------


def test_fallback_image_png_roundtrip_without_pillow(tmp_path):
    img = FallbackImage(120, 80, color=(30, 40, 50))
    img.fill_rect(10, 10, 40, 30, (220, 100, 40))
    out_path = tmp_path / "fallback.png"
    img.save(out_path)

    assert out_path.exists()
    raw = out_path.read_bytes()
    assert raw.startswith(b"\x89PNG\r\n\x1a\n")

    # Open with pil_image_mod=None to force pure-Python PNG decoder
    loaded = open_image_safe(out_path, pil_image_mod=None)
    assert isinstance(loaded, FallbackImage)
    assert loaded.size == (120, 80)
    assert loaded.getpixel((5, 5)) == (30, 40, 50)
    assert loaded.getpixel((20, 20)) == (220, 100, 40)

    cropped = loaded.crop((10, 10, 50, 40))
    assert cropped.size == (40, 30)
    resized = loaded.resize((32, 32))
    assert resized.size == (32, 32)
    assert len(resized.tobytes()) == 32 * 32 * 3


def test_x11_and_wayland_screenshot_when_pillow_is_none(monkeypatch, tmp_path):
    import tools.gui_ops as gui_ops
    from tools.gui.platform.wayland import WaylandBackend

    # Simulate Pillow missing (Image = None) and pyautogui missing
    monkeypatch.setattr(gui_ops, "Image", None)
    monkeypatch.setattr(gui_ops, "pyautogui", None)
    monkeypatch.setattr("tools.gui.platform.wayland.Image", None)

    sample = create_synthetic_desktop_image(160, 120)

    def fake_run(cmd, **kwargs):
        dest = cmd[-1]
        sample.save(dest)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}" if name in ("scrot", "grim") else None)
    monkeypatch.setattr("subprocess.run", fake_run)

    x11_img = gui_ops._raw_x11_take_screenshot()
    assert x11_img.size == (160, 120)

    wl_img = WaylandBackend().take_screenshot()
    assert wl_img.size == (160, 120)

    # Even if all display backends fail, gui_screenshot synthesizes a valid fallback PNG
    monkeypatch.setattr(
        "tools.gui.platform.factory.get_platform_backend",
        lambda: SimpleNamespace(
            take_screenshot=lambda save_path=None: (_ for _ in ()).throw(RuntimeError("display offline")),
            get_display_layout=lambda: DisplayLayout(monitors=[], virtual_width=320, virtual_height=200),
            get_active_windows=lambda: [{"id": "0x1", "title": "Blender", "x": 20, "y": 20, "w": 240, "h": 140}],
        ),
    )
    fallback_file = tmp_path / "headless_capture.png"
    res = gui_ops.gui_screenshot(str(fallback_file), confirm_func=lambda *_: True)
    assert "Screenshot saved to" in res
    assert fallback_file.exists()
    assert not gui_ops._is_blank_screenshot_image(fallback_file)


# ---------------------------------------------------------------------------
# 2. Stable application-window targeting
# ---------------------------------------------------------------------------


def test_x11_wmctrl_with_wm_class_and_active_window(monkeypatch):
    import tools.gui_ops as gui_ops

    wmctrl_out = (
        "0x01a00003  0 0    0    1920 1080 org.kde.krita     workstation Untitled - Krita\n"
        "0x02b00007  0 100  80   1600 900  blender.Blender   workstation scene.blend - Blender\n"
    )

    def fake_check_output(cmd, **kwargs):
        if cmd[:2] == ["xprop", "-root"]:
            return "_NET_ACTIVE_WINDOW(WINDOW): window id # 0x2b00007\n"
        if cmd[:3] == ["wmctrl", "-l", "-G"]:
            return wmctrl_out
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr("subprocess.check_output", fake_check_output)
    wins = gui_ops._raw_x11_get_active_windows()
    assert len(wins) == 2
    assert wins[0]["app_name"] == "krita"
    assert wins[0]["is_active"] is False
    assert wins[1]["app_name"] == "Blender"
    assert wins[1]["title"] == "scene.blend - Blender"
    assert wins[1]["is_active"] is True


def test_auto_refocus_when_target_window_lost_focus(monkeypatch):
    win_chat = GUIWindow(
        id="0x1",
        title="Ciel",
        bounds=BoundingBox(0, 0, 600, 800),
        is_active=True,
        app_name="yolo-desktop",
    )
    win_blender = GUIWindow(
        id="0x2",
        title="Blender",
        bounds=BoundingBox(600, 0, 1200, 800),
        is_active=False,
        app_name="Blender",
    )
    render_btn = UIElement(
        id="atspi-5",
        text="Render Image",
        type="push button",
        bounds=BoundingBox(700, 100, 120, 32),
        source="atspi",
        properties={"app": "Blender", "window": "Blender", "window_id": "0x2"},
    )
    state_before = GUIState(
        state_id="s-before",
        timestamp=0.0,
        screenshot_path=None,
        annotated_path=None,
        windows=[win_chat, win_blender],
        active_window=win_chat,
        elements=[render_btn],
        layout=DisplayLayout(monitors=[], virtual_width=1920, virtual_height=1080),
    )
    win_blender_active = GUIWindow(
        id="0x2",
        title="Blender",
        bounds=BoundingBox(600, 0, 1200, 800),
        is_active=True,
        app_name="Blender",
    )
    state_after = GUIState(
        state_id="s-after",
        timestamp=1.0,
        screenshot_path=None,
        annotated_path=None,
        windows=[win_chat, win_blender_active],
        active_window=win_blender_active,
        elements=[render_btn],
        layout=DisplayLayout(monitors=[], virtual_width=1920, virtual_height=1080),
    )

    focused_calls = []
    clicked_calls = []
    monkeypatch.setattr("tools.gui.actions.capture_state", mock.Mock(side_effect=[state_before, state_after]))
    monkeypatch.setattr("tools.gui.actions.wait_for_stability", lambda cfg: None)
    monkeypatch.setattr("tools.gui.actions.focus_window", lambda q: (focused_calls.append(q), True)[1])
    monkeypatch.setattr("tools.gui.actions.emit_click", lambda x, y, **kw: clicked_calls.append((x, y)))

    res = json.loads(actions.gui_action("Render Image", "click", {}, _cfg()))
    assert res["status"] == "success"
    assert "0x2" in focused_calls
    assert clicked_calls == [(760, 116)]


# ---------------------------------------------------------------------------
# 3. Direct use of accessibility element IDs
# ---------------------------------------------------------------------------


def test_direct_element_id_parameter_and_stable_atspi_id(monkeypatch):
    el_a = UIElement(
        id="atspi-10",
        text="Apply",
        type="push button",
        bounds=BoundingBox(100, 100, 80, 30),
        source="atspi",
        properties={
            "app": "Blender",
            "window": "Modifiers",
            "window_id": "0x10",
            "states": ["enabled", "sensitive"],
            "stable_id": "atspi:blender:modifiers:push button:apply",
        },
    )
    el_b = UIElement(
        id="atspi-11",
        text="Apply",
        type="push button",
        bounds=BoundingBox(100, 300, 80, 30),
        source="atspi",
        properties={
            "app": "Blender",
            "window": "Materials",
            "window_id": "0x11",
            "states": ["enabled", "sensitive"],
            "stable_id": "atspi:blender:materials:push button:apply",
        },
    )
    win = GUIWindow(id="0x11", title="Materials", bounds=BoundingBox(0, 0, 800, 600), is_active=True, app_name="Blender")
    st = GUIState(
        state_id="s1",
        timestamp=0.0,
        screenshot_path=None,
        annotated_path=None,
        windows=[win],
        active_window=win,
        elements=[el_a, el_b],
        layout=DisplayLayout(monitors=[], virtual_width=1920, virtual_height=1080),
    )
    monkeypatch.setattr("tools.gui.actions.capture_state", lambda cfg: st)

    # 1. Direct element_id parameter in gui_find
    res1 = json.loads(actions.gui_find(query="Apply", config=_cfg(), element_id="atspi-10"))
    assert res1["status"] == "success"
    assert res1["data"]["target"]["id"] == "atspi-10"
    assert res1["data"]["target"]["window"] == "Modifiers"

    # 2. Stable AT-SPI ID lookup
    res2 = json.loads(actions.gui_find(query="atspi:blender:materials:push button:apply", config=_cfg()))
    assert res2["status"] == "success"
    assert res2["data"]["target"]["id"] == "atspi-11"
    assert res2["data"]["target"]["states"] == ["enabled", "sensitive"]


# ---------------------------------------------------------------------------
# 4. Reliable coordinate grounding (HiDPI scaling & safe hit-point clamping)
# ---------------------------------------------------------------------------


def test_hidpi_ocr_coordinate_scaling_and_safe_clamping():
    layout = DisplayLayout(monitors=[], virtual_width=1920, virtual_height=1080)
    raw_ocr = [
        UIElement(
            id="ocr-0",
            text="File",
            type="button_or_menu",
            bounds=BoundingBox(x=200, y=100, width=160, height=60),
            source="ocr",
        )
    ]
    # 2x Retina screenshot (3840x2160) should rescale OCR boxes into 1920x1080 logical space
    scaled = perception.rescale_ocr_elements(raw_ocr, (3840, 2160), layout)
    assert scaled[0].bounds == BoundingBox(x=100, y=50, width=80, height=30)
    assert scaled[0].properties["hidpi_scale"] == 2.0

    # Safe hit-point clamping avoids (0, 0) hot corner and clamps inside window bounds
    hot_corner_el = UIElement(
        id="atspi-0",
        text="Activities",
        type="button",
        bounds=BoundingBox(x=-10, y=-10, width=12, height=12),
        source="atspi",
    )
    hx, hy = grounding.compute_safe_hit_point(hot_corner_el, screen_size=(1920, 1080))
    assert hx >= 1 and hy >= 1

    clipped_el = UIElement(
        id="atspi-1",
        text="Edge Button",
        type="button",
        bounds=BoundingBox(x=780, y=580, width=100, height=60),
        source="atspi",
    )
    win = GUIWindow(id="w1", title="App", bounds=BoundingBox(x=0, y=0, width=800, height=600), is_active=True)
    cx, cy = grounding.compute_safe_hit_point(clipped_el, window=win, screen_size=(1920, 1080))
    assert 0 < cx < 800
    assert 0 < cy < 600


# ---------------------------------------------------------------------------
# 5. Visual state verification after every action (Local ROI + AT-SPI state diff)
# ---------------------------------------------------------------------------


def test_local_roi_visual_verification_catches_subtle_widget_change(tmp_path):
    # Full HD 1920x1080 image where only a 20x20 checkbox at (400, 300) changes color.
    # Global pixel change is (20*20)/(1920*1080) = 0.019% (< 0.25% global threshold),
    # but Local ROI pixel change around (400, 300) is > 2.5% and must be verified!
    img_before = FallbackImage(640, 480, color=(40, 44, 52))
    img_after = img_before.copy()
    img_after.fill_rect(200, 150, 14, 14, (80, 220, 100))

    p_before = tmp_path / "before_roi.png"
    p_after = tmp_path / "after_roi.png"
    img_before.save(p_before)
    img_after.save(p_after)

    chk = UIElement(
        id="atspi-9",
        text="Enable Bloom",
        type="check box",
        bounds=BoundingBox(196, 146, 22, 22),
        source="atspi",
    )
    win = GUIWindow(id="w1", title="Blender", bounds=BoundingBox(0, 0, 640, 480), is_active=True)
    s_before = GUIState("s1", 0.0, str(p_before), None, [win], win, [chk], DisplayLayout([], 640, 480))
    s_after = GUIState("s2", 1.0, str(p_after), None, [win], win, [chk], DisplayLayout([], 640, 480))

    details = verification.verify_transition_detailed(s_before, s_after, target=chk)
    assert details["changed"] is True
    assert "roi_pixel_diff" in details["channels"]
    assert details["roi_pixel_delta"] >= 0.80


def test_target_atspi_state_transition_verified_without_pixel_change():
    chk_before = UIElement(
        id="atspi-3",
        text="Snap to Grid",
        type="toggle button",
        bounds=BoundingBox(100, 100, 80, 28),
        source="atspi",
        properties={"states": ["enabled", "sensitive"], "stable_id": "atspi:blender:main:toggle button:snap to grid"},
    )
    chk_after = UIElement(
        id="atspi-3",
        text="Snap to Grid",
        type="toggle button",
        bounds=BoundingBox(100, 100, 80, 28),
        source="atspi",
        properties={
            "states": ["enabled", "sensitive", "checked"],
            "stable_id": "atspi:blender:main:toggle button:snap to grid",
        },
    )
    win = GUIWindow(id="w1", title="Blender", bounds=BoundingBox(0, 0, 800, 600), is_active=True)
    s_before = GUIState("s1", 0.0, None, None, [win], win, [chk_before], DisplayLayout([], 800, 600))
    s_after = GUIState("s2", 1.0, None, None, [win], win, [chk_after], DisplayLayout([], 800, 600))

    details = verification.verify_transition_detailed(s_before, s_after, target=chk_before)
    assert details["changed"] is True
    assert "target_state" in details["channels"]
    assert "checked" in details["message"]


# ---------------------------------------------------------------------------
# 6. Better support for canvas applications such as Blender
# ---------------------------------------------------------------------------


def test_blender_canvas_landmarks_and_viewport_actions(monkeypatch):
    blender_win = GUIWindow(
        id="0x99",
        title="Blender - [cube.blend]",
        bounds=BoundingBox(0, 0, 1920, 1080),
        is_active=True,
        app_name="Blender",
    )
    synthesized = canvas.synthesize_canvas_elements([blender_win], [])
    ids = {e.id for e in synthesized}
    assert "canvas-blender-viewport" in ids
    assert "canvas-blender-outliner" in ids
    assert "canvas-blender-properties" in ids
    assert "canvas-blender-timeline" in ids
    assert "canvas-blender-toolbar" in ids
    assert "canvas-blender-sidebar" in ids

    state_before = GUIState(
        state_id="b1",
        timestamp=0.0,
        screenshot_path=None,
        annotated_path=None,
        windows=[blender_win],
        active_window=blender_win,
        elements=synthesized,
        layout=DisplayLayout([], 1920, 1080),
    )
    # Simulate a new object appearing in Outliner after pressing Shift+A or orbiting
    state_after = GUIState(
        state_id="b2",
        timestamp=1.0,
        screenshot_path=None,
        annotated_path=None,
        windows=[blender_win],
        active_window=blender_win,
        elements=synthesized + [
            UIElement(
                id="ocr-1",
                text="Cube.001",
                type="label",
                bounds=BoundingBox(1600, 120, 80, 20),
                source="ocr",
            )
        ],
        layout=DisplayLayout([], 1920, 1080),
    )

    moved_positions = []
    pressed_keys = []
    drag_calls = []
    monkeypatch.setattr("tools.gui.actions.capture_state", mock.Mock(side_effect=[state_before, state_after]))
    monkeypatch.setattr("tools.gui.actions.wait_for_stability", lambda cfg: None)
    monkeypatch.setattr("tools.gui.actions.emit_move", lambda x, y, **kw: moved_positions.append((x, y)))
    monkeypatch.setattr("tools.gui.actions.emit_key", lambda k: pressed_keys.append(k))
    monkeypatch.setattr("tools.gui.actions.emit_drag", lambda sx, sy, ex, ey, **kw: drag_calls.append((sx, sy, ex, ey, kw)))

    # Region-sensitive hotkey in Blender: pre-positions cursor over 3D Viewport before sending key
    key_res = json.loads(
        actions.gui_action("3D Viewport", "press_key", {"key": "shift+a"}, _cfg(), window="Blender")
    )
    assert key_res["status"] == "success"
    assert len(moved_positions) == 1
    vx, vy = moved_positions[0]
    assert 100 < vx < 1400 and 80 < vy < 800
    assert pressed_keys == ["shift+a"]

    # Orbit action in Blender 3D Viewport uses middle-mouse drag
    monkeypatch.setattr("tools.gui.actions.capture_state", mock.Mock(side_effect=[state_before, state_after]))
    orbit_res = json.loads(
        actions.gui_action("3D Viewport", "orbit", {"dx": 150, "dy": -80}, _cfg(), window="Blender")
    )
    assert orbit_res["status"] == "success"
    assert len(drag_calls) == 1
    assert drag_calls[0][4].get("button") == "middle"


# ---------------------------------------------------------------------------
# 7. Ability to distinguish identical labels in different windows
# ---------------------------------------------------------------------------


def test_distinguish_identical_labels_across_two_windows_of_same_app(monkeypatch):
    win_main = GUIWindow(
        id="0x101",
        title="project_alpha.py - Code",
        bounds=BoundingBox(0, 0, 960, 1080),
        is_active=True,
        app_name="code",
    )
    win_secondary = GUIWindow(
        id="0x102",
        title="project_beta.py - Code",
        bounds=BoundingBox(960, 0, 960, 1080),
        is_active=False,
        app_name="code",
    )
    save_alpha = UIElement(
        id="atspi-1",
        text="Save",
        type="push button",
        bounds=BoundingBox(100, 60, 80, 30),
        source="atspi",
        properties={"app": "code", "window": "project_alpha.py - Code", "window_id": "0x101"},
    )
    save_beta = UIElement(
        id="atspi-2",
        text="Save",
        type="push button",
        bounds=BoundingBox(1060, 60, 80, 30),
        source="atspi",
        properties={"app": "code", "window": "project_beta.py - Code", "window_id": "0x102"},
    )
    state = GUIState(
        state_id="s-multi",
        timestamp=0.0,
        screenshot_path=None,
        annotated_path=None,
        windows=[win_main, win_secondary],
        active_window=win_main,
        elements=[save_alpha, save_beta],
        layout=DisplayLayout([], 1920, 1080),
    )
    monkeypatch.setattr("tools.gui.actions.capture_state", lambda cfg: state)
    monkeypatch.setattr("tools.gui.actions.focus_window", lambda q: True)
    monkeypatch.setattr("tools.gui.actions.wait_for_stability", lambda cfg: None)

    # 1. Targeting window="project_beta.py - Code" selects save_beta (atspi-2)
    res_beta = json.loads(actions.gui_find("Save", _cfg(), window="project_beta.py - Code"))
    assert res_beta["status"] == "success"
    assert res_beta["data"]["target"]["id"] == "atspi-2"
    assert res_beta["data"]["target"]["window"] == "project_beta.py - Code"

    # 2. Targeting window="project_alpha.py - Code" selects save_alpha (atspi-1)
    res_alpha = json.loads(actions.gui_find("Save", _cfg(), window="project_alpha.py - Code"))
    assert res_alpha["status"] == "success"
    assert res_alpha["data"]["target"]["id"] == "atspi-1"
    assert res_alpha["data"]["target"]["window"] == "project_alpha.py - Code"

    # 3. Inline window qualifier in query ("Save in 'project_beta.py - Code'") selects save_beta
    res_inline = json.loads(actions.gui_find("Save in 'project_beta.py - Code'", _cfg()))
    assert res_inline["status"] == "success"
    assert res_inline["data"]["target"]["id"] == "atspi-2"
