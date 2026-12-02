"""
Headless tests for the V2 GUI subsystem (tools/gui package).

conftest.py mocks pyautogui globally, and all perception/screenshot helpers are
patched here, so these run without a display.
"""

import json
from unittest import mock

from tools.gui.config import GUIConfig
from tools.gui.models import BoundingBox, DisplayLayout, GUIState, GUIWindow, UIElement
from tools.gui import engine, perception


def _config(**overrides) -> GUIConfig:
    cfg = GUIConfig.load()
    for k, v in overrides.items():
        setattr(cfg, k, v)
    return cfg


def _element(text, x=0, y=0, w=100, h=30, source="atspi", type_="button") -> UIElement:
    return UIElement(
        id=text,
        text=text,
        type=type_,
        bounds=BoundingBox(x=x, y=y, width=w, height=h),
        source=source,
    )


def _window(title="Main Window", x=0, y=0, w=800, h=600) -> GUIWindow:
    return GUIWindow(
        id="1", title=title, bounds=BoundingBox(x=x, y=y, width=w, height=h), is_active=True
    )


def _state(elements, active_window=None, state_id="s1") -> GUIState:
    return GUIState(
        state_id=state_id,
        timestamp=0.0,
        screenshot_path=None,
        annotated_path=None,
        windows=[active_window] if active_window else [],
        active_window=active_window,
        elements=elements,
        layout=DisplayLayout(monitors=[], virtual_width=1366, virtual_height=768),
    )


def _mock_engine_deps(monkeypatch, elements):
    """Patch engine's perception + screenshot + window helpers to stay headless."""
    monkeypatch.setattr("tools.gui.engine.get_atspi_elements", lambda: elements)
    monkeypatch.setattr("tools.gui.engine.get_ocr_elements", lambda pil: [])
    monkeypatch.setattr("tools.gui.engine._get_active_windows", lambda: [])
    monkeypatch.setattr("tools.gui.engine._take_screenshot_pil", lambda *a, **k: None)
    monkeypatch.setattr(
        "tools.gui.engine.get_display_layout",
        lambda: DisplayLayout(monitors=[], virtual_width=1366, virtual_height=768),
    )


# ---------------------------------------------------------------------------
# Import + package integrity
# ---------------------------------------------------------------------------


def test_package_imports():
    from tools.gui import (  # noqa: F401
        gui_observe,
        gui_find,
        gui_action,
        capture_state,
        wait_for_stability,
        get_atspi_elements,
        get_ocr_elements,
        merge_elements,
    )

    assert callable(gui_observe)
    assert callable(gui_find)
    assert callable(gui_action)


# ---------------------------------------------------------------------------
# capture_state
# ---------------------------------------------------------------------------


def test_capture_state_headless(monkeypatch):
    elements = [_element("Submit"), _element("Cancel", x=200, y=0)]
    _mock_engine_deps(monkeypatch, elements)

    state = engine.capture_state(_config(save_debug_artifacts=False))

    assert state.state_id
    assert len(state.elements) == 2
    assert state.elements[0].text == "Submit"
    assert state.elements[0].source == "atspi"


def test_capture_state_caps_elements(monkeypatch):
    elements = [_element(f"el{i}") for i in range(50)]
    _mock_engine_deps(monkeypatch, elements)

    state = engine.capture_state(_config(save_debug_artifacts=False, max_elements=10))

    assert len(state.elements) == 10


# ---------------------------------------------------------------------------
# perception
# ---------------------------------------------------------------------------


def test_merge_elements_dedupes_by_center():
    atspi = [_element("Submit", x=0, y=0, w=100, h=30)]
    ocr = [
        _element("Submit", x=10, y=5, w=80, h=20, source="ocr"),  # center inside atspi
        _element("Footer", x=500, y=600, w=50, h=20, source="ocr"),  # outside
    ]

    merged = perception.merge_elements(atspi, ocr)

    assert [e.text for e in merged] == ["Submit", "Footer"]
    assert merged[1].source == "merged"


def test_merge_elements_no_duplicates_when_empty():
    assert perception.merge_elements([], []) == []


# ---------------------------------------------------------------------------
# gui_find / gui_action (via actions.py with mocked capture_state)
# ---------------------------------------------------------------------------


def test_gui_find_success(monkeypatch):
    from tools.gui.actions import gui_find

    elements = [
        _element("Save"),
        _element("Cancel", x=200, y=0),
        _element("Open", x=400, y=0),
    ]
    monkeypatch.setattr(
        "tools.gui.actions.capture_state", lambda cfg: _state(elements, active_window=_window())
    )

    result = json.loads(gui_find("Save", _config()))

    assert result["status"] == "success"
    assert result["data"]["target"]["text"] == "Save"


def test_gui_find_not_found(monkeypatch):
    from tools.gui.actions import gui_find

    monkeypatch.setattr(
        "tools.gui.actions.capture_state", lambda cfg: _state([], active_window=_window())
    )

    result = json.loads(gui_find("Missing", _config()))

    assert result["status"] == "error"
    assert result["reason"] == "element_not_found"


def test_gui_action_click_verifies_transition(monkeypatch):
    from tools.gui.actions import gui_action

    before = _state([_element("OK")], active_window=_window("Window A"), state_id="before")
    after = _state([_element("OK")], active_window=_window("Window B"), state_id="after")

    monkeypatch.setattr(
        "tools.gui.actions.capture_state", mock.Mock(side_effect=[before, after])
    )
    monkeypatch.setattr("tools.gui.actions.wait_for_stability", lambda cfg: None)
    monkeypatch.setattr("tools.gui.actions.emit_click", lambda *a, **k: None)

    result = json.loads(gui_action("OK", "click", {}, _config()))

    assert result["status"] == "success"
    assert result["data"]["action"] == "click"
    assert "Window focus changed" in result["data"]["verification"]


def test_gui_action_unknown_action(monkeypatch):
    from tools.gui.actions import gui_action

    monkeypatch.setattr(
        "tools.gui.actions.capture_state", lambda cfg: _state([_element("OK")])
    )
    monkeypatch.setattr("tools.gui.actions.wait_for_stability", lambda cfg: None)

    result = json.loads(gui_action("OK", "swipe", {}, _config()))

    assert result["status"] == "error"
    assert result["reason"] == "invalid_action"


# ---------------------------------------------------------------------------
# wait_for_stability
# ---------------------------------------------------------------------------


def test_wait_for_stability_timeout_no_raise(monkeypatch):
    # Element signature keeps changing → never stabilizes → times out, no raise
    monkeypatch.setattr(
        "tools.gui.engine.get_atspi_elements",
        mock.Mock(side_effect=lambda: [_element(f"churn{i}") for i in range(3)]),
    )
    monkeypatch.setattr("time.sleep", lambda s: None)

    cfg = _config(
        action_timeout_seconds=0.2,
        stability_poll_seconds=0.01,
        stability_required_polls=3,
    )

    # No exception == success
    engine.wait_for_stability(cfg)


# ---------------------------------------------------------------------------
# Extended Action & Verification Tests
# ---------------------------------------------------------------------------


def test_gui_action_type_in_place_verification(monkeypatch):
    from tools.gui.actions import gui_action

    input_el = _element("Search Input", x=50, y=50, w=200, h=40, type_="input")
    state = _state([input_el], active_window=_window())

    monkeypatch.setattr("tools.gui.actions.capture_state", mock.Mock(return_value=state))
    monkeypatch.setattr("tools.gui.actions.wait_for_stability", lambda cfg: None)
    click_mock = mock.Mock()
    type_mock = mock.Mock()
    monkeypatch.setattr("tools.gui.actions.emit_click", click_mock)
    monkeypatch.setattr("tools.gui.actions.emit_type", type_mock)

    result = json.loads(gui_action("Search Input", "type", {"text": "ProjectYolo"}, _config()))

    assert result["status"] == "error"
    assert result["reason"] == "verification_failed"
    assert result["context"]["action_sent"] is True
    assert "unverified" in result["message"]
    type_mock.assert_called_once_with("ProjectYolo")


def test_gui_action_double_click(monkeypatch):
    from tools.gui.actions import gui_action

    icon_el = _element("My File.txt", x=100, y=100, w=60, h=60, type_="icon")
    state = _state([icon_el], active_window=_window())

    monkeypatch.setattr("tools.gui.actions.capture_state", mock.Mock(return_value=state))
    monkeypatch.setattr("tools.gui.actions.wait_for_stability", lambda cfg: None)
    click_mock = mock.Mock()
    monkeypatch.setattr("tools.gui.actions.emit_click", click_mock)

    result = json.loads(gui_action("My File.txt", "double_click", {}, _config()))

    assert result["status"] == "error"
    assert result["reason"] == "verification_failed"
    assert result["context"]["action_sent"] is True
    click_mock.assert_called_once_with(130, 130, button="left", clicks=2)


def test_gui_action_press_key(monkeypatch):
    from tools.gui.actions import gui_action

    state = _state([], active_window=_window())
    monkeypatch.setattr("tools.gui.actions.capture_state", mock.Mock(return_value=state))
    monkeypatch.setattr("tools.gui.actions.wait_for_stability", lambda cfg: None)
    key_mock = mock.Mock()
    monkeypatch.setattr("tools.gui.actions.emit_key", key_mock)

    # Key via query or action_args
    result = json.loads(gui_action("Return", "press_key", {}, _config()))

    assert result["status"] == "error"
    assert result["reason"] == "verification_failed"
    assert result["context"]["action_sent"] is True
    key_mock.assert_called_once_with("Return")


def test_gui_action_drag(monkeypatch):
    from tools.gui.actions import gui_action

    handle = _element("Slider Handle", x=50, y=100, w=20, h=20, type_="slider")
    state = _state([handle], active_window=_window())

    monkeypatch.setattr("tools.gui.actions.capture_state", mock.Mock(return_value=state))
    monkeypatch.setattr("tools.gui.actions.wait_for_stability", lambda cfg: None)
    drag_mock = mock.Mock()
    monkeypatch.setattr("tools.gui.actions.emit_drag", drag_mock)

    result = json.loads(gui_action("Slider Handle", "drag", {"to_x": 250, "to_y": 100}, _config()))

    assert result["status"] == "error"
    assert result["reason"] == "verification_failed"
    assert result["context"]["action_sent"] is True
    drag_mock.assert_called_once_with(60, 110, 250, 100, duration=0.5)


def test_gui_action_in_place_click_verification(monkeypatch):
    from tools.gui.actions import gui_action

    btn = _element("Toggle Option", x=50, y=50, w=100, h=30, type_="checkbox")
    state = _state([btn], active_window=_window())

    monkeypatch.setattr("tools.gui.actions.capture_state", mock.Mock(return_value=state))
    monkeypatch.setattr("tools.gui.actions.wait_for_stability", lambda cfg: None)
    monkeypatch.setattr("tools.gui.actions.emit_click", lambda *a, **k: None)

    result = json.loads(gui_action("Toggle Option", "click", {}, _config()))

    assert result["status"] == "error"
    assert result["reason"] == "verification_failed"
    assert "unverified" in result["message"]


def test_spatial_grounding_word_boundaries():
    from tools.gui.grounding import ground_element

    # "Desktop" should NOT trigger "top" spatial penalty when bounds.y > 300
    desktop_el = _element("Desktop", x=100, y=800, w=120, h=40, type_="button")
    res = ground_element("Desktop", [desktop_el], _config(), active_window=_window())

    assert res.status == "success"
    assert res.target.text == "Desktop"
    assert res.confidence >= 0.70


def test_get_display_layout_fallbacks(monkeypatch):
    import sys
    from tools.gui.backend import get_display_layout

    # Mock all underlying display probes failing
    monkeypatch.setitem(sys.modules, "Xlib.display", None)
    monkeypatch.setattr("pyautogui.size", mock.Mock(side_effect=Exception("No GUI display")))
    monkeypatch.setattr("subprocess.run", mock.Mock(side_effect=FileNotFoundError("xrandr not found")))

    layout = get_display_layout()
    assert layout.virtual_width >= 800
    assert layout.virtual_height >= 600
    assert len(layout.monitors) >= 1


def test_grounding_role_stripping_and_word_boundaries():
    from tools.gui.grounding import compute_text_score, ground_element

    # "Save button" should match "Save" with high confidence (role stripping)
    assert compute_text_score("Save button", "Save") >= 0.90
    # Short substring "ok" must NOT falsely match "token" at 0.9
    assert compute_text_score("ok", "token") < 0.70

    # Unique exact match ("Save") should win over partial match ("Save As") without failing as ambiguous
    save_el = _element("Save", x=50, y=50, w=80, h=30, type_="push button")
    save_as_el = _element("Save As", x=150, y=50, w=80, h=30, type_="push button")
    res = ground_element("Save", [save_el, save_as_el], _config(), active_window=_window())
    assert res.status == "success"
    assert res.target.text == "Save"


def test_grounding_deprioritizes_self_chat_window():
    from tools.gui.grounding import ground_element

    self_el = UIElement(
        id="self-1",
        text="File",
        type="button",
        bounds=BoundingBox(x=900, y=200, width=80, height=30),
        source="atspi",
        properties={"app": "yolo-desktop"},
    )
    target_el = UIElement(
        id="app-1",
        text="File",
        type="button",
        bounds=BoundingBox(x=50, y=30, width=80, height=30),
        source="atspi",
        properties={"app": "org.gnome.Nautilus"},
    )
    target_win = GUIWindow(
        id="0x2",
        title="Files",
        bounds=BoundingBox(x=0, y=0, width=800, height=600),
        is_active=False,
        app_name="org.gnome.Nautilus",
    )
    res = ground_element("File", [self_el, target_el], _config(), active_window=target_win)
    assert res.status == "success"
    assert res.target.id == "app-1"


def test_verify_transition_screenshot_pixel_diff(tmp_path):
    from PIL import Image
    from tools.gui.verification import verify_transition

    img1_path = tmp_path / "before.png"
    img2_path = tmp_path / "after.png"
    Image.new("RGB", (100, 100), color=(20, 20, 20)).save(img1_path)
    Image.new("RGB", (100, 100), color=(220, 220, 220)).save(img2_path)

    s_before = _state([_element("Run")], active_window=_window("Term"), state_id="s1")
    s_after = _state([_element("Run")], active_window=_window("Term"), state_id="s2")
    s_before.screenshot_path = str(img1_path)
    s_after.screenshot_path = str(img2_path)

    changed, msg = verify_transition(s_before, s_after)
    assert changed is True
    assert "visual content changed" in msg


def test_gui_focus_window_and_window_scoped_find(monkeypatch):
    from tools.gui.actions import gui_focus_window, gui_find

    win_ciel = GUIWindow(
        id="0x1",
        title="Ciel",
        bounds=BoundingBox(700, 0, 666, 768),
        is_active=True,
        app_name="yolo-desktop",
        workspace="1",
        on_active_workspace=True,
    )
    win_editor = GUIWindow(
        id="0x2",
        title="Code Editor",
        bounds=BoundingBox(0, 0, 700, 768),
        is_active=False,
        app_name="code",
        workspace="2",
        on_active_workspace=False,
    )
    el_ciel = UIElement(
        id="c1",
        text="Run",
        type="button",
        bounds=BoundingBox(800, 100, 80, 30),
        source="atspi",
        properties={"app": "yolo-desktop"},
    )
    el_editor = UIElement(
        id="e1",
        text="Run",
        type="button",
        bounds=BoundingBox(100, 100, 80, 30),
        source="atspi",
        properties={"app": "code"},
    )
    mock_state = GUIState(
        state_id="st-focus",
        timestamp=0.0,
        screenshot_path=None,
        annotated_path=None,
        windows=[win_ciel, win_editor],
        active_window=win_ciel,
        elements=[el_ciel, el_editor],
        layout=DisplayLayout(monitors=[], virtual_width=1366, virtual_height=768),
    )

    monkeypatch.setattr("tools.gui.actions.focus_window", lambda q: q == "code")
    monkeypatch.setattr("tools.gui.actions.wait_for_stability", lambda cfg: None)
    monkeypatch.setattr("tools.gui.actions.capture_state", lambda cfg: mock_state)

    focus_res = json.loads(gui_focus_window("code", _config()))
    assert focus_res["status"] == "success"
    assert focus_res["data"]["focused_query"] == "code"

    find_res = json.loads(gui_find("Run", _config(), window="code"))
    assert find_res["status"] == "success"
    assert find_res["data"]["target"]["app"] == "code"
    assert find_res["data"]["target"]["bounds"] == [100, 100, 80, 30]


def test_grounding_by_element_id_and_snapshot_shift(monkeypatch):
    from tools.gui.actions import gui_observe, gui_action
    from tools.gui.grounding import ground_element

    el_close_dialog = UIElement(
        id="atspi-23",
        text="Close",
        type="push button",
        bounds=BoundingBox(362, 95, 34, 34),
        source="atspi",
        properties={"app": "Console"},
    )
    el_close_window = UIElement(
        id="atspi-27",
        text="Close",
        type="push button",
        bounds=BoundingBox(651, 51, 24, 24),
        source="atspi",
        properties={"app": "Console"},
    )

    # Direct ID lookup disambiguates duplicate "Close" buttons with confidence 1.0
    res_direct = ground_element("atspi-23", [el_close_dialog, el_close_window], _config())
    assert res_direct.status == "success"
    assert res_direct.target.id == "atspi-23"
    assert res_direct.confidence == 1.0

    res_prefixed = ground_element("id:atspi-27", [el_close_dialog, el_close_window], _config())
    assert res_prefixed.status == "success"
    assert res_prefixed.target.id == "atspi-27"

    # Snapshot stability across gui_observe -> gui_action when sequential AT-SPI IDs shift by 1
    win = _window("Console", 0, 32, 700, 736)
    win.app_name = "Console"
    obs_state = _state([el_close_dialog, el_close_window], active_window=win, state_id="s-obs")

    shifted_close = UIElement(
        id="atspi-22",
        text="Close",
        type="push button",
        bounds=BoundingBox(362, 95, 34, 34),
        source="atspi",
        properties={"app": "Console"},
    )
    shifted_other = UIElement(
        id="atspi-23",
        text="Control how alerts are indicated",
        type="list item",
        bounds=BoundingBox(67, 456, 333, 52),
        source="atspi",
        properties={"app": "Console"},
    )
    before_state = _state([shifted_close, shifted_other], active_window=win, state_id="s-before")
    after_state = _state([shifted_other], active_window=win, state_id="s-after")

    monkeypatch.setattr(
        "tools.gui.actions.capture_state",
        mock.Mock(side_effect=[obs_state, before_state, after_state]),
    )
    monkeypatch.setattr("tools.gui.actions.wait_for_stability", lambda cfg: None)
    clicked = []
    monkeypatch.setattr("tools.gui.actions.emit_click", lambda x, y, **kw: clicked.append((x, y)))

    obs_json = json.loads(gui_observe(_config()))
    assert obs_json["status"] == "success"

    act_json = json.loads(gui_action("atspi-23", "click", {}, _config()))
    assert act_json["status"] == "success"
    assert act_json["data"]["target"] == "Close"
    assert clicked == [(379, 112)]


def test_occluded_inactive_window_filtered_out():
    from tools.gui.actions import _filter_elements_for_state

    win_fg = GUIWindow(
        id="atspi-win-1",
        title="Console",
        bounds=BoundingBox(0, 32, 1366, 736),
        is_active=True,
        app_name="Console",
    )
    win_bg = GUIWindow(
        id="atspi-win-2",
        title="Trash",
        bounds=BoundingBox(0, 32, 1366, 736),
        is_active=False,
        app_name="org.gnome.Nautilus",
    )
    el_fg = UIElement(
        id="atspi-1",
        text="New Tab",
        type="push button",
        bounds=BoundingBox(600, 45, 24, 24),
        source="atspi",
        properties={"app": "Console"},
    )
    el_bg = UIElement(
        id="atspi-2",
        text="Music",
        type="list item",
        bounds=BoundingBox(30, 385, 210, 36),
        source="atspi",
        properties={"app": "org.gnome.Nautilus"},
    )
    state = GUIState(
        state_id="s-occ",
        timestamp=0.0,
        screenshot_path=None,
        annotated_path=None,
        windows=[win_fg, win_bg],
        active_window=win_fg,
        elements=[el_fg, el_bg],
        layout=DisplayLayout(monitors=[], virtual_width=1366, virtual_height=768),
    )

    filtered = _filter_elements_for_state(state, win_fg)
    assert [e.id for e in filtered] == ["atspi-1"]


def test_merge_elements_suppresses_ocr_substring_inside_atspi():
    atspi_el = UIElement(
        id="atspi-10",
        text="Music",
        type="list item",
        bounds=BoundingBox(30, 385, 210, 36),
        source="atspi",
        properties={"app": "org.gnome.Nautilus"},
    )
    ocr_dup = UIElement(
        id="ocr-5",
        text="43 Music",
        type="text",
        bounds=BoundingBox(40, 390, 90, 20),
        source="ocr",
    )
    merged = perception.merge_elements([atspi_el], [ocr_dup])
    assert len(merged) == 1
    assert merged[0].id == "atspi-10"



