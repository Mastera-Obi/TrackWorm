from contextlib import closing, contextmanager
import http.client
import json
from pathlib import Path
from struct import pack_into
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4
import zipfile

from trackbench.studio.ac_link import ACLink
from trackbench.studio.library import ProjectLibrary
from trackbench.studio.preview import MAGIC
from trackbench.studio.server import make_studio


@contextmanager
def studio_at(root):
    with make_studio(root / "cache", root / "output") as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()

        def call(method, path, value=None, status=200):
            with closing(http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=20)) as client:
                client.request(
                    method,
                    path,
                    json.dumps(value).encode() if value is not None else None,
                    {"Content-Type": "application/json"} if value is not None else {},
                )
                reply = client.getresponse()
                data = reply.read()
                if reply.status != status:
                    raise AssertionError((path, reply.status, data[:300]))
                return json.loads(data) if "json" in reply.getheader("Content-Type", "") else data

        try:
            yield call
        finally:
            server.shutdown()
            thread.join()


def complete(call, ident):
    until = monotonic() + 40
    while monotonic() < until:
        job = call("GET", "/api/jobs/" + ident)
        if job["status"] == "ready":
            return job
        if job["status"] in ("error", "cancelled"):
            raise AssertionError(job)
        sleep(0.03)
    raise AssertionError("Build did not finish")


def write_stub_game_executable(folder):
    # Inert PE32+ fixture with one declared section and no instructions or entry point.
    contents = bytearray(512)
    contents[:2] = b"MZ"
    pack_into("<I", contents, 60, 128)
    pack_into("<4sHHIIIHH", contents, 128, b"PE\0\0", 0x8664, 1, 0, 0, 0, 240, 0x22)
    pack_into("<H", contents, 152, 0x20b)
    contents[392:398] = b".rdata"
    (folder / "acs.exe").write_bytes(contents)


class ProjectsAndPlants(unittest.TestCase):
    def test_library_editor_versions_download_and_restart_without_network(self):
        with (
            TemporaryDirectory() as tmp,
            patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("network")),
        ):
            root = Path(tmp).resolve()
            with studio_at(root) as call:
                body = {
                    "mode": "area",
                    "bounds": [22.5687, 114.1888, 22.5711, 114.1913],
                    "road_scope": "all",
                    "name": "测试工程",
                    "settings": {"vegetation": True, "guardrails": True},
                    "formats": ["project", "ac"],
                }
                draft = call("POST", "/api/projects/drafts", {"name": "草稿", "request": body})
                ident = call("POST", "/api/jobs", body, 202)["id"]
                job = complete(call, ident)
                self.assertGreaterEqual(job["geometry_revision"], 3)
                visual = call("GET", f"/api/jobs/{ident}/geometry")
                self.assertTrue(visual["roads"]["features"])
                self.assertEqual(len(visual["surface"]["samples"]), 33 * 33)
                self.assertTrue(visual["plants"])
                self.assertGreater(len(set(visual["surface"]["samples"])), 3)
                api = f"/api/projects/{ident}"
                original = call("GET", api + "/files/project")
                state = call("GET", api + "/plants")
                self.assertEqual(len(state["palette"]), 8)
                first = state["plants"][0]
                add = {"x": first["x"], "z": first["z"], "species": "pine", "scale": 1.5}
                change = {"remove": [first["id"]], "add": [add]}
                preview = call("POST", api + "/plants/preview", change)
                self.assertTrue(preview.startswith(MAGIC))
                self.assertNotEqual(preview, call("GET", api + "/preview"))
                call("POST", api + "/plants/preview", {"add": [{**add, "x": 1e7}]}, 400)
                call("POST", api + "/plants/preview", {"remove": [-1]}, 400)
                new = call("POST", api + "/plants/save", {**change, "save_as": True}, 202)["id"]
                complete(call, new)
                self.assertEqual(original, call("GET", api + "/files/project"))
                self.assertEqual(preview, call("GET", f"/api/projects/{new}/preview"))
                after = call("GET", f"/api/projects/{new}/plants")
                self.assertEqual(len(after["plants"]), len(state["plants"]))
                last = after["plants"][-1]
                self.assertEqual((last["species"], last["scale"]), ("pine", 1.5))
                self.assertAlmostEqual(last["z"], add["z"])
                self.assertEqual(call("GET", f"/api/projects/{new}")["scene"]["parent_project_id"], ident)
                call("POST", api + "/rename", {"name": "新版赛道"})
                call("POST", api + "/archive", {"archived": True})
                self.assertEqual(
                    [r["id"] for r in call("GET", "/api/projects?archived=1")["projects"]], [ident]
                )
            with studio_at(root) as again:
                listing = again("GET", "/api/projects")["projects"]
                self.assertEqual({r["id"] for r in listing}, {new, draft["id"]})
                self.assertEqual(again("GET", api)["name"], "新版赛道")
                self.assertTrue(again("GET", f"/api/projects/{new}/preview").startswith(MAGIC))
                self.assertFalse(again("POST", api + "/archive", {"archived": False})["archived"])
            # A fresh index adopts actual old output folders while ignoring an empty failed build.
            ProjectLibrary(root / "output").db.unlink()
            (root / "output" / uuid4().hex).mkdir()
            (root / "output" / ident / "model.twview").unlink()
            legacy = ProjectLibrary(root / "output")
            self.assertEqual({p["id"] for p in legacy.list()}, {ident, new})
            restored = legacy.open(ident)
            self.assertTrue(restored["has_preview"])
            self.assertTrue(restored["profile"])
            self.assertTrue(legacy.file(ident, "preview").read_bytes().startswith(MAGIC))

    def test_ac_install_collision_verify_and_open_correct_cm_layout(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            game = root / "AC"
            tracks = game / "content/tracks"
            tracks.mkdir(parents=True)
            write_stub_game_executable(game)
            (game / "content/cars/abarth500").mkdir(parents=True)
            link = ACLink(root / "settings.json")
            package = root / "trip.zip"
            source = "tw_road"
            prefix = f"content/tracks/{source}/"
            with zipfile.ZipFile(package, "w") as archive:
                for filename in ("model.kn5", "models_outbound.ini", "ui/outbound/ui_track.json"):
                    archive.writestr(prefix + filename, b"test")
            orig = tracks / source
            orig.mkdir()
            (orig / "keep.kn5").write_bytes(b"user car track")
            ident = uuid4().hex
            with (
                patch.dict("os.environ", {"TRACKWORKBENCH_AC_ROOT": str(game)}),
                patch("trackbench.studio.ac_link._scheme", side_effect=lambda value: value == "acmanager"),
                patch("trackbench.studio.ac_link.os.startfile", create=True) as shell,
            ):
                self.assertTrue(link.config(str(game))["available"])
                receipt = link.install(ident, package)
                folder = Path(receipt["path"])
                self.assertNotEqual(folder.name, source)
                marker = folder / ".trackworm-install.json"
                self.assertTrue(marker.is_file())
                marker.rename(folder / ".trackworkbench-install.json")
                self.assertEqual(link.install(ident, package)["status"], "current")
                link.install(ident, package, open_only=True)
                uri = shell.call_args.args[0]
                self.assertEqual(urlsplit(uri).netloc, "race")
                self.assertEqual(
                    json.loads(parse_qs(urlsplit(uri).query)["preset"][0])["TrackId"],
                    folder.name + "/outbound",
                )
                with self.assertRaises(ValueError):
                    link.install(ident, package, open_only=True, layout="missing")
                with zipfile.ZipFile(package, "a") as archive:
                    archive.writestr(prefix + "ui/outline.png", b"new map")
                self.assertEqual(link.installed(ident, package)["state"], "update")
                self.assertEqual(Path(link.install(ident, package)["path"]), folder)
                self.assertTrue(marker.is_file())
                self.assertFalse((folder / ".trackworkbench-install.json").exists())
                (folder / "model.kn5").write_bytes(b"local edits")
                with self.assertRaises(ValueError):
                    link.install(ident, package)
                self.assertEqual((folder / "model.kn5").read_bytes(), b"local edits")
                self.assertEqual((orig / "keep.kn5").read_bytes(), b"user car track")
                with zipfile.ZipFile(package, "a") as archive:
                    archive.writestr(prefix + "../escape.ini", b"bad")
                with self.assertRaises(ValueError):
                    link.install(ident, package)
                self.assertEqual(sorted(tracks.iterdir()), sorted([orig, folder]))
