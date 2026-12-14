"""End-to-end offline checks for routes, terrain, package layouts and the local service."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zipfile import ZipFile

from trackbench.backend.api import make_service
from trackbench.backend.elevation import ElevationSource
from trackbench.backend.pipeline import MapBackend, convert
from trackbench.backend.products import load_project
from trackbench.backend.scene import SceneSettings


OSM = """<osm version="0.6">
 <node id="1" lat="40" lon="10"><tag k="name" v="A town"/></node>
 <node id="2" lat="40" lon="10.001"/>
 <node id="3" lat="40" lon="10.002"><tag k="name" v="B town"/></node>
 <node id="4" lat="40.001" lon="10.001"/>
 <node id="5" lat="39.9998" lon="10.0006"/>
 <node id="6" lat="40.0005" lon="10.0012"/>
 <node id="7" lat="39.9997" lon="10.0013"/>
 <node id="8" lat="40.0003" lon="10.0005"/>
 <way id="10"><nd ref="1"/><nd ref="2"/><tag k="highway" v="residential"/>
  <tag k="oneway" v="yes"/><tag k="width" v="6.0"/></way>
 <way id="20"><nd ref="2"/><nd ref="3"/><tag k="highway" v="residential"/>
  <tag k="oneway" v="yes"/><tag k="width" v="7.5"/></way>
 <way id="30"><nd ref="3"/><nd ref="4"/><nd ref="1"/><tag k="highway" v="residential"/>
  <tag k="oneway" v="yes"/></way>
 <way id="40"><nd ref="7"/><nd ref="8"/><tag k="highway" v="unclassified"/>
  <tag k="bridge" v="yes"/><tag k="layer" v="1"/></way>
 <way id="50"><nd ref="5"/><nd ref="6"/><tag k="highway" v="footway"/></way>
 </osm>"""
BOUNDS = [39.9996, 9.9998, 40.00115, 10.0022]


class OfflinePipelineTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        data = self.root / "tiny.osm"
        data.write_text(OSM, encoding="utf-8")
        self.backend = MapBackend(self.root / "cache", osm_path=data)
        self.backend.local_elevation = ElevationSource(
            "Steep synthetic DEM", {"format": "test", "attribution": "Synthetic height field."},
            lambda lat, lon: 80_000 * (lon - 10) + 10_000 * (lat - 40),
        )

    def test_both_directions_have_independent_layouts_and_reproduce_offline(self):
        report = self.backend.build("roundtrip", self.root / "build", start="A town", end="B town",
                                    bounds=BOUNDS, track_id="tw_two_directions", settings=SceneSettings(road_profile="smooth"))
        outbound, returning = report["map"]["features"]
        self.assertEqual(outbound["properties"]["direction"], "outbound")
        self.assertGreater(returning["properties"]["length_m"], outbound["properties"]["length_m"])
        self.assertEqual(returning["geometry"]["coordinates"][0], outbound["geometry"]["coordinates"][-1])
        self.assertEqual(outbound["properties"]["snapped_from_m"], 0)
        paths = report["outputs"]
        self.assertEqual(paths["ac"]["layouts"], ["outbound", "return"])
        model, metadata = load_project(Path(paths["project"]["path"]))
        for layout in metadata["drive_layouts"].values():
            points, metres = layout["centerline"], layout["distances"]
            self.assertLessEqual(max(abs(a[1] - b[1]) / (d - c)
                                     for a, b, c, d in zip(points, points[1:], metres, metres[1:])), .080000001)
        self.assertEqual(tuple(map(tuple, metadata["drive_layouts"]["outbound"]["centerline"])), model.centerline)
        with ZipFile(paths["ac"]["path"]) as bundle:
            self.assertIsNone(bundle.testzip())
            base = "content/tracks/tw_two_directions/"
            for layout in ("outbound", "return"):
                self.assertIn(base + f"{layout}/data/surfaces.ini", bundle.namelist())
                models = bundle.read(base + f"models_{layout}.ini")
                self.assertIn(b"FILE=tw_two_directions.kn5", models)
                self.assertIn(f"FILE=markers_{layout}.kn5".encode(), models)
                self.assertIn(b"AC_PIT_0", bundle.read(base + f"markers_{layout}.kn5"))
            self.assertNotIn(b"AC_PIT_0", bundle.read(base + "tw_two_directions.kn5"))
        copied = convert(Path(paths["project"]["path"]), self.root / "copy", "tw_two_directions")
        for kind in ("project", "ac", "obj", "fbx", "metadata"):
            self.assertEqual(Path(paths[kind]["path"]).read_bytes(), Path(copied[kind]["path"]).read_bytes())

    def test_area_paths_bridge_layers_and_common_terrain_vertices(self):
        road = self.backend.build("area", self.root / "motor", bounds=BOUNDS, formats=("project",))
        all_roads = self.backend.build("area", self.root / "all", bounds=BOUNDS, road_scope="all",
                                       formats=("project",), settings=SceneSettings(side_blend=0))
        self.assertEqual(road["scene"]["osm_ways"], 4)
        self.assertEqual(all_roads["scene"]["osm_ways"], 5)
        self.assertEqual(all_roads["scene"]["road_layers"], [0, 1])
        model, _ = load_project(Path(all_roads["outputs"]["project"]["path"]))
        ground = set(next(mesh.positions for mesh in model.meshes if mesh.material == "terrain"))
        road_surface = set(next(mesh.positions for mesh in model.meshes if mesh.name == "1ROAD_L0"))
        self.assertGreater(len(ground & road_surface), 20)
        # Pavement and ground face up. Closed bridge solids also need a downward underside.
        self.assertTrue(all(normal[1] >= 0 for mesh in model.meshes
                            if not mesh.name.startswith("TW_BRIDGE_") for normal in mesh.normals))
        self.assertTrue(any(normal[1] < 0 for mesh in model.meshes
                            if mesh.name=="TW_BRIDGE_GIRDERS" for normal in mesh.normals))

    def test_terrain_build_needs_no_osm_and_fails_clearly_for_missing_height(self):
        self.backend.osm_path = self.root / "missing.osm"
        terrain = self.backend.build("terrain", self.root / "terrain", bounds=BOUNDS)
        self.assertIsNone(terrain["inputs"]["osm"])
        self.assertIn("ac", terrain["outputs"]["skipped"])
        model, _ = load_project(Path(terrain["outputs"]["project"]["path"]))
        self.assertEqual([mesh.material for mesh in model.meshes], ["terrain"])
        self.assertGreater(max(vertex[1] for vertex in model.meshes[0].positions), 100)
        self.backend.local_elevation = ElevationSource("Missing DEM", {"format": "test"}, lambda lat, lon: None)
        with self.assertRaisesRegex(ValueError, "高程缺口"):
            self.backend.build("terrain", self.root / "absent", bounds=BOUNDS)
        self.assertFalse((self.root / "absent").exists())

    def test_loopback_search_plan_and_build(self):
        with make_service(self.backend, self.root / "http", 0) as server:
            serving = Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
            serving.start()
            address = f"http://127.0.0.1:{server.server_port}"

            def post(path, value, **headers):
                req = Request(address + path, data=json.dumps(value).encode(),
                              headers={"Content-Type": "application/json", **headers})
                with urlopen(req, timeout=5) as response:
                    return json.load(response)

            try:
                found = post("/api/search", {"query": "A town", "bounds": BOUNDS})
                self.assertEqual(found["places"][0]["lat"], 40)
                plan = post("/api/route", {"start": "A town", "end": "B town", "roundtrip": True})
                self.assertEqual(len(plan["map"]["features"]), 2)
                build = post("/api/build", {"mode": "terrain", "bounds": BOUNDS, "formats": ["project"]})
                self.assertEqual(Path(build["outputs"]["project"]["path"]).parent.name, build["job"])
                with self.assertRaises(HTTPError) as external:
                    post("/api/search", {"query": "A town"}, Origin="https://untrusted.example")
                self.assertEqual(external.exception.code, 403)
                external.exception.close()
                with self.assertRaises(HTTPError) as extra:
                    post("/api/build", {"mode": "terrain", "output_dir": "unapproved"})
                self.assertEqual(extra.exception.code, 400)
                extra.exception.close()
            finally:
                server.shutdown()
                serving.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
