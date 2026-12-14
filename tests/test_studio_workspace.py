from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from tests.test_studio_projects import complete, studio_at, write_stub_game_executable
from trackbench.studio.build_worker import BuildWorker
from trackbench.studio.game_search import GameSearch
from trackbench.studio.library import ProjectLibrary


def new_project(call, *, formats=("project",)):
    request = {
        "name": "离线植被工程",
        "mode": "terrain",
        "bounds": [22.5690, 114.1890, 22.5702, 114.1902],
        "settings": {"vegetation": True, "vegetation_density": 20},
        "formats": list(formats),
    }
    job = call("POST", "/api/jobs", request, 202)
    return complete(call, job["id"])["project_id"]


def saved_plants(call, api, density, token, mode="balanced"):
    body = {"scatter": {"density": density, "distribution": mode}, "revision_token": token}
    return call("POST", api + "/plants/save", body, 202)["id"]


def wait_for(call, path, terminal):
    until = monotonic() + 20
    while monotonic() < until:
        record = call("GET", path)
        if record["status"] in terminal:
            return record
        sleep(.02)
    raise AssertionError(f"Request did not finish: {path}")


class ProjectWorkspaceTests(unittest.TestCase):
    def test_default_replant_keeps_project_id_retires_owned_exports_and_roundtrips_trash(self):
        with TemporaryDirectory() as folder, patch("urllib.request.OpenerDirector.open",
                                                   side_effect=AssertionError("network")):
            root = Path(folder).resolve()
            with studio_at(root) as call:
                stable = new_project(call, formats=("project", "obj", "dae"))
                api = "/api/projects/" + stable
                before = call("GET", api + "/plants")
                original_dir = root / "output" / stable
                official = {p.name for p in original_dir.iterdir() if p.is_file()}
                self.assertTrue(any(n.endswith(".mtl") for n in official))
                edited_name = next(n for n in official if n.endswith(".attribution.txt"))
                edited_file = original_dir / edited_name
                edited_file.write_bytes(b"local attribution edit")
                old_notes = original_dir / "personal-reference.txt"
                old_notes.write_bytes(b"my reference")
                plan = {"scatter": {"density": 65, "distribution": "uniform"}}
                candidates = call("POST", api + "/plants/distribute", plan)
                preview = call("POST", api + "/plants/preview", plan)
                self.assertGreater(len(candidates["plants"]), len(before["plants"]))
                first = saved_plants(call, api, 65, before["revision_token"], "uniform")
                self.assertEqual(complete(call, first)["project_id"], stable)
                active = call("GET", "/api/projects?state=active")["projects"]
                self.assertEqual([(p["id"], p["save_number"]) for p in active], [(stable, 2)])
                self.assertEqual({p.name for p in original_dir.iterdir()}, {edited_name, old_notes.name})
                self.assertEqual(edited_file.read_bytes(), b"local attribution edit")
                self.assertEqual(old_notes.read_bytes(), b"my reference")
                self.assertEqual(call("GET", api + "/preview"), preview)
                first_state = call("GET", api + "/plants")
                self.assertEqual(first_state["project_id"], stable)
                self.assertEqual(first_state["revision_token"], first)
                self.assertEqual({p["id"] for p in first_state["plants"]}, {p["id"] for p in candidates["plants"]})
                second = saved_plants(call, api, 65, first, "uniform")
                self.assertEqual(complete(call, second)["project_id"], stable)
                self.assertFalse((root / "output" / first).exists())
                self.assertEqual(call("GET", api + "/plants")["plants"], first_state["plants"])
                self.assertEqual(call("GET", "/api/projects/" + first)["id"], stable)
                current = call("GET", api)
                self.assertIn(b"<COLLADA", call("GET", api + "/files/dae"))
                self.assertEqual(current["save_number"], 3)
                self.assertEqual(current["request"]["settings"]["vegetation_distribution"], "uniform")
                self.assertEqual(current["request"]["settings"]["vegetation_density"], 65)
                call("POST", api + "/purge", {}, 400)
                current_dir = root / "output" / second
                current_user_file = current_dir / "user-model.blend"
                current_user_file.write_bytes(b"user source")
                call("POST", api + "/archive", {"archived": True})
                self.assertTrue(call("POST", api + "/trash", {})["deleted"])
                self.assertEqual(call("GET", "/api/projects?state=archived")["projects"], [])
                self.assertEqual([p["id"] for p in call("GET", "/api/projects?state=trash")["projects"]], [stable])
                call("POST", api + "/plants/save", plan, 400)
            with studio_at(root) as call:
                restored = call("POST", api + "/restore", {})
                self.assertEqual((restored["id"], restored["archived"], restored["deleted"]), (stable, True, False))
                self.assertEqual(call("GET", api + "/preview"), preview)
                call("POST", api + "/archive", {"archived": False})
                self.assertEqual([p["id"] for p in call("GET", "/api/projects?state=active")["projects"]], [stable])
                call("POST", api + "/trash", {})
                self.assertTrue(call("POST", api + "/purge", {})["deleted"])
                call("GET", api, status=404)
                self.assertEqual(call("GET", "/api/projects?state=trash")["projects"], [])
                self.assertEqual({p.name for p in current_dir.iterdir()}, {current_user_file.name})
                self.assertEqual(current_user_file.read_bytes(), b"user source")
                self.assertEqual(old_notes.read_bytes(), b"my reference")
                self.assertEqual(edited_file.read_bytes(), b"local attribution edit")
            self.assertEqual(ProjectLibrary(root / "output").list(state="active"), [])

    def test_two_queued_writes_with_one_token_publish_only_the_winner(self):
        entered, release = Event(), Event()
        original_run = BuildWorker.run

        def hold_first_export(worker, function, arguments, directory, progress):
            if not entered.is_set():
                entered.set()
                if not release.wait(8):
                    raise AssertionError("test write did not resume")
            return original_run(worker, function, arguments, directory, progress)

        with TemporaryDirectory() as folder, patch("urllib.request.OpenerDirector.open",
                                                   side_effect=AssertionError("network")):
            root = Path(folder).resolve()
            with studio_at(root) as call:
                stable = new_project(call)
                api = "/api/projects/" + stable
                token = call("GET", api + "/plants")["revision_token"]
                with patch.object(BuildWorker, "run", hold_first_export):
                    try:
                        winner = saved_plants(call, api, 30, token)
                        self.assertTrue(entered.wait(6))
                        loser = saved_plants(call, api, 90, token)
                    finally:
                        release.set()
                    self.assertEqual(complete(call, winner)["project_id"], stable)
                    failed = wait_for(call, "/api/jobs/" + loser, {"ready", "error", "cancelled"})
                self.assertEqual(failed["status"], "error")
                self.assertIn("更新", failed["error"])
                latest = call("GET", api + "/plants")
                self.assertEqual(latest["revision_token"], winner)
                self.assertEqual(latest["scatter"]["density"], 30)
                self.assertEqual(call("GET", api)["save_number"], 2)
                self.assertFalse((root / "output" / loser).exists())
                change = {"scatter": {"density": 90, "distribution": "uniform"}, "revision_token": token}
                call("POST", api + "/plants/save", change, 400)
                self.assertEqual(call("GET", "/api/projects?state=active")["projects"][0]["revision_token"], winner)

    def test_migrate_archived_parent_chain_without_absorbing_an_independent_copy(self):
        first, second, third, separate = (letter * 32 for letter in "abcd")
        with TemporaryDirectory() as folder:
            output = Path(folder).resolve()
            # Matches the legacy SQLite schema. Insert revisions out of parent order.
            with closing(sqlite3.connect(output / ".trackworkbench-projects.sqlite3")) as db, db:
                db.execute("""CREATE TABLE projects (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, mode TEXT NOT NULL, status TEXT NOT NULL,
                    updated TEXT NOT NULL, archived INTEGER NOT NULL DEFAULT 0, request TEXT, details TEXT NOT NULL)""")
                for ident, parent, archived, order, copy in ((third, second, 1, 3, False),
                                                             (first, None, 1, 1, False),
                                                             (separate, second, 0, 4, True),
                                                             (second, first, 1, 2, False)):
                    scene = {"mode": "terrain"}
                    if parent:
                        scene["parent_project_id"] = parent
                    if copy:
                        scene["independent_copy"] = True
                    data = json.dumps({"scene": scene, "files": {}})
                    db.execute("INSERT INTO projects VALUES(?,?,?,?,?,?,?,?)",
                               (ident, ident[:4], "terrain", "ready", str(order), archived, "null", data))
            library = ProjectLibrary(output)
            archive = library.list(state="archived")
            self.assertEqual([(p["id"], p["revision_count"]) for p in archive], [(third, 3)])
            self.assertEqual([p["id"] for p in library.revisions(third)], [third, second, first])
            self.assertEqual([p["id"] for p in library.list(state="active")], [separate])
            library.recycle(second, True)
            self.assertEqual([(p["id"], p["revision_count"]) for p in library.list(state="trash")], [(third, 3)])
            library.recycle(first, False)
            library.change(third, archived=False)
            self.assertEqual({p["id"] for p in library.list(state="active")}, {separate, third})
            self.assertEqual(library.list(state="archived"), [])
            library.recycle(third, True)
            library.purge(first)
            self.assertEqual([p["id"] for p in ProjectLibrary(output).list(state="active")], [separate])

    def test_discover_nonstandard_games_on_two_fake_drives_and_ignore_incomplete_directories(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            first, second = root / "drive-C", root / "drive-F"
            games = (first / "Steam Library" / "AC setup", second / "模拟器" / "vintage" / "非标准名字")
            for item in (*games, second / "$Recycle.Bin" / "discarded"):
                (item / "content" / "tracks").mkdir(parents=True)
                write_stub_game_executable(item)
            incomplete = second / "not-an-installation"
            incomplete.mkdir()
            write_stub_game_executable(incomplete)
            real_header = (games[0] / "acs.exe").read_bytes()
            bad = {"empty": b"", "ten-bytes": b"UI fixture", "DOS-only": b"MZ" + bytes(90),
                   "wrong-signature": real_header[:128] + b"NE\0\0" + real_header[132:],
                   "truncated-PE": real_header[:154]}
            for name, data in bad.items():
                candidate = second / name
                (candidate / "content" / "tracks").mkdir(parents=True)
                (candidate / "acs.exe").write_bytes(data)

            def search_factory(known, ready):
                return GameSearch(lambda: [games[0]], ready, volumes=lambda: (first, second))

            with patch("trackbench.studio.ac_link.GameSearch", search_factory), studio_at(root) as call:
                started = call("POST", "/api/ac/discover", {})
                done = wait_for(call, "/api/ac/discover/" + started["id"], {"done", "error", "cancelled"})
                self.assertEqual(done["status"], "done")
                self.assertEqual({p["root"] for p in done["candidates"]}, set(map(str, games)))
                self.assertEqual(len(done["candidates"]), 2)
                self.assertGreater(done["scanned"], len(games))
                for name in bad:
                    call("POST", "/api/ac/config", {"root": str(second / name)}, 400)
                self.assertFalse((root / "cache" / "game-directory.json").exists())

    def test_cancelled_drive_walk_stops_before_inspecting_the_queued_directories(self):
        entered, release = Event(), Event()
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            drive = root / "volume"
            (drive / "subdirectory").mkdir(parents=True)

            def volumes():
                entered.set()
                if not release.wait(8):
                    raise AssertionError("test drive probe did not resume")
                return [drive]

            def search_factory(known, ready):
                return GameSearch(lambda: (), ready, volumes=volumes)

            with patch("trackbench.studio.ac_link.GameSearch", search_factory), studio_at(root) as call:
                started = call("POST", "/api/ac/discover", {})
                path = "/api/ac/discover/" + started["id"]
                try:
                    self.assertTrue(entered.wait(5))
                    self.assertEqual(call("POST", "/api/ac/discover", {})["id"], started["id"])
                    call("POST", path + "/cancel", {})
                finally:
                    release.set()
                stopped = wait_for(call, path, {"done", "cancelled", "error"})
                self.assertEqual(stopped["status"], "cancelled")
                self.assertEqual(stopped["scanned"], 0)
                self.assertFalse(stopped["candidates"])
                restarted = call("POST", "/api/ac/discover", {})
                self.assertNotEqual(restarted["id"], started["id"])
                done = wait_for(call, "/api/ac/discover/" + restarted["id"], {"done", "error", "cancelled"})
                self.assertEqual(done["status"], "done")
                self.assertGreaterEqual(done["scanned"], 2)


if __name__ == "__main__":
    unittest.main()
