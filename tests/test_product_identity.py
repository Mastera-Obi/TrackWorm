import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from trackbench.geometry import Settings
from trackbench.paths import configured, default_cache, projects_directory, studio_data
from trackbench.project import Project, load_project, save_project
from trackbench.route import demo_route
from trackbench.studio.library import ProjectLibrary
from trackbench.studio.server import _legacy_format


class ProductIdentityTests(unittest.TestCase):
    def test_fresh_and_upgraded_users_keep_one_active_library(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            docs, local = root / "Documents", root / "AppData"
            with patch.dict("os.environ", {"LOCALAPPDATA": str(local)}, clear=True):
                current = docs / "TrackWorm/Projects"
                legacy = docs / "TrackWorkbench/Projects"
                self.assertEqual(projects_directory(docs), current)
                self.assertEqual(studio_data(), local / "TrackWorm")
                self.assertEqual(default_cache(), local / "TrackWorm/cache")

                current.mkdir(parents=True)
                (local / "TrackWorm/cache").mkdir(parents=True)
                saved_settings = local / "TrackWorkbench/settings/preferences.json"
                saved_settings.parent.mkdir(parents=True)
                saved_settings.write_text('{"theme":"dark"}', encoding="utf-8")
                library = ProjectLibrary(legacy)
                draft = library.draft("旧版工程", {"mode": "area"})["id"]
                old_index = legacy / ".trackworkbench-projects.sqlite3"
                library.db.rename(old_index)

                upgraded = ProjectLibrary(projects_directory(docs))
                self.assertEqual(upgraded.db, old_index)
                self.assertEqual(upgraded.get(draft)["name"], "旧版工程")
                self.assertEqual(upgraded.draft("继续编辑", {"mode": "area"}, draft)["id"], draft)
                self.assertEqual(len(upgraded.list()), 1)
                self.assertEqual(default_cache(), local / "TrackWorkbench/cache")
                self.assertEqual(studio_data() / "settings/preferences.json", saved_settings)
                self.assertFalse(any(current.iterdir()))

                separate = ProjectLibrary(current)
                self.assertEqual(separate.db.name, ".trackworm-projects.sqlite3")
                self.assertEqual(projects_directory(docs), legacy)
                separate.draft("独立工程", {"mode": "route"})
                self.assertEqual(projects_directory(docs), current)
                self.assertEqual(upgraded.get(draft)["name"], "继续编辑")

    def test_new_overrides_win_and_old_overrides_still_work(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            previous = root / "user-selected-previous-library"
            current = root / "user-selected-current-library"
            with patch.dict("os.environ", {"TRACKWORKBENCH_OUTPUT": str(previous),
                                           "TRACKBENCH_TILE_URL": "https://example.invalid/old"}, clear=True):
                self.assertEqual(projects_directory(root), previous)
                with patch.dict("os.environ", {"TRACKWORM_OUTPUT": str(current), "TRACKWORM_TILE_URL": ""}):
                    self.assertEqual(projects_directory(root), current)
                    self.assertEqual(configured("TILE_URL", "TRACKBENCH_TILE_URL"), "")
                self.assertEqual(configured("TILE_URL", "TRACKBENCH_TILE_URL"), "https://example.invalid/old")

    def test_classic_project_uses_new_name_and_reads_the_previous_format(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "route.trackworm.json"
            project = Project(demo_route(), Settings())
            save_project(project, path)
            self.assertEqual(load_project(path), project)
            document = json.loads(path.read_bytes())
            self.assertEqual(document["format"], "trackworm")
            other = Path(temporary) / "renamed.json"
            for marker in ("trackworm", "track-workbench"):
                document["format"] = marker
                other.write_text(json.dumps(document), encoding="utf-8")
                self.assertTrue(_legacy_format(other, other.name))
                self.assertEqual(load_project(other), project)
