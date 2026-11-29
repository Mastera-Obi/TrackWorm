from email.message import Message
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from trackbench.backend.osm import (
    ASIA_OVERPASS, DEFAULT_OVERPASS, RoadNetwork, RoadWay, fetch_network,
)
from trackbench.backend.pipeline import MapBackend
from trackbench.backend.progress import BuildCancelled, Progress
from trackbench.route import GeoPoint


SHENZHEN = (22.59055, 114.28055, 22.59905, 114.29005)


def _street():
    return {
        "type": "way", "id": 7, "nodes": [1, 2],
        "geometry": [{"lat": 22.591, "lon": 114.281}, {"lat": 22.597, "lon": 114.289}],
        "tags": {"highway": "secondary", "bridge": "yes", "lanes": "2"},
    }


def _response(*elements):
    return json.dumps({"elements": elements}).encode()


def _osrm(points, length, name):
    shape = {"type": "LineString", "coordinates": points}
    leg = {"annotation": {"nodes": [8, 9, 10]},
           "steps": [{"geometry": shape, "mode": "driving", "name": name, "intersections": []}]}
    return json.dumps({"code": "Ok", "routes": [
        {"geometry": shape, "distance": length, "duration": 30, "legs": [leg]},
    ]}).encode()


class OnlineRoutingTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = Path(folder.name)

    def test_area_502_fallback_preserves_ids_and_reuses_covering_cache(self):
        used = []

        def request(message, **_):
            used.append(message.full_url)
            if message.full_url == DEFAULT_OVERPASS:
                raise HTTPError(message.full_url, 502, "Bad Gateway", None, None)
            self.assertEqual(message.full_url, ASIA_OVERPASS)
            return BytesIO(_response(_street()))

        with patch("trackbench.backend.osm.urlopen", side_effect=request):
            road_network = fetch_network(SHENZHEN, self.cache)
            smaller = fetch_network((22.591, 114.281, 22.597, 114.289), self.cache)

        self.assertEqual(used, [DEFAULT_OVERPASS, ASIA_OVERPASS])
        self.assertEqual(smaller.nodes, road_network.nodes)
        self.assertEqual(smaller.ways[0].nodes, ("1", "2"))
        self.assertEqual(smaller.ways[0].tags["bridge"], "yes")
        self.assertEqual(smaller.provenance["providers"], ["ovp.dresel.systems"])

        used.clear()
        with patch("trackbench.backend.osm.urlopen", side_effect=request):
            with self.assertRaisesRegex(ValueError, "502"):
                fetch_network(SHENZHEN, self.cache, endpoint=DEFAULT_OVERPASS)
        self.assertEqual(used, [DEFAULT_OVERPASS])

    def test_rate_limit_cooldown_blocks_requery_and_does_not_switch(self):
        headers = Message()
        headers["Retry-After"] = "60"
        response = HTTPError(DEFAULT_OVERPASS, 429, "Too Many Requests", headers, None)
        with patch("trackbench.backend.osm.urlopen", side_effect=response) as request:
            with self.assertRaisesRegex(ValueError, "60 秒"):
                fetch_network(SHENZHEN, self.cache)
            with self.assertRaisesRegex(ValueError, "限流"):
                fetch_network(SHENZHEN, self.cache)
            request.assert_called_once()

    def test_larger_area_joins_complete_tiles_and_ignores_empty_water_tiles(self):
        area = (22.560, 114.250, 22.640, 114.330)
        chunks = [_response(_street()), _response(), _response(_street()), _response()]
        with (patch("trackbench.backend.osm._reserve_search"),
              patch("trackbench.backend.osm.urlopen",
                    side_effect=lambda query, **_: BytesIO(chunks.pop(0))) as request):
            network = fetch_network(area, self.cache)
            replay = fetch_network(area, self.cache)
        self.assertEqual(request.call_count, 4)
        self.assertEqual(network.ways, replay.ways)
        self.assertEqual(len(network.ways), 1)
        self.assertEqual(len(network.provenance["tiles"]), 4)

    def test_online_roundtrip_keeps_independent_shapes_and_cached_provider_metadata(self):
        a, b = [22.591, 114.281], [22.597, 114.289]
        going = [[114.281, 22.591], [114.2815, 22.595], [114.289, 22.597]]
        coming = [[114.289, 22.597], [114.286, 22.592], [114.281, 22.591]]
        service = MapBackend(self.cache)
        with (patch.dict("os.environ", {"TRACKBENCH_OSRM": ""}),
              patch("trackbench.backend.online_route.provider_download",
                    side_effect=[_osrm(going, 1159, "去程路"), _osrm(coming, 1223, "返程路")]) as fetch,
              patch.object(service, "network", side_effect=AssertionError("unexpected Overpass fetch"))):
            network, routes, _, preview = service.plan(a, b, roundtrip=True)
            self.assertEqual(service.plan(a, b, roundtrip=True)[3], preview)
        self.assertEqual(fetch.call_count, 2)
        urls = [call.args[0] for call in fetch.call_args_list]
        self.assertIn("114.2810000,22.5910000;114.2890000,22.5970000", urls[0])
        self.assertIn("114.2890000,22.5970000;114.2810000,22.5910000", urls[1])
        self.assertEqual([route.length_m for route in routes], [1159, 1223])
        self.assertEqual([part["geometry"]["coordinates"] for part in preview["features"]], [going, coming])
        self.assertEqual(network.ways[0].tags["name"], "去程路")
        self.assertEqual(routes[1].provenance["road_names"], ["返程路"])
        self.assertIn("估算", network.provenance["geometry_notice"])

    def test_explicit_overpass_keeps_driving_on_selected_osm_graph(self):
        a, b = GeoPoint(22.591, 114.281), GeoPoint(22.597, 114.289)
        network = RoadNetwork({"1": a, "2": b}, (RoadWay("7", ("1", "2"), {"highway": "road"}),), "local")
        backend = MapBackend(self.cache, overpass="https://example.invalid/api/interpreter")
        with (patch.object(backend, "network", return_value=network),
              patch("trackbench.backend.pipeline.plan_online") as router):
            self.assertIs(backend.plan([a.lat, a.lon], [b.lat, b.lon])[0], network)
            router.assert_not_called()

    def test_concurrent_route_preview_and_model_plan_share_one_request(self):
        a, b = [22.591, 114.281], [22.597, 114.289]
        shape = [[114.281, 22.591], [114.282, 22.595], [114.289, 22.597]]
        transport_started, release = Event(), Event()
        results = []

        def transport(*args, **kwargs):
            transport_started.set()
            release.wait(4)
            return _osrm(shape, 1159, "共享线路")

        def plan():
            report = MapBackend(self.cache).plan(a, b)[3]
            results.append(report)

        with (patch.dict("os.environ", {"TRACKBENCH_OSRM": ""}),
              patch("trackbench.backend.online_route.provider_download", side_effect=transport) as fetch):
            first, second = (Thread(target=plan, daemon=True) for _ in range(2))
            first.start()
            try:
                self.assertTrue(transport_started.wait(2))
                second.start()
            finally:
                release.set()
            for thread in (first, second):
                thread.join(4)
                self.assertFalse(thread.is_alive())
            fetch.assert_called_once()
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0], results[1])

    def test_area_wait_cancels_before_a_slow_transport_can_publish_cache(self):
        began, release, stop = Event(), Event(), Event()
        observed = []

        def stalled(*args, **kwargs):
            began.set()
            release.wait(6)
            return _response(_street())

        def query():
            try:
                fetch_network(SHENZHEN, self.cache, progress=Progress(lambda *_: None, stop))
            except (BuildCancelled, ValueError) as error:
                observed.append(error)

        with patch("trackbench.backend.osm._download", side_effect=stalled):
            client = Thread(target=query, daemon=True)
            client.start()
            try:
                self.assertTrue(began.wait(3))
                stop.set()
                client.join(2)
                self.assertFalse(client.is_alive())
                self.assertEqual(len(observed), 1)
                self.assertIsInstance(observed[0], BuildCancelled)
                self.assertEqual(list((self.cache / "osm/roads").glob("*.json")), [])
            finally:
                release.set()
