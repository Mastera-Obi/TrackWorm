import hashlib
import json
import os
import struct
import tempfile
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from trackbench.backend.products import export_products, load_project, write_project
from trackbench.geometry import Mesh, TrackModel


SOURCE_METADATA = {
    "attribution": ["© OpenStreetMap contributors, ODbL 1.0", "Copernicus DEM GLO-30"],
    "providers": {
        "roads": "OSM",
        "elevation": {
            "name": "Copernicus",
            "attribution_url": "https://example.test/terrain-attribution",
        },
    },
    "sample": "山路",
}


def sample():
    normal = (0.0, 0.9965457582, -0.0830454799)
    road = Mesh(
        "1ROAD_MAIN", "road",
        ((-3.0, 5.0, 0.0), (3.0, 5.0, 0.0), (-3.0, 7.0, 24.0), (3.0, 7.0, 24.0)),
        ((0, 2, 1), (1, 2, 3)), (normal,) * 4,
        ((0.0, 0.0), (1.0, 0.0), (0.0, 1.0), (1.0, 1.0)),
    )
    terrain = replace(
        road, name="1GRASS_TERRAIN", material="terrain",
        positions=((-30.0, 4.0, -12.0), (30.0, 4.0, -12.0), (-30.0, 9.0, 36.0), (30.0, 9.0, 36.0)),
    )
    return TrackModel("测试山路", "OpenStreetMap", False, 6.0, ((0, 5, 0), (0, 7, 24)),
                      (0.0, 24.0), (road, terrain), "Copernicus DEM")


def archive_entries(path):
    with zipfile.ZipFile(path) as package:
        return {name: package.read(name) for name in package.namelist()}


def replace_entries(path, entries):
    with zipfile.ZipFile(path, "w") as package:
        for name, payload in entries.items():
            package.writestr(name, payload)


class PortableProjectTests(unittest.TestCase):
    def test_round_trip_preserves_geometry_and_provenance(self):
        model = sample()
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "山路.twproj"
            self.assertEqual(write_project(model, SOURCE_METADATA, path)["version"], 1)
            self.assertEqual(load_project(path), (model, SOURCE_METADATA))
            entries = archive_entries(path)
            self.assertEqual(set(entries), {"model.json", "metadata.json", "manifest.json"})
            manifest = json.loads(entries["manifest.json"])
            for name, record in manifest["entries"].items():
                self.assertEqual(record, {
                    "size": len(entries[name]),
                    "sha256": hashlib.sha256(entries[name]).hexdigest(),
                })

    def test_rejects_extra_entries_and_tampered_metadata(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "project.twproj"
            write_project(sample(), SOURCE_METADATA, path)
            entries = archive_entries(path)
            replace_entries(path, {**entries, "../outside.json": b"{}"})
            with self.assertRaisesRegex(ValueError, "ZIP entries"):
                load_project(path)
            replace_entries(path, {**entries, "metadata.json": b"{}"})
            with self.assertRaisesRegex(ValueError, "checksum"):
                load_project(path)

    def test_rejects_invalid_triangle_even_with_matching_digest(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "project.twproj"
            write_project(sample(), SOURCE_METADATA, path)
            entries = archive_entries(path)
            model = json.loads(entries["model.json"])
            model["meshes"][0]["triangles"][0][0] = 9999
            data = json.dumps(model).encode()
            manifest = json.loads(entries["manifest.json"])
            manifest["entries"]["model.json"] = {
                "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            }
            entries["model.json"] = data
            entries["manifest.json"] = json.dumps(manifest).encode()
            replace_entries(path, entries)
            with self.assertRaisesRegex(ValueError, "triangle vertex"):
                load_project(path)


class ExportProductTests(unittest.TestCase):
    def test_route_exports_ac_meshes_and_source_notices(self):
        with tempfile.TemporaryDirectory() as work:
            result = export_products(sample(), Path(work), SOURCE_METADATA, track_id="mountain_test")
            self.assertEqual(result["skipped"], {})
            self.assertEqual(load_project(Path(result["project"]["path"])), (sample(), SOURCE_METADATA))
            entries = archive_entries(result["ac"]["path"])
            prefix = "content/tracks/mountain_test/"
            self.assertTrue(entries[prefix + "mountain_test.kn5"].startswith(b"sc6969"))
            self.assertEqual(json.loads(entries[prefix + "DATA_SOURCES.json"]), SOURCE_METADATA)
            attribution = entries[prefix + "ATTRIBUTION.txt"].decode("utf-8")
            self.assertIn("OpenStreetMap contributors", attribution)
            self.assertIn("https://example.test/terrain-attribution", attribution)
            self.assertEqual(json.loads(Path(result["metadata"]["path"]).read_bytes()), SOURCE_METADATA)
            self.assertIn("Copernicus", Path(result["metadata"]["attribution_path"]).read_text(encoding="utf-8"))
            self.assertEqual(result["obj"]["vertices"], 8)
            self.assertEqual(result["fbx"]["triangles"], 4)
            header = b"Kaydara FBX Binary  \0\x1a\0" + struct.pack("<I", 7400)
            self.assertTrue(Path(result["fbx"]["path"]).read_bytes().startswith(header))

    def test_terrain_only_keeps_editable_meshes_and_skips_ac(self):
        route = sample()
        model = replace(route, width=0, centerline=(), distances=(0.0,), meshes=(route.meshes[-1],))
        with tempfile.TemporaryDirectory() as work:
            result = export_products(model, Path(work), SOURCE_METADATA, track_id="terrain_only")
            self.assertEqual(set(result["skipped"]), {"ac"})
            self.assertNotIn("ac", result)
            self.assertFalse((Path(work) / "terrain_only.zip").exists())
            self.assertEqual(load_project(Path(result["project"]["path"]))[0], model)
            self.assertEqual(result["obj"]["triangles"], 2)
            self.assertEqual(result["fbx"]["triangles"], 2)

    def test_converting_project_reproduces_all_output_files(self):
        with tempfile.TemporaryDirectory() as work:
            output = Path(work)
            credits = {"mapping": {"attribution": "road provider"},
                       "elevation": {"attribution": "elevation provider"}}
            first = export_products(sample(), output / "a", credits, track_id="same")
            model, retained = load_project(Path(first["project"]["path"]))
            export_products(model, output / "b", retained, track_id="same")
            matches = [
                entry.read_bytes() == (output / "b" / entry.name).read_bytes()
                for entry in (output / "a").iterdir()
            ]
            original = {p.name for p in (output / "a").iterdir()}
            self.assertEqual(original, {p.name for p in (output / "b").iterdir()})
            self.assertTrue({"same.twproj","same.zip","same.obj","same.fbx","same.cover.png","same.map.png"} <= original)
            self.assertTrue(all(matches))

    def test_failed_converter_leaves_previous_exports_intact(self):
        with tempfile.TemporaryDirectory() as work:
            output = Path(work)
            export_products(sample(), output, SOURCE_METADATA, track_id="repeat", formats=("project",))
            originals = {file.name: file.read_bytes() for file in output.iterdir()}
            with patch("trackbench.backend.products.export_fbx", side_effect=OSError("fake write failure")):
                with self.assertRaisesRegex(OSError, "fake write failure"):
                    export_products(sample(), output, {"attribution": "new"}, track_id="repeat",
                                    formats=("project", "fbx"))
            self.assertEqual({file.name: file.read_bytes() for file in output.iterdir()}, originals)

    def test_publication_failure_restores_previous_files(self):
        with tempfile.TemporaryDirectory() as work:
            output = Path(work).resolve()
            export_products(sample(), output, SOURCE_METADATA, track_id="repeat", formats=("project",))
            originals = {file.name: file.read_bytes() for file in output.iterdir()}
            real_replace = os.replace

            def replace_file(source, target):
                if Path(target) == output / "repeat.sources.json":
                    raise PermissionError("metadata file is in use")
                return real_replace(source, target)

            with patch("trackbench.backend.products.os.replace", side_effect=replace_file):
                with self.assertRaisesRegex(PermissionError, "file is in use"):
                    export_products(sample(), output, {"attribution": "new"}, track_id="repeat",
                                    formats=("project", "obj"))
            self.assertEqual({file.name: file.read_bytes() for file in output.iterdir()}, originals)

    def test_rejects_unsafe_track_id(self):
        with tempfile.TemporaryDirectory() as work:
            with self.assertRaises(ValueError):
                export_products(sample(), Path(work), SOURCE_METADATA, track_id="../unsafe")
            self.assertEqual(list(Path(work).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
