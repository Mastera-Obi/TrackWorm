from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from test_studio_projects import complete, studio_at
from trackbench.studio.ai_connection import Connection


@contextmanager
def provider():
    state = {"requests": [], "reply": "OK", "status": 200}

    class Respond(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            state["requests"].append(
                (
                    self.path,
                    self.headers.get("Authorization"),
                    json.loads(self.rfile.read(int(self.headers["Content-Length"]))),
                )
            )
            self.send_response(state["status"])
            self.end_headers()
            result = json.dumps({"choices": [{"message": {"content": state["reply"]}}]})
            self.wfile.write(result.encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Respond) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", state
        finally:
            server.shutdown()
            worker.join()


AREA = {
    "mode": "area",
    "name": "梧桐山",
    "bounds": [22.5687, 114.1888, 22.5711, 114.1913],
    "terrain": True,
    "settings": {"guardrails": True},
    "formats": ["project", "ac"],
}


class AssistantTests(unittest.TestCase):
    def test_preferences_code_validation_and_private_provider(self):
        with TemporaryDirectory() as tmp, provider() as (url, remote):
            root = Path(tmp)
            with studio_at(root) as call:
                self.assertIsNone(call("GET", "/api/preferences")["mode"])
                call("POST", "/api/preferences", {"mode": "expert", "theme": "dark"})
                providers = call("GET", "/api/ai/config")["providers"]
                self.assertTrue(
                    {"deepseek", "qwen", "openai", "gemini", "custom"} <= {p["id"] for p in providers}
                )
                skill = call("GET", "/api/ai/skill")
                self.assertIn("name: track-workbench", skill["skill"])
                self.assertTrue(skill["prompt"])
                compiled = call(
                    "POST",
                    "/api/recipe/validate",
                    {
                        "recipe": AREA,
                        "code": 'spacing = 2 * 3\ncurrent["settings"]["road_spacing"] = spacing\nbuild(current)',
                    },
                )
                self.assertEqual(compiled["recipe"]["settings"]["road_spacing"], 6)
                for code in (
                    "import sys\nbuild(current)",
                    "current.clear()\nbuild(current)",
                    "x = 1/0\nbuild(current)",
                ):
                    call("POST", "/api/recipe/validate", {"recipe": AREA, "code": code}, 400)
                call("POST", "/api/recipe/validate", {"recipe": {"mode": "area"}}, 400)
                config = call(
                    "POST",
                    "/api/ai/config",
                    {
                        "provider": "custom",
                        "model": "test",
                        "base_url": url + "/chat/completions",
                        "api_key": "test-session-secret",
                    },
                )
                self.assertNotIn("test-session-secret", json.dumps(config))
                self.assertTrue(config["has_key"])
                with patch.dict(os.environ, {"http_proxy":"http://127.0.0.1:9","no_proxy":""}):
                    self.assertTrue(call("POST", "/api/ai/test", {})["ok"])
                self.assertEqual(
                    remote["requests"][0][0:2], ("/v1/chat/completions", "Bearer test-session-secret")
                )
                self.assertEqual(len(remote["requests"][0][2]["messages"]), 1)
                remote["status"] = 401
                self.assertIn("401", call("POST", "/api/ai/test", {}, 502)["error"])
                call("POST", "/api/ai/config", {"base_url": "http://example.test/v1"}, 400)
                self.assertFalse(call("POST", "/api/ai/config", {"provider": "deepseek"})["has_key"])
            self.assertNotIn("test-session-secret", (root / "settings" / "ai-connection.json").read_text())
            with studio_at(root) as again:
                self.assertEqual(again("GET", "/api/preferences"), {"mode": "expert", "theme": "dark"})
                self.assertFalse(again("GET", "/api/ai/config")["has_key"])

    @unittest.skipUnless(os.name == "nt", "Windows credential store")
    def test_windows_remember_roundtrip_and_forget(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "account.json"
            first = Connection(path)
            first.set({"provider": "openai", "api_key": "dpapi-unit-key", "remember": True})
            self.assertNotIn(b"dpapi-unit-key", path.read_bytes())
            with patch.object(first, "chat", side_effect=AssertionError("network")):
                self.assertEqual(Connection(path).snapshot()[2], "dpapi-unit-key")
            first.set({"api_key": ""})
            self.assertFalse(Connection(path).get()["has_key"])

    def test_project_files_review_apply_attach_stale_and_real_rebuild(self):
        with TemporaryDirectory() as tmp, provider() as (url, remote):
            root = Path(tmp)
            with studio_at(root) as call:
                project = call("POST", "/api/projects/drafts", {"name": "工程", "request": AREA})["id"]
                call("POST", "/api/ai/config", {"provider": "custom", "base_url": url, "model": "test"})
                path = root / "output" / project / "workspace" / "参数.md"

                def plan(actions, **extra):
                    remote["reply"] = json.dumps(
                        {"message": "工程方案", "actions": actions}, ensure_ascii=False
                    )
                    return call(
                        "POST",
                        "/api/ai/plan",
                        {"project_id": project, "instruction": "调整当前工程", **extra},
                    )

                def write(value):
                    return {"type": "write_file", "path": "work/参数.md", "content": value}

                a = plan([write("保留横向水平")])
                self.assertFalse(path.exists())
                call("POST", "/api/ai/apply", {"id": a["id"]})
                self.assertEqual(path.read_text(encoding="utf-8"), "保留横向水平")
                call("POST", "/api/ai/apply", {"id": a["id"]}, 409)
                self.assertIn(
                    "work/参数.md",
                    {x["path"] for x in call("GET", f"/api/ai/files?project_id={project}")["files"]},
                )
                a = plan([write("新的数值")], files=["work/参数.md"])
                context = json.loads(remote["requests"][-1][2]["messages"][-1]["content"])
                self.assertEqual(context["selected_file_data"][0]["excerpt"], "保留横向水平")
                path.write_text("手动修改", encoding="utf-8")
                call("POST", "/api/ai/apply", {"id": a["id"]}, 409)
                self.assertEqual(path.read_text(encoding="utf-8"), "手动修改")
                remote["reply"] = json.dumps(
                    {"message": "无效文件", "actions": [{**write("hi"), "path": "work/../unrelated.txt"}]}
                )
                call("POST", "/api/ai/plan", {"project_id": project, "instruction": "写日志"}, 400)
                call(
                    "POST",
                    "/api/ai/plan",
                    {"project_id": project, "instruction": "查看", "files": ["work/../outside.txt"]},
                    400,
                )
                a = plan([{"type": "build", "recipe": AREA}])
                submitted = call("POST", "/api/ai/apply", {"id": a["id"]})["job"]
                self.assertEqual(submitted["project_id"], project)
                self.assertEqual(complete(call, submitted["id"])["status"], "ready")
                scatter = plan([{"type": "scatter", "density": 55, "distribution": "balanced"}])
                job = call("POST", "/api/ai/apply", {"id": scatter["id"]})["job"]
                self.assertGreater(complete(call, job["id"])["scene"]["vegetation_count"], 0)
                self.assertEqual(len(call("GET", "/api/projects?state=active")["projects"]), 1)
                call("POST", f"/api/projects/{project}/trash", {})
                call("POST", f"/api/projects/{project}/purge", {})
                self.assertFalse(path.exists())
