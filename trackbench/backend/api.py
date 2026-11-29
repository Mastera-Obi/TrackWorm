"""Loopback HTTP transport for a desktop map client."""

from dataclasses import fields
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
from threading import Lock
from uuid import uuid4

from .. import VERSION
from .pipeline import MODES
from .scene import SceneSettings


MAX_BODY = 128 * 1024
BUILD_FIELDS = {
    "mode", "name", "track_id", "bounds", "start", "end", "start_match", "end_match",
    "scene_padding", "network_padding", "terrain", "road_scope", "settings", "formats",
    "polygon", "waypoints", "route_mode",
}
PLAN_FIELDS = {"start", "end", "bounds", "roundtrip", "scene_padding", "network_padding",
               "start_match", "end_match", "polygon", "waypoints", "route_mode"}
SETTING_FIELDS = {field.name for field in fields(SceneSettings)}


def check_fields(value, allowed, required=()):
    if not isinstance(value, dict) or value.keys() - allowed or set(required) - value.keys():
        raise ValueError("请求字段无效。")
    return value


def make_service(backend, output_directory, port=8765):
    output = Path(output_directory).resolve()
    jobs = Lock()

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def send_json(self, status, value):
            data = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def allowed(self):
            port = self.server.server_port
            hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
            if port == 80:
                hosts.update(("127.0.0.1", "localhost"))
            origin = self.headers.get("Origin")
            return (self.headers.get("Host") in hosts
                    and (origin is None or origin in {"http://" + host for host in hosts})
                    and self.headers.get("Sec-Fetch-Site") != "cross-site")

        def do_GET(self):
            if not self.allowed():
                self.send_json(403, {"error": "服务仅供本机使用。"})
            elif self.path in ("/", "/health"):
                self.send_json(200, {"service": "trackbench-core", "product": "TrackWorm", "version": VERSION,
                                     "api": 1, "modes": MODES})
            else:
                self.send_json(404, {"error": "接口不存在。"})

        def body(self):
            if self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding"):
                raise ValueError("请求须为 application/json。")
            lengths = self.headers.get_all("Content-Length", ())
            if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit():
                raise ValueError("请求的长度无效。")
            length = int(lengths[0])
            if not 0 < length <= MAX_BODY:
                raise ValueError("请求的长度无效。")
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ValueError("请求提前结束。")
            try:
                value = json.loads(raw.decode("utf-8"))
            except (UnicodeError, ValueError) as error:
                raise ValueError("请求须使用 UTF-8 JSON。") from error
            if not isinstance(value, dict):
                raise ValueError("请求的 JSON 须为对象。")
            return value

        def handle_request(self, value):
            if self.path == "/api/search":
                return backend.search(**check_fields(value, {"query", "bounds", "limit"}, ("query",)))
            if self.path == "/api/route":
                check_fields(value, PLAN_FIELDS, ("start", "end"))
                if type(value.get("roundtrip", False)) is not bool:
                    raise ValueError("往返选项须为布尔值。")
                _, routes, bounds, preview = backend.plan(**value)
                return {"map": preview, "bounds": bounds.as_tuple(),
                        "lengths_m": [route.length_m for route in routes]}
            check_fields(value, BUILD_FIELDS, ("mode",))
            if "settings" in value:
                value["settings"] = SceneSettings(**check_fields(value["settings"], SETTING_FIELDS))
            if value.get("track_id") is not None and not isinstance(value["track_id"], str):
                raise ValueError("赛道 ID 须为文字。")
            if "formats" in value and not isinstance(value["formats"], (str, list)):
                raise ValueError("导出格式须为文字或清单。")
            job = uuid4().hex
            report = backend.build(output_dir=output / job, **value)
            return {"job": job, **report}

        def do_POST(self):
            if not self.allowed():
                self.send_json(403, {"error": "服务仅供本机使用。"})
                return
            if self.path not in ("/api/search", "/api/route", "/api/build"):
                self.send_json(404, {"error": "接口不存在。"})
                return
            try:
                args = self.body()
                with jobs:
                    result = self.handle_request(args)
            except (BrokenPipeError, ConnectionResetError, socket.timeout):
                return
            except (OSError, ValueError, TypeError) as error:
                self.send_json(400, {"error": str(error)})
                return
            self.send_json(200, result)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
