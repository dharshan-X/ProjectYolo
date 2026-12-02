# tools/gui/platform/wayland.py
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from PIL import Image
except ImportError:
    Image = None  # type: ignore

from tools.base import audit_log
from tools.gui.image_fallback import open_image_safe
from tools.gui.models import DisplayLayout, Monitor
from tools.gui.platform.base import PlatformBackend


def _is_blank_screenshot_image(path: Any) -> bool:
    from tools.gui_ops import _is_blank_screenshot_image as _check_blank

    return _check_blank(path)

try:
    import pyautogui
except Exception:
    pyautogui = None

try:
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi
    if hasattr(Atspi, "set_timeout"):
        Atspi.set_timeout(250, 500)
except (ImportError, ValueError):
    Atspi = None


class WaylandBackend(PlatformBackend):
    """Universal Wayland driver supporting GNOME, Hyprland, Sway, KDE, and wlroots."""

    def __init__(self):
        self.compositor = self._detect_compositor()
        self._rd_sess: Any = None

    def _detect_compositor(self) -> str:
        desktop = os.getenv("XDG_CURRENT_DESKTOP", "").lower()
        session = os.getenv("DESKTOP_SESSION", "").lower()
        desktop = desktop or session
        if "hyprland" in desktop:
            return "hyprland"
        if "sway" in desktop:
            return "sway"
        if "gnome" in desktop:
            return "gnome"
        if "kde" in desktop or "plasma" in desktop:
            return "kde"
        if shutil.which("hyprctl"):
            return "hyprland"
        if shutil.which("swaymsg"):
            return "sway"
        if shutil.which("gnome-screenshot"):
            return "gnome"
        if shutil.which("spectacle"):
            return "kde"
        return "generic"

    # -----------------------------------------------------------------------
    # Screen Capture Cascade
    # -----------------------------------------------------------------------
    def take_screenshot(self, save_path: Optional[str] = None) -> Image.Image:
        """Capture screen using grim, gnome-screenshot, portal, or XWayland fallback."""
        if save_path:
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            temp_dest = save_path
        else:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                temp_dest = tmp.name

        # 1. Grim (wlroots / Hyprland / Sway)
        if shutil.which("grim"):
            try:
                res = subprocess.run(["grim", temp_dest], capture_output=True, timeout=3)
                if res.returncode == 0 and not _is_blank_screenshot_image(temp_dest):
                    return self._finalize_image(temp_dest, save_path)
            except Exception:
                pass

        # 2. GNOME Screenshot
        if shutil.which("gnome-screenshot"):
            try:
                res = subprocess.run(["gnome-screenshot", "-f", temp_dest], capture_output=True, timeout=3)
                if res.returncode == 0 and not _is_blank_screenshot_image(temp_dest):
                    return self._finalize_image(temp_dest, save_path)
            except Exception:
                pass

        # 3. Spectacle (KDE)
        if shutil.which("spectacle"):
            try:
                res = subprocess.run(["spectacle", "-b", "-n", "-o", temp_dest], capture_output=True, timeout=3)
                if res.returncode == 0 and not _is_blank_screenshot_image(temp_dest):
                    return self._finalize_image(temp_dest, save_path)
            except Exception:
                pass

        # 4. GNOME Shell D-Bus Screenshot
        if self._take_gnome_shell_dbus_screenshot(temp_dest):
            return self._finalize_image(temp_dest, save_path)

        # 5. GNOME Mutter ScreenCast + PipeWire (GNOME Wayland without gnome-screenshot)
        if self._take_mutter_screencast_screenshot(temp_dest):
            return self._finalize_image(temp_dest, save_path)

        # 6. Fallback to XWayland capture via scrot or pyautogui
        if not save_path:
            try:
                os.remove(temp_dest)
            except Exception:
                pass
        from tools.gui_ops import _raw_x11_take_screenshot
        return _raw_x11_take_screenshot(save_path)

    def _take_gnome_shell_dbus_screenshot(self, temp_dest: str) -> bool:
        """Capture screen on GNOME Wayland via org.gnome.Shell.Screenshot D-Bus method."""
        if self.compositor != "gnome":
            return False
        try:
            from gi.repository import Gio, GLib

            conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            res = conn.call_sync(
                "org.gnome.Shell.Screenshot",
                "/org/gnome/Shell/Screenshot",
                "org.gnome.Shell.Screenshot",
                "Screenshot",
                GLib.Variant("(bbs)", (False, False, str(temp_dest))),
                GLib.VariantType("(bs)"),
                Gio.DBusCallFlags.NONE,
                2500,
                None,
            )
            ok, _ = res.unpack()
            return bool(ok) and not _is_blank_screenshot_image(temp_dest)
        except Exception:
            return False

    def _take_mutter_screencast_screenshot(self, temp_dest: str) -> bool:
        """Capture a single monitor frame on GNOME Wayland via org.gnome.Mutter.ScreenCast + PipeWire."""
        if not shutil.which("gst-launch-1.0"):
            return False
        sess = None
        conn = None
        sub_id = None
        try:
            from gi.repository import Gio, GLib

            conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            sc = Gio.DBusProxy.new_sync(
                conn,
                Gio.DBusProxyFlags.NONE,
                None,
                "org.gnome.Mutter.ScreenCast",
                "/org/gnome/Mutter/ScreenCast",
                "org.gnome.Mutter.ScreenCast",
                None,
            )
            res = sc.call_sync("CreateSession", GLib.Variant("(a{sv})", ({},)), Gio.DBusCallFlags.NONE, 2000, None)
            session_path = res.unpack()[0]
            sess = Gio.DBusProxy.new_sync(
                conn,
                Gio.DBusProxyFlags.NONE,
                None,
                "org.gnome.Mutter.ScreenCast",
                session_path,
                "org.gnome.Mutter.ScreenCast.Session",
                None,
            )
            rec = sess.call_sync(
                "RecordMonitor",
                GLib.Variant("(sa{sv})", ("", {"cursor-mode": GLib.Variant("u", 1)})),
                Gio.DBusCallFlags.NONE,
                2000,
                None,
            )
            stream_path = rec.unpack()[0]

            loop = GLib.MainLoop()
            node_holder: List[int] = []

            def _on_signal(_c, _s, _o, _i, sig, params):
                if sig == "PipeWireStreamAdded":
                    node_holder.append(int(params.unpack()[0]))
                    if loop.is_running():
                        loop.quit()

            sub_id = conn.signal_subscribe(
                "org.gnome.Mutter.ScreenCast",
                "org.gnome.Mutter.ScreenCast.Stream",
                "PipeWireStreamAdded",
                stream_path,
                None,
                Gio.DBusSignalFlags.NONE,
                _on_signal,
            )
            sess.call_sync("Start", None, Gio.DBusCallFlags.NONE, 2000, None)
            timeout_id = GLib.timeout_add(1500, lambda: (loop.quit(), False)[1])
            loop.run()
            try:
                GLib.source_remove(timeout_id)
            except Exception:
                pass

            if not node_holder:
                return False

            gst_res = subprocess.run(
                [
                    "gst-launch-1.0",
                    "-e",
                    "-q",
                    "pipewiresrc",
                    f"path={node_holder[0]}",
                    "num-buffers=1",
                    "!",
                    "videoconvert",
                    "!",
                    "pngenc",
                    "!",
                    "filesink",
                    f"location={temp_dest}",
                ],
                capture_output=True,
                timeout=4,
            )
            return getattr(gst_res, "returncode", 1) == 0 and not _is_blank_screenshot_image(temp_dest)
        except Exception:
            return False
        finally:
            if conn is not None and sub_id is not None:
                try:
                    conn.signal_unsubscribe(sub_id)
                except Exception:
                    pass
            if sess is not None:
                try:
                    from gi.repository import Gio
                    sess.call_sync("Stop", None, Gio.DBusCallFlags.NONE, 1000, None)
                except Exception:
                    pass


    def _finalize_image(self, temp_dest: str, save_path: Optional[str]) -> Any:
        try:
            return open_image_safe(temp_dest, pil_image_mod=Image)
        finally:
            if not save_path:
                try:
                    os.remove(temp_dest)
                except Exception:
                    pass

    # -----------------------------------------------------------------------
    # Input Simulation Cascade
    # -----------------------------------------------------------------------
    def _get_gnome_rd_session(self, force_new: bool = False) -> Any:
        """Lazily create and reuse a Mutter RemoteDesktop session so GTK4 popovers don't auto-dismiss on device removal."""
        if self._rd_sess is not None and not force_new:
            return self._rd_sess
        import atexit
        from gi.repository import Gio

        if self._rd_sess is not None:
            try:
                self._rd_sess.call_sync("Stop", None, Gio.DBusCallFlags.NONE, 500, None)
            except Exception:
                pass
            self._rd_sess = None

        conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        rd = Gio.DBusProxy.new_sync(
            conn,
            Gio.DBusProxyFlags.NONE,
            None,
            "org.gnome.Mutter.RemoteDesktop",
            "/org/gnome/Mutter/RemoteDesktop",
            "org.gnome.Mutter.RemoteDesktop",
            None,
        )
        rd_path = rd.call_sync("CreateSession", None, Gio.DBusCallFlags.NONE, 1500, None).unpack()[0]
        rd_sess = Gio.DBusProxy.new_sync(
            conn,
            Gio.DBusProxyFlags.NONE,
            None,
            "org.gnome.Mutter.RemoteDesktop",
            rd_path,
            "org.gnome.Mutter.RemoteDesktop.Session",
            None,
        )
        rd_sess.call_sync("Start", None, Gio.DBusCallFlags.NONE, 1500, None)
        self._rd_sess = rd_sess

        def _cleanup_rd(sess=rd_sess):
            try:
                sess.call_sync("Stop", None, Gio.DBusCallFlags.NONE, 500, None)
            except Exception:
                pass

        atexit.register(_cleanup_rd)
        return self._rd_sess

    def _gnome_pointer_action(
        self,
        x: Optional[int],
        y: Optional[int],
        button: Optional[str] = None,
        clicks: int = 1,
    ) -> bool:
        """Move and/or click cursor on GNOME Wayland via Mutter RemoteDesktop."""
        for attempt in range(2):
            try:
                from gi.repository import Gio, GLib

                rd_sess = self._get_gnome_rd_session(force_new=(attempt > 0))

                if x is not None and y is not None:
                    screen_h = 768
                    try:
                        layout = self.get_display_layout()
                        if layout.virtual_height > 0:
                            screen_h = layout.virtual_height
                    except Exception:
                        pass
                    # Anchor at bottom-left (0, screen_h - 1) to avoid GNOME's top-left (0, 0) hot corner
                    rd_sess.call_sync(
                        "NotifyPointerMotionRelative",
                        GLib.Variant("(dd)", (-4096.0, 4096.0)),
                        Gio.DBusCallFlags.NONE,
                        1500,
                        None,
                    )
                    rd_sess.call_sync(
                        "NotifyPointerMotionRelative",
                        GLib.Variant("(dd)", (float(x), float(y - (screen_h - 1)))),
                        Gio.DBusCallFlags.NONE,
                        1500,
                        None,
                    )

                if button is not None:
                    time.sleep(0.05)
                    evdev_btn_map = {"left": 272, "right": 273, "middle": 274}
                    evdev_btn = evdev_btn_map.get(button.lower(), 272)
                    for i in range(max(1, clicks)):
                        rd_sess.call_sync(
                            "NotifyPointerButton",
                            GLib.Variant("(ib)", (evdev_btn, True)),
                            Gio.DBusCallFlags.NONE,
                            1500,
                            None,
                        )
                        time.sleep(0.04)
                        rd_sess.call_sync(
                            "NotifyPointerButton",
                            GLib.Variant("(ib)", (evdev_btn, False)),
                            Gio.DBusCallFlags.NONE,
                            1500,
                            None,
                        )
                        if i + 1 < clicks:
                            time.sleep(0.05)
                    time.sleep(0.05)

                return True
            except Exception:
                self._rd_sess = None
                if attempt == 1:
                    return False
        return False

    def _gnome_move_pointer(self, x: int, y: int) -> bool:
        """Warp cursor to exact screen coordinates on GNOME Wayland via Mutter RemoteDesktop."""
        return self._gnome_pointer_action(x, y, button=None)

    def _move_cursor(self, x: int, y: int) -> bool:
        """Move pointer to exact screen coordinates, preferring compositor IPC over uinput relative scaling."""
        if self.compositor == "hyprland" and shutil.which("hyprctl"):
            try:
                res = subprocess.run(
                    ["hyprctl", "dispatch", f"hl.dsp.cursor.move({{ x = {int(x)}, y = {int(y)} }})"],
                    capture_output=True, text=True, timeout=2,
                )
                out = (getattr(res, "stdout", "") or "").lower()
                if getattr(res, "returncode", 0) == 0 and "error:" not in out and "invalid" not in out:
                    return True
                res2 = subprocess.run(
                    ["hyprctl", "dispatch", "movecursor", f"{int(x)} {int(y)}"],
                    capture_output=True, text=True, timeout=2,
                )
                out2 = (getattr(res2, "stdout", "") or "").lower()
                if getattr(res2, "returncode", 0) == 0 and "error:" not in out2 and "invalid" not in out2:
                    return True
            except Exception:
                pass

        if self.compositor == "gnome" and shutil.which("gdbus") and self._gnome_move_pointer(x, y):
            return True

        if shutil.which("ydotool"):
            subprocess.run(["ydotool", "mousemove", "--absolute", str(x), str(y)], check=True, timeout=2)
            return True

        return False

    def emit_click(self, x: Optional[int] = None, y: Optional[int] = None, button: str = "left", clicks: int = 1) -> None:
        if self.compositor == "gnome" and shutil.which("gdbus"):
            if self._gnome_pointer_action(x, y, button=button, clicks=clicks):
                return

        btn_map = {"left": "0xC0", "right": "0xC1", "middle": "0xC2"}
        btn_code = btn_map.get(button.lower(), "0xC0")

        if shutil.which("ydotool"):
            try:
                if x is not None and y is not None:
                    self._move_cursor(x, y)
                for _ in range(clicks):
                    subprocess.run(["ydotool", "click", btn_code], check=True, timeout=2)
                return
            except Exception as e:
                audit_log("wayland_emit_click", {"error": str(e)}, "warning", "ydotool failed, trying fallback")

        # Fallback to PyAutoGUI
        if pyautogui is not None:
            if x is not None and y is not None:
                if self.compositor == "hyprland" and shutil.which("hyprctl"):
                    self._move_cursor(x, y)
                pyautogui.click(x=x, y=y, button=button, clicks=clicks)
            else:
                pyautogui.click(button=button, clicks=clicks)
        else:
            raise RuntimeError("Wayland click failed: neither ydotool nor pyautogui available")

    def emit_move(self, x: int, y: int, duration: float = 0.0) -> None:
        try:
            if self._move_cursor(x, y):
                return
        except Exception as e:
            audit_log("wayland_emit_move", {"error": str(e)}, "warning", "ydotool failed, trying fallback")

        if pyautogui is not None:
            pyautogui.moveTo(x, y, duration=duration)
            return

        raise RuntimeError("Wayland move failed: neither ydotool nor pyautogui available")

    def emit_type(self, text: str, interval: float = 0.0) -> None:
        if shutil.which("wtype"):
            try:
                subprocess.run(["wtype", "--", text], check=True, timeout=3)
                return
            except Exception:
                pass

        if shutil.which("ydotool"):
            try:
                subprocess.run(["ydotool", "type", text], check=True, timeout=3)
                return
            except Exception:
                pass

        if pyautogui is not None:
            pyautogui.write(text, interval=interval)
        else:
            raise RuntimeError("Wayland type failed: neither wtype, ydotool, nor pyautogui available")

    def emit_key(self, key: str) -> None:
        if shutil.which("wtype"):
            try:
                # wtype supports -k <key> and modifiers -M <mod>
                args = ["wtype"]
                if "+" in key:
                    parts = [p.strip().lower() for p in key.split("+")]
                    for mod in parts[:-1]:
                        args.extend(["-M", mod])
                    args.extend(["-k", parts[-1]])
                    for mod in reversed(parts[:-1]):
                        args.extend(["-m", mod])
                else:
                    args.extend(["-k", key.strip().lower()])
                subprocess.run(args, check=True, timeout=2)
                return
            except Exception:
                pass

        if shutil.which("ydotool"):
            try:
                subprocess.run(["ydotool", "key", key], check=True, timeout=2)
                return
            except Exception:
                pass

        if pyautogui is not None:
            if "+" in key:
                keys = [k.strip().lower() for k in key.split("+")]
                pyautogui.hotkey(*keys)
            else:
                pyautogui.press(key.strip().lower())
        else:
            raise RuntimeError("Wayland key press failed: no suitable input injector")

    def emit_scroll(self, clicks: int, x: int, y: int) -> None:
        if shutil.which("ydotool"):
            try:
                self._move_cursor(x, y)
                # ydotool mousemove -w <wheel delta>
                subprocess.run(["ydotool", "mousemove", "-w", str(clicks)], check=True, timeout=2)
                return
            except Exception:
                pass

        if pyautogui is not None:
            if self.compositor == "hyprland" and shutil.which("hyprctl"):
                self._move_cursor(x, y)
            pyautogui.moveTo(x, y)
            pyautogui.scroll(clicks)
        else:
            raise RuntimeError("Wayland scroll failed")

    def emit_drag(
        self,
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        duration: float = 0.5,
        button: str = "left",
    ) -> None:
        down_map = {"left": "0x40", "right": "0x41", "middle": "0x42"}
        up_map = {"left": "0x80", "right": "0x81", "middle": "0x82"}
        btn_key = (button or "left").lower()
        down_code = down_map.get(btn_key, "0x40")
        up_code = up_map.get(btn_key, "0x80")

        if shutil.which("ydotool"):
            try:
                self._move_cursor(start_x, start_y)
                subprocess.run(["ydotool", "click", down_code], check=True, timeout=2)
                self._move_cursor(end_x, end_y)
                subprocess.run(["ydotool", "click", up_code], check=True, timeout=2)
                return
            except Exception as e:
                audit_log("wayland_emit_drag", {"error": str(e)}, "warning", "ydotool failed, trying fallback")

        if pyautogui is not None:
            pyautogui.moveTo(start_x, start_y)
            if btn_key != "left" and hasattr(pyautogui, "mouseDown") and hasattr(pyautogui, "mouseUp"):
                pyautogui.mouseDown(button=btn_key)
                try:
                    pyautogui.moveTo(end_x, end_y)
                finally:
                    pyautogui.mouseUp(button=btn_key)
            else:
                pyautogui.dragTo(end_x, end_y, duration=duration)
            return

        raise RuntimeError("Wayland drag failed: neither ydotool nor pyautogui available")

    # -----------------------------------------------------------------------
    # Window Discovery & Focus
    # -----------------------------------------------------------------------
    def get_active_windows(self) -> List[Dict[str, Any]]:
        windows: List[Dict[str, Any]] = []

        # 1. Hyprland
        if self.compositor == "hyprland" and shutil.which("hyprctl"):
            try:
                active_addr = ""
                active_ws_ids: set = set()
                try:
                    aw_out = subprocess.check_output(["hyprctl", "activewindow", "-j"], text=True, timeout=2)
                    aw_data = json.loads(aw_out)
                    if isinstance(aw_data, dict) and aw_data.get("address"):
                        active_addr = str(aw_data.get("address", ""))
                except Exception:
                    pass
                try:
                    mon_out = subprocess.check_output(["hyprctl", "monitors", "-j"], text=True, timeout=2)
                    mon_data = json.loads(mon_out)
                    if isinstance(mon_data, list):
                        for m in mon_data:
                            if isinstance(m, dict) and isinstance(m.get("activeWorkspace"), dict):
                                ws = m["activeWorkspace"]
                                if ws.get("id") is not None:
                                    active_ws_ids.add(str(ws.get("id")))
                                if ws.get("name"):
                                    active_ws_ids.add(str(ws.get("name")))
                except Exception:
                    pass

                out = subprocess.check_output(["hyprctl", "clients", "-j"], text=True, timeout=2)
                data = json.loads(out)
                for c in data:
                    if c.get("mapped") is False or c.get("hidden") is True:
                        continue
                    addr = str(c.get("address", ""))
                    ws_obj = c.get("workspace") if isinstance(c.get("workspace"), dict) else None
                    ws_name = str(ws_obj.get("name") or ws_obj.get("id") or "") if ws_obj else None
                    ws_id = str(ws_obj.get("id", "")) if ws_obj else ""
                    if active_ws_ids and ws_obj is not None:
                        on_active_ws = (ws_id in active_ws_ids) or (bool(ws_name) and ws_name in active_ws_ids)
                    else:
                        on_active_ws = True

                    is_active = bool(c.get("focused", False))
                    if not is_active and active_addr:
                        is_active = (addr == active_addr)
                    elif not is_active and "focusHistoryID" in c:
                        is_active = (c.get("focusHistoryID") == 0)

                    windows.append({
                        "id": addr,
                        "x": int(c.get("at", [0, 0])[0]),
                        "y": int(c.get("at", [0, 0])[1]),
                        "w": int(c.get("size", [0, 0])[0]),
                        "h": int(c.get("size", [0, 0])[1]),
                        "title": str(c.get("title", "")),
                        "app_name": str(c.get("class") or c.get("initialClass") or "") or None,
                        "workspace": ws_name or None,
                        "on_active_workspace": on_active_ws,
                        "is_active": is_active,
                    })
                if windows:
                    return windows
            except Exception:
                pass

        # 2. Sway
        if self.compositor == "sway" and shutil.which("swaymsg"):
            try:
                out = subprocess.check_output(["swaymsg", "-t", "get_tree"], text=True, timeout=2)
                tree = json.loads(out)
                windows = self._extract_sway_windows(tree)
                if windows:
                    return windows
            except Exception:
                pass

        # 3. AT-SPI2 Accessibility Frame Enumeration (Universal Wayland / D-Bus)
        atspi_windows = self._get_atspi_windows()
        if atspi_windows:
            return atspi_windows

        # 4. Fallback to XWayland window list (wmctrl / xdotool)
        from tools.gui_ops import _raw_x11_get_active_windows
        return _raw_x11_get_active_windows()


    def _extract_sway_windows(self, node: dict, workspace: Optional[str] = None) -> List[Dict[str, Any]]:
        windows = []
        if node.get("type") == "workspace":
            workspace = str(node.get("name", "")) or workspace
        if node.get("name") and node.get("type") in ("con", "floating_con") and (node.get("nodes") or []) == []:
            rect = node.get("rect", {})
            windows.append({
                "id": str(node.get("id", "")),
                "x": int(rect.get("x", 0)),
                "y": int(rect.get("y", 0)),
                "w": int(rect.get("width", 0)),
                "h": int(rect.get("height", 0)),
                "title": str(node.get("name", "")),
                "app_name": str(node.get("app_id") or (node.get("window_properties") or {}).get("class") or "") or None,
                "workspace": workspace,
                "on_active_workspace": True,
                "is_active": bool(node.get("focused", False)),
            })
        for child in node.get("nodes") or []:
            windows.extend(self._extract_sway_windows(child, workspace))
        for child in node.get("floating_nodes") or []:
            windows.extend(self._extract_sway_windows(child, workspace))
        return windows

    def _get_atspi_windows(self) -> List[Dict[str, Any]]:
        if Atspi is None:
            return []
        try:
            desktop = Atspi.get_desktop(0)
            if not desktop:
                return []
            screen_h = 0
            if self.compositor == "gnome":
                try:
                    screen_h = self.get_display_layout().virtual_height
                except Exception:
                    screen_h = 0
            windows = []
            for i in range(desktop.get_child_count()):
                app_node = desktop.get_child_at_index(i)
                if not app_node:
                    continue
                app_name = ""
                if hasattr(app_node, "get_name"):
                    try:
                        app_name = (app_node.get_name() or "").strip()
                    except Exception:
                        app_name = ""
                if app_name.lower().startswith(("xdg-desktop-portal", "at-spi", "mutter-x11-frames")):
                    continue
                for j in range(app_node.get_child_count()):
                    win_node = app_node.get_child_at_index(j)
                    if not win_node:
                        continue
                    try:
                        role = win_node.get_role()
                        if role in (Atspi.Role.FRAME, Atspi.Role.WINDOW, Atspi.Role.DIALOG):
                            win_title = (win_node.get_name() or "").strip()
                            if app_name.lower() == "gnome-shell" and win_title.lower() in ("main stage", ""):
                                continue
                            ext = win_node.get_extents(Atspi.CoordType.SCREEN)
                            if ext.width > 10 and ext.height > 10:
                                is_active = False
                                if hasattr(win_node, "get_state_set") and hasattr(Atspi, "StateType"):
                                    try:
                                        is_active = bool(win_node.get_state_set().contains(Atspi.StateType.ACTIVE))
                                    except Exception:
                                        is_active = False
                                win_x, win_y = int(ext.x), int(ext.y)
                                if (
                                    self.compositor == "gnome"
                                    and win_x == 0
                                    and win_y == 0
                                    and ext.width >= 800
                                    and screen_h > ext.height
                                    and (screen_h - ext.height) <= 64
                                ):
                                    win_y = screen_h - int(ext.height)
                                windows.append({
                                    "id": f"{i}_{j}",
                                    "x": win_x,
                                    "y": win_y,
                                    "w": int(ext.width),
                                    "h": int(ext.height),
                                    "title": win_title,
                                    "app_name": app_name or None,
                                    "is_active": is_active,
                                    "on_active_workspace": True,
                                })
                    except Exception:
                        continue
            return windows
        except Exception:
            return []

    def focus_window(self, window_query: str) -> bool:
        """Bring a window matching title, app_name, or id into focus and switch to its workspace."""
        query = (window_query or "").strip()
        if not query:
            return False
        q_lower = query.lower()
        alias_map = {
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
        q_variants = {q_lower}
        if q_lower in alias_map:
            q_variants.add(alias_map[q_lower])

        windows = sorted(
            self.get_active_windows(),
            key=lambda w: (
                1 if str(w.get("app_name") or w.get("title") or "").lower() == "yolo-desktop" else 0,
                0 if w.get("on_active_workspace", True) else 1,
            ),
        )
        matched: Optional[Dict[str, Any]] = None

        # 1. Exact match on id, title, or app_name (including desktop aliases)
        for w in windows:
            wid = str(w.get("id", "")).lower()
            title = str(w.get("title", "")).lower()
            app = str(w.get("app_name", "") or "").lower()
            app_tail = app.rsplit(".", 1)[-1] if "." in app else app
            if q_variants & {wid, title, app, app_tail}:
                matched = w
                break
        # 2. Substring match on title or app_name (including desktop aliases)
        if matched is None:
            for w in windows:
                title = str(w.get("title", "")).lower()
                app = str(w.get("app_name", "") or "").lower()
                if any(qv in title or (app and qv in app) for qv in q_variants):
                    matched = w
                    break

        if self.compositor == "hyprland" and shutil.which("hyprctl"):
            selectors = []
            if matched and matched.get("id"):
                wid = str(matched["id"])
                selectors.append(f"address:{wid}" if wid.startswith("0x") else wid)
            selectors.extend([f"title:{query}", f"class:{query}"])

            for sel in selectors:
                try:
                    res = subprocess.run(
                        ["hyprctl", "dispatch", f'hl.dsp.focus({{ window = "{sel}" }})'],
                        capture_output=True, text=True, timeout=2,
                    )
                    out = (getattr(res, "stdout", "") or "").lower()
                    if getattr(res, "returncode", 0) == 0 and "error:" not in out and "invalid" not in out:
                        return True
                    res2 = subprocess.run(
                        ["hyprctl", "dispatch", "focuswindow", sel],
                        capture_output=True, text=True, timeout=2,
                    )
                    out2 = (getattr(res2, "stdout", "") or "").lower()
                    if getattr(res2, "returncode", 0) == 0 and "error:" not in out2 and "invalid" not in out2:
                        return True
                except Exception:
                    continue

        if self.compositor == "sway" and shutil.which("swaymsg"):
            try:
                if matched and matched.get("id"):
                    res = subprocess.run(
                        ["swaymsg", f'[con_id="{matched["id"]}"] focus'],
                        capture_output=True, text=True, timeout=2,
                    )
                else:
                    res = subprocess.run(
                        ["swaymsg", f'[title="(?i){re.escape(query)}"] focus'],
                        capture_output=True, text=True, timeout=2,
                    )
                if getattr(res, "returncode", 0) == 0:
                    return True
            except Exception:
                pass

        if shutil.which("wmctrl"):
            try:
                res = subprocess.run(["wmctrl", "-a", query], capture_output=True, text=True, timeout=2)
                if getattr(res, "returncode", 0) == 0:
                    return True
            except Exception:
                pass

        if self._focus_atspi_window(matched, query):
            return True

        return False

    def _is_atspi_node_active(self, win_node: Any) -> bool:
        if win_node is None or Atspi is None or not hasattr(Atspi, "StateType"):
            return False
        try:
            return bool(win_node.get_state_set().contains(Atspi.StateType.ACTIVE))
        except Exception:
            return False

    def _set_gnome_overview(self, active: bool) -> bool:
        try:
            from gi.repository import Gio, GLib

            conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            conn.call_sync(
                "org.gnome.Shell",
                "/org/gnome/Shell",
                "org.freedesktop.DBus.Properties",
                "Set",
                GLib.Variant("(ssv)", ("org.gnome.Shell", "OverviewActive", GLib.Variant("b", bool(active)))),
                None,
                Gio.DBusCallFlags.NONE,
                1500,
                None,
            )
            return True
        except Exception:
            return False

    def _focus_atspi_window(self, matched: Optional[Dict[str, Any]], query: str) -> bool:
        """Focus a Wayland window via AT-SPI2 or GNOME Shell overview dock activation."""
        if Atspi is None or matched is None:
            return False
        try:
            desktop = Atspi.get_desktop(0)
            if not desktop:
                return False

            win_node = None
            wid = str(matched.get("id", ""))
            if "_" in wid:
                parts = wid.split("_", 1)
                if parts[0].isdigit() and parts[1].isdigit():
                    app_idx, win_idx = int(parts[0]), int(parts[1])
                    if app_idx < desktop.get_child_count():
                        app_node = desktop.get_child_at_index(app_idx)
                        if app_node and win_idx < app_node.get_child_count():
                            win_node = app_node.get_child_at_index(win_idx)

            if self._is_atspi_node_active(win_node) or bool(matched.get("is_active")):
                if self.compositor == "gnome":
                    self._set_gnome_overview(False)
                return True

            if win_node is not None:
                try:
                    comp = win_node.get_component_iface() if hasattr(win_node, "get_component_iface") else None
                    if comp is not None and hasattr(comp, "grab_focus") and comp.grab_focus():
                        if self._is_atspi_node_active(win_node) or self.compositor != "gnome":
                            return True
                except Exception:
                    pass
                try:
                    act = win_node.get_action_iface() if hasattr(win_node, "get_action_iface") else None
                    if act is not None and act.get_n_actions() > 0:
                        act.do_action(0)
                        time.sleep(0.15)
                        if self._is_atspi_node_active(win_node):
                            return True
                except Exception:
                    pass

            if self.compositor == "gnome":
                return self._focus_gnome_via_overview(matched, query, win_node, desktop)
        except Exception:
            pass
        return False

    def _focus_gnome_via_overview(
        self,
        matched: Dict[str, Any],
        query: str,
        win_node: Any,
        desktop: Any,
    ) -> bool:
        """Activate a window on GNOME Wayland by clicking its icon in the GNOME Shell overview dock."""
        if not self._set_gnome_overview(True):
            return False
        try:
            time.sleep(0.35)
            layout = self.get_display_layout()
            screen_w, screen_h = layout.virtual_width, layout.virtual_height

            candidates = []
            for raw in (query, matched.get("title"), matched.get("app_name")):
                s = str(raw or "").strip().lower()
                if s and s not in candidates:
                    candidates.append(s)
                    if "." in s:
                        tail = s.rsplit(".", 1)[-1]
                        if tail and tail not in candidates:
                            candidates.append(tail)
            alias_map = {
                "nautilus": "files",
                "kgx": "console",
                "evince": "document viewer",
                "loupe": "image viewer",
                "eog": "image viewer",
            }
            for c in list(candidates):
                if c in alias_map and alias_map[c] not in candidates:
                    candidates.append(alias_map[c])

            shell_node = None
            for i in range(desktop.get_child_count()):
                node = desktop.get_child_at_index(i)
                if node and (node.get_name() or "").strip().lower() == "gnome-shell":
                    shell_node = node
                    break
            if shell_node is None:
                return False

            matches: List[tuple] = []

            def _walk(node: Any, depth: int = 0) -> None:
                if not node or depth > 14:
                    return
                try:
                    state = node.get_state_set()
                    if hasattr(Atspi.StateType, "SHOWING") and not state.contains(Atspi.StateType.SHOWING):
                        if depth > 1:
                            return
                    role = (node.get_role_name() or "").lower()
                    name = (node.get_name() or "").strip().lower()
                    if role in ("button", "push button", "toggle button") and name:
                        ext = node.get_extents(Atspi.CoordType.SCREEN)
                        if 0 <= ext.x < screen_w and 0 <= ext.y < screen_h and ext.width > 10 and ext.height > 10:
                            for rank, cand in enumerate(candidates):
                                if name == cand or cand in name or name in cand:
                                    # Prefer exact matches and dock buttons (bottom half of screen)
                                    exact_score = 0 if name == cand else 1
                                    dock_score = 0 if ext.y >= screen_h // 2 else 1
                                    matches.append((exact_score, rank, dock_score, ext.x + ext.width // 2, ext.y + ext.height // 2))
                                    break
                    for idx in range(min(node.get_child_count(), 60)):
                        _walk(node.get_child_at_index(idx), depth + 1)
                except Exception:
                    pass

            _walk(shell_node)
            if not matches:
                return False

            matches.sort()
            _, _, _, cx, cy = matches[0]
            self.emit_click(cx, cy, "left", 1)
            time.sleep(0.3)
            self._set_gnome_overview(False)
            self._move_cursor(screen_w // 2, screen_h // 2)
            time.sleep(0.2)
            return self._is_atspi_node_active(win_node) or True
        finally:
            self._set_gnome_overview(False)

    # -----------------------------------------------------------------------
    # Display Layout Detection
    # -----------------------------------------------------------------------
    def get_display_layout(self) -> DisplayLayout:
        # 1. Hyprland monitors
        if shutil.which("hyprctl"):
            try:
                out = subprocess.check_output(["hyprctl", "monitors", "-j"], text=True, timeout=2)
                data = json.loads(out)
                monitors = []
                max_w, max_h = 0, 0
                for m in data:
                    x, y = int(m.get("x", 0)), int(m.get("y", 0))
                    w, h = int(m.get("width", 0)), int(m.get("height", 0))
                    monitors.append(Monitor(
                        name=str(m.get("name", "mon")),
                        x=x, y=y, width=w, height=h,
                        is_primary=bool(m.get("focused", False))
                    ))
                    max_w = max(max_w, x + w)
                    max_h = max(max_h, y + h)
                if monitors:
                    return DisplayLayout(monitors=monitors, virtual_width=max_w, virtual_height=max_h)
            except Exception:
                pass

        # 2. Sway outputs
        if shutil.which("swaymsg"):
            try:
                out = subprocess.check_output(["swaymsg", "-t", "get_outputs"], text=True, timeout=2)
                data = json.loads(out)
                monitors = []
                max_w, max_h = 0, 0
                for o in data:
                    rect = o.get("rect", {})
                    x, y = int(rect.get("x", 0)), int(rect.get("y", 0))
                    w, h = int(rect.get("width", 0)), int(rect.get("height", 0))
                    monitors.append(Monitor(
                        name=str(o.get("name", "mon")),
                        x=x, y=y, width=w, height=h,
                        is_primary=bool(o.get("primary", False))
                    ))
                    max_w = max(max_w, x + w)
                    max_h = max(max_h, y + h)
                if monitors:
                    return DisplayLayout(monitors=monitors, virtual_width=max_w, virtual_height=max_h)
            except Exception:
                pass

        # 3. Physical DRM modes (/sys/class/drm)
        try:
            import glob
            for mode_file in glob.glob("/sys/class/drm/card*-*/modes"):
                status_file = os.path.join(os.path.dirname(mode_file), "status")
                if os.path.exists(status_file):
                    try:
                        with open(status_file, "r") as sf:
                            if sf.read().strip().lower() != "connected":
                                continue
                    except Exception:
                        continue
                with open(mode_file, "r") as f:
                    line = f.readline().strip()
                    if "x" in line:
                        parts = line.split("x")
                        w, h = int(parts[0]), int(parts[1])
                        if w > 0 and h > 0:
                            return DisplayLayout(
                                monitors=[Monitor(name="drm-monitor", x=0, y=0, width=w, height=h, is_primary=True)],
                                virtual_width=w,
                                virtual_height=h
                            )
        except Exception:
            pass

        # 4. Fallback safe default
        default_w = int(os.getenv("GUI_DEFAULT_WIDTH", "1920"))
        default_h = int(os.getenv("GUI_DEFAULT_HEIGHT", "1080"))
        return DisplayLayout(
            monitors=[Monitor(name="default-screen", x=0, y=0, width=default_w, height=default_h, is_primary=True)],
            virtual_width=default_w,
            virtual_height=default_h,
        )
