import http.client
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
import unittest
from unittest.mock import patch
from urllib.parse import quote

from trackbench.backend.products import load_project
from trackbench.studio.jobs import JobResult, MAX_ACTIVE_JOBS
from trackbench.studio.photon import Photon
from trackbench.studio.preview import MAGIC
from trackbench.studio.server import make_studio


SMALL_BOX = [22.565, 114.179, 22.5658, 114.18]
ROUTE_A, ROUTE_B = [22.5641988, 114.1725749], [22.5609921, 114.1798073]
OSM = """<osm version="0.6">
<node id="1" lat="22.5651" lon="114.1791"><tag k="name" v="试验入口"/></node>
<node id="2" lat="22.5655" lon="114.1796"/>
<node id="3" lat="22.5657" lon="114.1799"><tag k="name" v="试验出口"/></node>
<way id="10"><nd ref="1"/><nd ref="2"/><nd ref="3"/>
<tag k="name" v="试验路"/><tag k="highway" v="residential"/></way>
</osm>"""


class StudioServerTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        env = patch.dict("os.environ", {"TRACKBENCH_PHOTON": "off", "TRACKBENCH_TILE_URL": "off"})
        env.start()
        self.addCleanup(env.stop)
        self.server = make_studio(self.root / "cache", self.root / "outputs")
        self.port = self.server.server_port
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)

    def stop(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        self.server.studio.jobs._worker.join(timeout=10)

    def request(self, method, path, body=None, headers=None):
        values = dict(headers or {})
        if isinstance(body, dict):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            values["Content-Type"] = "application/json"
        if isinstance(body, bytes):
            values.setdefault("Content-Type", "application/octet-stream")
        client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=12)
        try:
            client.request(method, path, body, headers=values)
            response = client.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            client.close()

    def api(self, method, path, value=None, status=200):
        actual, headers, data = self.request(method, path, value)
        self.assertEqual(actual, status, data)
        self.assertIn("application/json", headers["Content-Type"])
        return json.loads(data)

    def upload(self, name, payload, status=202):
        return self.api("POST", "/api/import?name=" + quote(name, safe=""), payload, status=status)

    def completed(self, submitted):
        identifier = submitted["id"]
        deadline = monotonic() + 18
        while monotonic() < deadline:
            value = self.api("GET", f"/api/jobs/{identifier}")
            if value["status"] in ("ready", "error"):
                self.assertEqual(value["status"], "ready", value)
                return value
            Event().wait(0.035)
        self.fail(f"Job {identifier} did not finish.")

    def test_packaged_web_map_search_and_two_directions(self):
        status, headers, data = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["Content-Type"])
        self.assertIn(b"/assets/", data)
        status, headers, _ = self.request("HEAD", "/assets/vendor/leaflet/leaflet.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", headers["Content-Type"])
        config = self.api("GET", "/api/config")
        self.assertEqual(config["tile_url"], "")
        self.assertNotIn("source_bounds", config)
        overlay = self.api("GET", "/api/map-overlay")
        self.assertEqual(overlay["type"], "FeatureCollection")
        self.assertTrue(any(feature["properties"]["highway"] for feature in overlay["features"]))
        places = self.api("POST", "/api/search", {"query": "畔山社区"})["places"]
        self.assertTrue(any(place["name"] == "畔山社区" for place in places))
        self.assertEqual(self.api("POST", "/api/search", {"query": "不存在的试验地址"})["places"], [])
        plan = self.api("POST", "/api/route", {"start": ROUTE_A, "end": ROUTE_B, "roundtrip": True})
        self.assertEqual([feature["properties"]["direction"] for feature in plan["map"]["features"]],
                         ["outbound", "return"])
        self.assertAlmostEqual(plan["lengths_m"][0], 2453.78, places=2)
        self.assertAlmostEqual(plan["lengths_m"][1], 2458.73, places=2)

    def test_local_hgt_terrain_download_and_open_folder(self):
        payload = struct.pack(">h", 205) * (1201 ** 2)
        imported = self.upload("N22E114.hgt", payload, status=200)
        self.assertIn("本地高程", imported["config"]["source_label"])
        request = {"mode": "terrain", "bounds": SMALL_BOX,
                   "settings": {"terrain_spacing": 25, "guardrails": True, "vegetation": True}}
        submitted = self.api("POST", "/api/jobs", request, status=202)
        self.assertEqual(submitted["status"], "queued")
        ready = self.completed(submitted)
        self.assertEqual(ready["scene"]["elevation_datum_m"], 205)
        self.assertEqual(ready["scene"]["guardrail_length_m"], 0)
        self.assertGreater(ready["scene"]["vegetation_count"], 0)
        self.assertEqual(ready["profile"], [])
        self.assertIsNone(ready["profile_reference"])
        self.assertEqual({file["format"] for file in ready["files"]},
                         {"project", "obj", "fbx", "metadata", "attribution"})
        status, _, preview = self.request("GET", ready["preview_url"])
        self.assertEqual(status, 200)
        self.assertTrue(preview.startswith(MAGIC))
        project = next(file for file in ready["files"] if file["format"] == "project")
        status, headers, project_data = self.request("GET", project["url"])
        self.assertEqual(status, 200)
        self.assertEqual(len(project_data), project["size"])
        self.assertIn("attachment", headers["Content-Disposition"])
        with patch("trackbench.studio.server._open_folder") as opener:
            self.api("POST", f"/api/jobs/{ready['id']}/open-folder", {})
            opener.assert_called_once_with((self.root / "outputs" / ready["id"]).resolve())

    def test_uploaded_road_uses_its_map_and_exports_absolute_profile(self):
        config = self.upload("试验路.osm", OSM.encode("utf-8"), status=200)["config"]
        self.assertTrue(config["source_bounds"])
        self.assertIn("试验路.osm", config["source_label"])
        overlay = self.api("GET", "/api/map-overlay")
        self.assertEqual(overlay["features"][0]["properties"]["name"], "试验路")
        results = self.api("POST", "/api/search", {"query": "试验入口"})["places"]
        self.assertEqual(results[0]["name"], "试验入口")
        ready = self.completed(self.api("POST", "/api/jobs", {
            "mode": "route", "terrain": False, "name": "上传路网",
            "start": [22.5651, 114.1791], "end": [22.5657, 114.1799],
            "settings": {"road_width": 6, "road_spacing": 2, "guardrails": True, "vegetation": False},
        }, status=202))
        self.assertIn("ac", {file["format"] for file in ready["files"]})
        self.assertGreater(ready["scene"]["guardrail_length_m"], 0)
        self.assertEqual(ready["profile_reference"], "absolute")
        self.assertEqual(ready["profile"][0][0], 0)
        self.assertGreater(ready["profile"][-1][0], 50)
        self.assertLessEqual(len(ready["profile"]), 201)

    def test_gps_native_project_and_legacy_height_references(self):
        way = ([22.563, 114.180], [22.56303, 114.1805], [22.563, 114.181])
        gps = ("lat,lon,alt\n" + "\n".join(f"{lat},{lon},{120 + index * 3}"
                                          for index, (lat, lon) in enumerate(way))).encode("utf-8")
        from_gps = self.completed(self.upload("测试.csv", gps))
        self.assertEqual(from_gps["profile_reference"], "relative")
        self.assertEqual(from_gps["profile"][0], [0.0, 0.0])
        project = next(file for file in from_gps["files"] if file["format"] == "project")
        original = self.root / "outputs" / from_gps["id"] / project["name"]
        original_bytes = original.read_bytes()
        from_project = self.completed(self.upload(project["name"], original_bytes))
        self.assertEqual(from_project["profile"], from_gps["profile"])
        self.assertEqual(original.read_bytes(), original_bytes)

        external = self.root / "N22E114.hgt"
        external.write_bytes(struct.pack(">h", 500) * (1201 ** 2))
        legacy = {"format": "track-workbench", "version": 1, "settings": {"closed": False, "terrain": False},
                  "route": {"name": "独立旧工程", "source": "GPS",
                            "points": [{"lat": lat, "lon": lon} for lat, lon in way]},
                  "height_tiles": [str(external)]}
        from_legacy = self.completed(self.upload("旧工程.trackbench.json", json.dumps(legacy).encode("utf-8")))
        file = next(file for file in from_legacy["files"] if file["format"] == "project")
        _, metadata = load_project(self.root / "outputs" / from_legacy["id"] / file["name"])
        self.assertEqual(metadata["imported_height_tiles"], [])

    def test_rejects_cross_origin_traversal_and_bad_settings(self):
        for headers in ({"Host": f"other.invalid:{self.port}"},
                        {"Origin": f"http://localhost:{self.port}"},
                        {"Sec-Fetch-Site": "cross-site"}):
            with self.subTest(headers=headers):
                status, response, _ = self.request("GET", "/api/config", headers=headers)
                self.assertEqual(status, 403)
                self.assertNotIn("Access-Control-Allow-Origin", response)
        status, _, _ = self.request("GET", "/assets/%2e%2e/catalog.py")
        self.assertEqual(status, 404)
        self.upload("../other.osm", OSM.encode("utf-8"), status=400)
        self.api("POST", "/api/jobs",
                 {"mode": "terrain", "bounds": SMALL_BOX, "settings": {"vegetation": "false"}}, status=400)
        self.api("GET", "/api/jobs/" + "0" * 32 + "/files/project", status=404)

    def test_worker_queue_limit_leaves_existing_requests_pollable(self):
        entered, release = Event(), Event()
        jobs = self.server.studio.jobs

        def hold(*_):
            entered.set()
            release.wait(5)
            return JobResult({}, {}, None)

        active = jobs.submit("active", hold)
        try:
            self.assertTrue(entered.wait(3))
            for index in range(MAX_ACTIVE_JOBS - 1):
                jobs.submit(f"queued {index}", lambda *_: JobResult({}, {}, None))
            self.api("POST", "/api/jobs", {"mode": "terrain", "bounds": SMALL_BOX}, status=429)
            self.assertEqual(self.api("GET", "/api/jobs/" + active["id"])["status"], "running")
        finally:
            release.set()

    def test_optional_photon_search_parses_and_reuses_cache(self):
        payload = json.dumps({"type": "FeatureCollection", "features": [
            {"geometry": {"type": "Point", "coordinates": [114.1, 22.6]},
             "properties": {"name": "试验地址", "city": "深圳"}},
        ]}).encode("utf-8")
        provider = Photon(self.root / "cache", "https://example.invalid/")
        with patch("trackbench.studio.photon._download", return_value=payload) as download:
            result = provider.search("试验地址", 3)
            self.assertEqual(provider.search("试验地址", 3), result)
        self.assertEqual(result[0].point.lon, 114.1)
        self.assertEqual(result[0].name, "试验地址 · 深圳")
        download.assert_called_once()
        self.assertIn("/api/?", download.call_args.args[0])
