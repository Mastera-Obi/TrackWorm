"""Host the desktop studio in a dedicated system WebView window."""

import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Thread
from urllib.parse import quote
from urllib.request import Request, urlopen

from .. import VERSION
from .server import make_studio


def _documents():
    if sys.platform == "win32":
        import ctypes
        path = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, path) == 0:
            return Path(path.value)
    return Path.home() / "Documents"


def _desktop_window(url, data_dir):
    if sys.platform == "win32":
        frozen = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
        host = frozen / "windows/studio-host/StudioHost.exe"
        if host.is_file():
            result = subprocess.run([str(host), url, str(data_dir / "WebView"), VERSION])
            if result.returncode == 0:
                return
        # Source checkouts and Windows systems without a usable embedded runtime
        # can also present the same studio as a standalone Edge/Chrome app window.
        for root in (os.getenv("ProgramFiles(x86)"), os.getenv("ProgramFiles"), os.getenv("LOCALAPPDATA")):
            if not root:
                continue
            for exe in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe"):
                browser = Path(root) / exe
                if browser.is_file():
                    import tempfile
                    with tempfile.TemporaryDirectory(dir=data_dir, prefix="window-", ignore_cleanup_errors=True) as profile:
                        run = subprocess.run([str(browser), "--app=" + url, "--user-data-dir=" + profile,
                                              "--no-first-run", "--no-default-browser-check",
                                              "--disk-cache-size=67108864"])
                        if run.returncode == 0:
                            return
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, "请安装 Microsoft Edge WebView2、Edge 或 Chrome 后重试。",
                                        "赛道工作台", 0x10)
        raise RuntimeError("未找到可用的桌面网页运行时。")
    import webbrowser
    webbrowser.open(url)
    print("地图工作台 " + url + "  ·  Ctrl+C 关闭", flush=True)
    from threading import Event
    Event().wait()


def run(route_path=None, serve_only=False):
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".local/share"))) / "TrackWorkbench"
    data_dir = Path(os.environ.get("TRACKWORKBENCH_STUDIO_DATA", base))
    outputs = Path(os.environ.get("TRACKWORKBENCH_OUTPUT", _documents() / "TrackWorkbench" / "Projects"))
    data_dir.mkdir(parents=True, exist_ok=True)
    with make_studio(data_dir / "cache", outputs) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .1}, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/"
            if route_path:
                path = Path(route_path)
                request = Request(url + "api/import?name=" + quote(path.name), data=path.read_bytes(),
                                  headers={"Content-Type": "application/octet-stream"}, method="POST")
                with urlopen(request, timeout=60) as response:
                    result = json.load(response)
                if result.get("id"):
                    url += "?job=" + quote(result["id"])
            if serve_only:
                print(url, flush=True)
                thread.join()
            else:
                _desktop_window(url, data_dir)
        except KeyboardInterrupt:
            pass
        finally:
            server.shutdown()
            thread.join()
