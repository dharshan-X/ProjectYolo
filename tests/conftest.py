import sys
from unittest.mock import MagicMock
import pytest

# Mock pyautogui globally for tests to prevent X11 Display/XauthError in headless testing environments
mock_pyautogui = MagicMock()
mock_pyautogui.size.return_value = (1366, 768)
sys.modules["pyautogui"] = mock_pyautogui


@pytest.fixture(autouse=True)
def isolated_gui_backend(monkeypatch):
    # Never let the developer's Wayland session select real ydotool/wtype input
    # in tests that only mock pyautogui. Platform-specific tests can override.
    monkeypatch.setenv("YOLO_GUI_BACKEND", "x11")
    factory = sys.modules.get("tools.gui.platform.factory")
    if factory:
        factory.reset_platform_backend()
    yield
    factory = sys.modules.get("tools.gui.platform.factory")
    if factory:
        factory.reset_platform_backend()
