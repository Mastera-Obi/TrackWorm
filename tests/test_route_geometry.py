from bisect import bisect_right
import json
import math
from pathlib import Path
import struct
import tempfile
import unittest

from trackbench.geometry import Settings, build_track
from trackbench.route import GeoPoint, HeightTile, Route, demo_route, load_height_tiles, load_route, looks_closed


class RouteFiles(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def write(self, name, content):
        path = self.root / name
        path.write_text(content, encoding="utf-8")
        return path

    def test_gpx_disconnected_segments_use_longest(self):
        route = load_route(self.write("route.gpx", """
            <gpx xmlns="http://www.topografix.com/GPX/1/1"><trk><name>Ridge route</name>
              <trkseg><trkpt lat="34" lon="109"/><trkpt lat="34" lon="109.0001"/></trkseg>
              <trkseg><trkpt lat="35" lon="110"><ele>150</ele></trkpt>
                      <trkpt lat="35" lon="110.001"><ele>155</ele></trkpt></trkseg>
            </trk></gpx>"""))
        self.assertEqual(route.name, "Ridge route")
        self.assertEqual(route.points, (GeoPoint(35, 110, 150), GeoPoint(35, 110.001, 155)))
        self.assertFalse(looks_closed(route))

    def test_kml_ground_clamped_height_is_missing(self):
        path = self.write("route.kml", """
            <kml xmlns="http://www.opengis.net/kml/2.2"><Placemark>
              <LineString><coordinates>109,34,0 109.001,34,0</coordinates></LineString>
            </Placemark></kml>""")
        self.assertEqual([point.elevation for point in load_route(path).points], [None, None])
        path = self.write("survey.kml", """
            <kml xmlns="http://www.opengis.net/kml/2.2"><Placemark><name>Survey</name>
              <LineString><altitudeMode>absolute</altitudeMode>
                 <coordinates>109,34,42 109.001,34,45</coordinates></LineString>
            </Placemark></kml>""")
        self.assertEqual([point.elevation for point in load_route(path).points], [42, 45])

    def test_geojson_and_csv_preserve_supported_heights(self):
        data = {"type": "Feature", "properties": {"name": "Ridge"},
                "geometry": {"type": "LineString", "coordinates": [[109, 34], [109.001, 34, 52]]}}
        route = load_route(self.write("route.geojson", json.dumps(data)))
        self.assertEqual(route.name, "Ridge")
        self.assertEqual(route.points[-1].elevation, 52)
        csv = load_route(self.write("route.csv", "latitude,lng,height\n34,109,\n34,109.001,52\n"))
        self.assertEqual(csv.points, route.points)

    def test_hgt_big_endian_and_missing_coverage(self):
        path = self.root / "N34E109.hgt"
        path.write_bytes(struct.pack(">h", 180) * 1201 ** 2)
        tile, = load_height_tiles((path,))
        self.assertAlmostEqual(tile.sample(34.25, 109.25), 180)
        self.assertIsNone(tile.sample(34.25, 108.995))
        a, b = GeoPoint(34.25, 108.9995), GeoPoint(34.25, 109.001)
        model = build_track(Route("Tile boundary", (a, b), "test"), Settings(closed=False, terrain=False), (tile,))
        self.assertIn("HGT", model.elevation_source)
        self.assertIn("插值", model.elevation_source)
        self.assertTrue(all(abs(point[1]) < 1e-9 for point in model.centerline))

    def test_height_tile_samples_north_to_south_and_reweights_nodata(self):
        tile = HeightTile(34, 109, 2, struct.pack(">hhhh", 90, 100, 10, -32768))
        self.assertAlmostEqual(tile.sample(35, 109), 90)
        self.assertAlmostEqual(tile.sample(34, 109), 10)
        self.assertIsNone(tile.sample(34, 110))
        self.assertAlmostEqual(tile.sample(34.5, 109.5), 200 / 3)


class RoadMesh(unittest.TestCase):
    def test_demo_closure_vertices_upward_normals_and_ground_clearance(self):
        model = build_track(demo_route(), Settings(guardrails=True))
        self.assertTrue(model.closed)
        self.assertEqual(model.centerline[0], model.centerline[-1])
        self.assertTrue(700 < model.length < 1200)
        self.assertTrue(all(b > a for a, b in zip(model.distances, model.distances[1:])))
        road = model.meshes[0]
        self.assertEqual(road.positions[:2], road.positions[-2:])
        self.assertEqual(road.normals[:2], road.normals[-2:])
        self.assertTrue(all(normal[1] > .95 for normal in road.normals))
        self.assertEqual([m.material for m in model.meshes].count("rail"), 2)
        for mesh in model.meshes:
            self.assertEqual(len(mesh.positions), len(mesh.normals))
            self.assertEqual(len(mesh.positions), len(mesh.uvs))
            self.assertTrue(all(math.isclose(math.hypot(*normal), 1, abs_tol=1e-9)
                                for normal in mesh.normals))
            self.assertTrue(all(0 <= index < len(mesh.positions)
                                for triangle in mesh.triangles for index in triangle))

        terrain = next(mesh for mesh in model.meshes if mesh.material == "terrain")
        x_coords = sorted({point[0] for point in terrain.positions})
        z_coords = sorted({point[2] for point in terrain.positions})
        heights = {(x, z): y for x, y, z in terrain.positions}
        for x, y, z in road.positions:
            x_cell, z_cell = bisect_right(x_coords, x), bisect_right(z_coords, z)
            corners = [heights[(px, pz)] for px in x_coords[x_cell - 1:x_cell + 1]
                       for pz in z_coords[z_cell - 1:z_cell + 1]]
            self.assertEqual(len(corners), 4)
            self.assertLessEqual(max(corners), y - 0.14)

    def test_same_grade_cross_is_rejected(self):
        points = (GeoPoint(34, 109), GeoPoint(34.001, 109.001),
                  GeoPoint(34, 109.001), GeoPoint(34.001, 109))
        with self.assertRaisesRegex(ValueError, "自交"):
            build_track(Route("Crossing", points, "test"), Settings(terrain=False))

    def test_open_route_uses_both_endpoints(self):
        route = Route("Open route", (GeoPoint(34, 109, 55), GeoPoint(34, 109.001, 62)), "test")
        model = build_track(route, Settings(closed=False, terrain=False))
        self.assertFalse(model.closed)
        self.assertNotEqual(model.centerline[0], model.centerline[-1])
        self.assertAlmostEqual(model.centerline[-1][1] - model.centerline[0][1], 7)
        self.assertEqual(len(model.meshes), 3)


if __name__ == "__main__":
    unittest.main()
