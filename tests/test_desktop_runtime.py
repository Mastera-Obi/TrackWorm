import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from trackbench.studio import desktop, project_api


class MacFolderPickerTests(unittest.TestCase):
    @patch.object(sys, "platform", "darwin")
    @patch.object(project_api.subprocess, "run")
    def test_ac_picker_preserves_path_and_handles_cancel(self, run):
        run.return_value.returncode = 0
        run.return_value.stdout = "/Volumes/游戏 库/assettocorsa/\n"
        self.assertEqual(project_api._pick_root(), "/Volumes/游戏 库/assettocorsa/")
        self.assertEqual(run.call_args.args[0][0], "/usr/bin/osascript")
        run.return_value.stdout = "\n"
        self.assertEqual(project_api._pick_root(), "")
        run.return_value.returncode = 1
        with self.assertRaisesRegex(ValueError, "输入游戏目录"):
            project_api._pick_root()


@unittest.skipUnless(sys.platform == "win32", "Windows desktop window selection")
class DesktopRuntimeTests(unittest.TestCase):
    def test_host_launch_error_uses_browser_and_releases_profile(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            native = folder / "windows" / "studio-host" / "StudioHost.exe"
            native.parent.mkdir(parents=True)
            native.touch()
            started = []

            def start(arguments):
                started.append(arguments)
                if arguments[0] == str(native):
                    raise OSError("Framework unavailable")
                return type("Completed", (), {"returncode": 0})()

            with patch.object(sys, "_MEIPASS", temp, create=True), patch.object(
                desktop, "_windows_browsers", return_value=[folder / "msedge.exe"]
            ), patch.object(desktop.subprocess, "run", side_effect=start):
                desktop._desktop_window("http://127.0.0.1:8123/", folder)
            self.assertEqual([Path(row[0]).name for row in started], ["StudioHost.exe", "msedge.exe"])
            self.assertIn("--app=http://127.0.0.1:8123/", started[1])
            self.assertFalse(list(folder.glob("window-*")))

    def test_retry_rechecks_engine_and_cancel_ends_cleanly(self):
        import ctypes

        with TemporaryDirectory() as temp, patch.object(sys, "_MEIPASS", temp, create=True), patch.object(
            desktop, "_windows_browsers", side_effect=[[], [Path(temp) / "chrome.exe"], []]
        ), patch.object(desktop, "_run_window", return_value=True), patch.object(
            ctypes.windll.user32, "MessageBoxW", side_effect=[4, 2]
        ) as dialog:
            desktop._desktop_window("http://127.0.0.1:8123/", Path(temp))
            with self.assertRaisesRegex(RuntimeError, "未能打开"):
                desktop._desktop_window("http://127.0.0.1:8123/", Path(temp))
            self.assertEqual(dialog.call_count, 2)

    def test_nonstandard_registered_browser_requires_a_real_matching_executable(self):
        import winreg

        with TemporaryDirectory() as temp:
            browser = Path(temp) / "custom" / "chrome.exe"
            browser.parent.mkdir()
            browser.touch()
            with patch.dict(os.environ, {"LOCALAPPDATA": temp, "ProgramFiles": temp, "ProgramFiles(x86)": temp}), patch.object(
                winreg, "OpenKey"
            ), patch.object(winreg, "QueryValueEx", return_value=(f'"{browser}"', winreg.REG_SZ)):
                self.assertEqual(list(desktop._windows_browsers()), [browser])
