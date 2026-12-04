from contextlib import contextmanager
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
import zipfile

from test_assistant import AREA, provider
from test_studio_projects import complete, studio_at
from trackbench.studio.ai_connection import Connection, _crypt
import base64


@contextmanager
def messages_provider():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, result):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(result).encode())

        def do_POST(self):
            record = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, self.headers, record))
            self.respond({"content": [{"type": "text", "text": "OK"}]})

        def do_GET(self):
            requests.append((self.path, self.headers, None))
            self.respond({"data": [{"id": "local-claude"}]})

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", requests
        finally:
            server.shutdown()
            worker.join()


class WorkspaceTests(unittest.TestCase):
    def test_agent_page_native_claude_messages_and_model_discovery(self):
        with TemporaryDirectory() as tmp, messages_provider() as (url, requests):
            root = Path(tmp)
            with studio_at(root) as call:
                self.assertIn(b'/assets/agent.js', call("GET", "/agent.html"))
                self.assertIn(b"function draw()", call("GET", "/assets/agent.js"))
                config = call("POST", "/api/ai/config", {"provider": "anthropic", "base_url": url + "/messages",
                                                       "api_key": "fixture-key-only", "model": "local-claude"})
                self.assertEqual(config["base_url"], url)
                self.assertTrue(call("POST", "/api/ai/test", {})["ok"])
                self.assertEqual(call("POST", "/api/ai/models", {})["models"], ["local-claude"])
            self.assertEqual(requests[0][0], "/v1/messages")
            self.assertEqual(requests[0][1]["x-api-key"], "fixture-key-only")
            self.assertIsNone(requests[0][1].get("Authorization"))
            self.assertEqual(requests[0][1]["anthropic-version"], "2023-06-01")
            self.assertEqual(requests[0][2]["max_tokens"], 8192)
            self.assertEqual(requests[1][0], "/v1/models")
            self.assertNotIn(b"fixture-key-only", (root / "settings/ai-connection.json").read_bytes())

    @unittest.skipUnless(os.name == "nt", "Windows credential store")
    def test_old_active_connection_migrates_and_survives_switching(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "connections.json"
            key = "migration-fixture"
            path.write_text(json.dumps({"provider":"openai", "base_url":"https://api.openai.com/v1", "model":"custom-old",
                                        "encrypted_key":base64.b64encode(_crypt(key.encode(), True)).decode()}))
            old = Connection(path)
            self.assertEqual(old.snapshot()[1:3], ("custom-old", key))
            self.assertFalse(old.set({"provider": "qwen"})["has_key"])
            after_restart = Connection(path)
            after_restart.set({"provider":"openai"})
            self.assertEqual(after_restart.snapshot()[1:3], ("custom-old", key))
            self.assertFalse(after_restart.set({"base_url":"https://example.invalid/v1"})["has_key"])
            self.assertNotIn(key.encode(), path.read_bytes())

    def test_saved_width_diff_real_build_and_output_explanation(self):
        with TemporaryDirectory() as tmp, provider() as (url, mock):
            root=Path(tmp)
            with studio_at(root) as call:
                original=copy.deepcopy(AREA)
                original["settings"].update(road_width=7.5, scenery_assets="bundled")
                project=call("POST","/api/projects/drafts",{"name":"梧桐路宽对照","request":original})["id"]
                where="?project_id="+project
                secret="agent-http-test-key"
                call("POST","/api/ai/config",{"provider":"custom","base_url":url,"api_key":secret,"model":"mock"})
                before=call("GET","/api/ai/context"+where)
                self.assertEqual(before["recipe"]["settings"]["road_width"],7.5)
                modified=copy.deepcopy(before["recipe"])
                modified["settings"]["road_width"]=9.25
                mock["reply"]=json.dumps({"message":"道路从 7.5 米调整为 9.25 米。","actions":[
                    {"type":"write_file","path":"work/width.md","content":"宽度 9.25 m"},
                    {"type":"build","recipe":modified}]})
                plan=call("POST","/api/ai/plan",{"instruction":"更新路宽、写下修改并重建","project_id":project})
                self.assertIn({"field":"settings.road_width","before":7.5,"after":9.25},plan["changes"])
                self.assertFalse((root/"output"/project/"workspace/width.md").exists())
                job=call("POST","/api/ai/apply",{"id":plan["id"]})["job"]
                complete(call,job["id"])
                after=call("GET","/api/ai/context"+where)
                self.assertEqual(after["recipe"]["settings"]["road_width"],9.25)
                self.assertEqual(after["last_job"]["status"],"ready")
                self.assertEqual(call("GET","/api/ai/file"+where+"&path=work%2Fwidth.md")["excerpt"],"宽度 9.25 m")
                call("GET","/api/ai/file"+where+"&path=work%2F..%2Fother.txt",status=400)
                output={f["format"]:f for f in after["outputs"]}
                for kind in ("project","ac"):
                    with zipfile.ZipFile(io.BytesIO(call("GET",output[kind]["url"]))) as archive:
                        self.assertIsNone(archive.testzip())
                        self.assertTrue(archive.namelist())
                        self.assertTrue(all(secret.encode() not in archive.read(name) for name in archive.namelist()))
                mock["reply"]=json.dumps({"message":"任务已完成。","actions":[]})
                call("POST","/api/ai/plan",{"instruction":"上一步输出了什么？","project_id":project,
                      "job_id":job["id"],"history":[{"role":"user","content":"修改路宽"}],"files":["work/width.md"]})
                context=json.loads(mock["requests"][-1][2]["messages"][-1]["content"])
                self.assertEqual(context["build_result"]["status"],"ready")
                self.assertIn(output["ac"]["name"],context["build_result"]["files"])
                self.assertEqual(context["selected_file_data"][0]["excerpt"],"宽度 9.25 m")
                self.assertNotIn(secret,json.dumps(context))
                other=call("POST","/api/projects/drafts",{"name":"其他","request":original})["id"]
                call("POST","/api/ai/plan",{"instruction":"查看其他工程","project_id":other,"job_id":job["id"]},400)
