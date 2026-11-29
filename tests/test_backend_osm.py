import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from trackbench.backend.osm import (
    OSM_ATTRIBUTION,
    fetch_network,
    find_route,
    load_network,
    search_places,
)
from trackbench.route import GeoPoint


XML = """<osm version="0.6" xmlns="https://test.invalid/osm">
  <node id="1" lat="22.000" lon="114.000">
    <tag k="name:zh" v="山口"/>
    <tag k="ele" v="42 m"/>
  </node>
  <node id="2" lat="22.000" lon="114.002">
    <tag k="name" v="东门"/>
  </node>
  <node id="3" lat="22.001" lon="114.001">
    <tag k="addr:street" v="试验路"/>
    <tag k="addr:housenumber" v="8"/>
  </node>
  <way id="10"><nd ref="1"/><nd ref="2"/>
    <tag k="highway" v="residential"/><tag k="oneway" v="yes"/>
    <tag k="bridge" v="yes"/><tag k="layer" v="1"/>
  </way>
  <way id="11"><nd ref="1"/><nd ref="3"/><nd ref="2"/>
    <tag k="highway" v="residential"/><tag k="oneway" v="-1"/>
  </way>
  <way id="12"><nd ref="1"/><nd ref="2"/>
    <tag k="highway" v="service"/><tag k="access" v="private"/>
    <tag k="tunnel" v="yes"/><tag k="layer" v="-1"/>
  </way>
</osm>"""


def overpass_way(identifier, nodes, positions, **tags):
    return {
        "type": "way",
        "id": identifier,
        "nodes": nodes,
        "geometry": [{"lat": lat, "lon": lon} for lat, lon in positions],
        "tags": {"highway": "residential", **tags},
    }


class OsmBackendTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.cache = self.folder / "cache"

    def load(self, contents, name="network.osm"):
        path = self.folder / name
        path.write_text(contents, encoding="utf-8")
        return load_network(path)

    def test_xml_place_alias_address_bridge_and_distinct_return_path(self):
        network = self.load(XML)
        self.assertEqual(network.nodes["1"].elevation, 42)
        self.assertIn(OSM_ATTRIBUTION, network.source)
        self.assertEqual(network.ways[0].tags["bridge"], "yes")
        self.assertEqual(network.ways[2].tags["tunnel"], "yes")
        self.assertEqual(network.ways[2].tags["access"], "private")
        with patch("trackbench.backend.osm.urlopen") as fetch:
            start = search_places("山口", self.cache, network)[0]
            end = search_places(" 东 门 ", self.cache, network)[0]
            self.assertEqual(search_places("试验路８号", self.cache, network)[0].point, GeoPoint(22.001, 114.001))
            self.assertEqual(search_places(" 22，114 ", self.cache)[0].point, GeoPoint(22, 114))
            self.assertEqual(search_places("未收录的位置", self.cache, network), [])
            fetch.assert_not_called()
        outbound = find_route(network, start.point, end.point)
        inbound = find_route(network, end.point, start.point)
        self.assertEqual(outbound.node_ids, ("1", "2"))
        self.assertEqual(outbound.way_ids, ("10",))
        self.assertEqual(inbound.node_ids, ("2", "3", "1"))
        self.assertEqual(inbound.way_ids, ("11", "11"))
        self.assertGreater(inbound.length_m, outbound.length_m)

    def test_json_segment_snapping_respects_one_way(self):
        elements = [overpass_way(10, [1, 2], [(0, 0), (0, 0.004)], oneway="yes"),
                    {"type": "node", "id": 1, "lat": 0, "lon": 0, "tags": {"name": "甲", "ele": "12"}}]
        network = self.load(json.dumps({"elements": elements}), name="nodes.json")
        self.assertEqual(network.nodes["1"].elevation, 12)
        a, b = GeoPoint(0.0001, 0.001), GeoPoint(0, 0.003)
        route = find_route(network, a, b)
        self.assertEqual(route.way_ids, ("10",))
        self.assertAlmostEqual(route.points[0].lat, 0)
        self.assertAlmostEqual(route.points[0].lon, 0.001)
        self.assertAlmostEqual(route.points[1].lon, 0.003)
        self.assertAlmostEqual(route.length_m, 222.39, places=2)
        with self.assertRaisesRegex(ValueError, "未找到可通行"):
            find_route(network, b, a)
        with self.assertRaisesRegex(ValueError, "距最近可行道路"):
            find_route(network, GeoPoint(0.1, 0.001), b)

    def test_overpass_xml_geometries_preserve_actual_adjacent_references(self):
        contents = """<osm>
  <way id="10">
    <nd ref="1" lat="0" lon="0"/><nd ref="2" lat="0" lon="0.001"/>
    <nd ref="3" lat="0" lon="0.001"/><nd ref="4" lat="0" lon="0.002"/>
    <tag k="highway" v="residential"/>
  </way>
</osm>"""
        network = self.load(contents)
        self.assertEqual(network.nodes["2"], network.nodes["3"])
        route = find_route(network, network.nodes["1"], network.nodes["4"])
        self.assertEqual(route.node_ids, ("1", "2", "3", "4"))
        self.assertAlmostEqual(route.length_m, 222.39, places=2)

    def test_node_identity_missing_references_and_private_shortcut(self):
        elements = [
            overpass_way(10, [1, 2], [(0, 0), (0, 0.001)], bridge="yes"),
            overpass_way(11, [3, 4], [(0, 0.001), (0, 0.002)], layer="-1", tunnel="yes"),
            {"type": "way", "id": 12, "nodes": [2, 999, 3], "tags": {"highway": "service"}},
            overpass_way(13, [1, 4], [(0, 0), (0, 0.002)], access="private"),
        ]
        network = self.load(json.dumps({"elements": elements}), name="separate.json")
        self.assertEqual(network.nodes["2"], network.nodes["3"])
        self.assertEqual([way.id for way in network.ways], ["10", "11", "12", "13"])
        self.assertNotIn("999", network.nodes)
        with self.assertRaisesRegex(ValueError, "未找到可通行"):
            find_route(network, network.nodes["1"], network.nodes["4"])

    def test_disconnected_nearby_roads_retry_actual_snaps_without_lateral_links(self):
        elements = [
            overpass_way(10, [1, 2], [(0, 0), (0, 0.004)]),
            overpass_way(11, [3, 4], [(0.00018, 0.0005), (0.00018, 0.001)]),
            overpass_way(12, [5, 6], [(0.0002, 0.003), (0.0002, 0.0036)]),
        ]
        network = self.load(json.dumps({"elements": elements}), name="nearby.json")
        a, b = GeoPoint(0.00018, 0.0007), GeoPoint(0.0002, 0.0032)
        result = find_route(network, a, b)
        self.assertEqual(result.way_ids, ("10",))
        self.assertEqual([point.lat for point in result.points], [0, 0])
        self.assertAlmostEqual(result.points[0].lon, a.lon)
        self.assertAlmostEqual(result.points[-1].lon, b.lon)
        self.assertAlmostEqual(result.length_m, 277.99, places=2)
        self.assertEqual(find_route(network, b, a).way_ids, ("10",))
        usable_nearest = find_route(network, a, network.nodes["4"])
        self.assertEqual(usable_nearest.way_ids, ("11",))
        self.assertEqual(usable_nearest.points[0].lat, a.lat)

    def test_disconnected_roads_reject_farther_alternative(self):
        elements = [
            overpass_way(10, [1, 2], [(0, 0), (0, 0.004)]),
            overpass_way(11, [3, 4], [(0.0006, 0.001), (0.0006, 0.0012)]),
        ]
        network = self.load(json.dumps({"elements": elements}), name="farther.json")
        with self.assertRaisesRegex(ValueError, "未找到可通行"):
            find_route(network, network.nodes["3"], network.nodes["2"])

    def test_turn_restriction_changes_a_b_while_b_a_remains_direct(self):
        elements = [
            overpass_way(10, [1, 2], [(0, 0), (0, 0.001)]),
            overpass_way(11, [2, 3], [(0, 0.001), (0, 0.002)]),
            overpass_way(12, [2, 4, 3], [(0, 0.001), (0.001, 0.001), (0, 0.002)]),
            {"type": "relation", "id": 30, "tags": {"type": "restriction", "restriction": "no_straight_on"},
             "members": [{"role": "from", "type": "way", "ref": 10},
                         {"role": "via", "type": "node", "ref": 2},
                         {"role": "to", "type": "way", "ref": 11}]},
        ]
        network = self.load(json.dumps({"elements": elements}), name="restriction.json")
        a, b = network.nodes["1"], network.nodes["3"]
        self.assertEqual(find_route(network, a, b).node_ids, ("1", "2", "4", "3"))
        self.assertEqual(find_route(network, b, a).node_ids, ("3", "2", "1"))

    def test_nearby_parallel_road_does_not_bypass_a_turn_restriction(self):
        elements = [
            overpass_way(10, [1, 2], [(0, 0), (0, 0.001)], oneway="yes"),
            overpass_way(11, [2, 3], [(0, 0.001), (0, 0.002)], oneway="yes"),
            overpass_way(12, [4, 5], [(0.0001, 0), (0.0001, 0.002)]),
            {"type": "relation", "id": 30, "tags": {"type": "restriction", "restriction": "no_straight_on"},
             "members": [{"role": "from", "type": "way", "ref": 10},
                         {"role": "via", "type": "node", "ref": 2},
                         {"role": "to", "type": "way", "ref": 11}]},
        ]
        network = self.load(json.dumps({"elements": elements}), name="adjacent-restriction.json")
        with self.assertRaisesRegex(ValueError, "未找到可通行"):
            find_route(network, network.nodes["1"], network.nodes["3"])

    def test_specific_direction_permission_overrides_general_access(self):
        elements = [overpass_way(10, [1, 2], [(0, 0), (0, 0.001)],
                                 access="private", **{"vehicle:forward": "yes"})]
        network = self.load(json.dumps({"elements": elements}), name="permission.json")
        a, b = network.nodes["1"], network.nodes["2"]
        self.assertEqual(find_route(network, a, b).node_ids, ("1", "2"))
        with self.assertRaisesRegex(ValueError, "未找到可通行"):
            find_route(network, b, a)

    def test_overpass_fetch_request_cached_and_public_limit(self):
        payload = json.dumps({
            "elements": [overpass_way(10, [1, 2], [(0, 0), (0, 0.001)])],
        }).encode("utf-8")
        bounds = (-0.001, -0.002, 0.002, 0.003)
        with patch("trackbench.backend.osm.urlopen", return_value=io.BytesIO(payload)) as fetch:
            first = fetch_network(bounds, self.cache)
            second = fetch_network(bounds, self.cache)
            self.assertEqual(first, second)
            fetch.assert_called_once()
            request = fetch.call_args.args[0]
            query = parse_qs(request.data.decode("ascii"))["data"][0]
            self.assertIn("(-0.0010000,-0.0020000,0.0020000,0.0030000)", query)
            self.assertIn("out body geom", query)
            self.assertIn("TrackWorkbench/", request.get_header("User-agent"))
            with self.assertRaisesRegex(ValueError, "小范围"):
                fetch_network((0, 0, 1, 1), self.cache)
            fetch.assert_called_once()

    def test_partial_overpass_result_is_rejected_without_cache(self):
        content = json.dumps({"elements": [], "remark": "simulated server timeout"})
        with self.assertRaisesRegex(ValueError, "不完整"):
            self.load(content, name="timeout.json")
        with patch("trackbench.backend.osm.urlopen", return_value=io.BytesIO(content.encode("utf-8"))):
            with self.assertRaisesRegex(ValueError, "不完整"):
                fetch_network((0, 0, 0.001, 0.001), self.cache)
        self.assertEqual(list(self.cache.glob("osm/roads/*.json")), [])

    def test_place_provider_only_when_configured_and_cached(self):
        payload = json.dumps([{"display_name": "模拟地址", "lat": "22.1", "lon": "114.2"}]).encode("utf-8")
        endpoint = "http://127.0.0.1:9000/"
        with patch("trackbench.backend.osm.urlopen", return_value=io.BytesIO(payload)) as fetch:
            self.assertEqual(search_places("模拟地址", self.cache), [])
            fetch.assert_not_called()
            places = search_places("模拟地址", self.cache, endpoint=endpoint, limit=3)
            self.assertEqual(search_places("模拟地址", self.cache, endpoint=endpoint, limit=3), places)
            fetch.assert_called_once()
            request = fetch.call_args.args[0]
            self.assertEqual(urlsplit(request.full_url).path, "/search")
            self.assertEqual(parse_qs(urlsplit(request.full_url).query)["q"], ["模拟地址"])
            self.assertEqual(places[0].point, GeoPoint(22.1, 114.2))
            self.assertEqual(places[0].source, OSM_ATTRIBUTION)

    def test_place_provider_interval_is_persisted_in_shared_cache(self):
        endpoint = "http://localhost:9000/"
        with (patch("trackbench.backend.osm.urlopen", side_effect=lambda *a, **k: io.BytesIO(b"[]")) as fetch,
              patch("trackbench.backend.osm.time.monotonic", side_effect=[10.0, 10.0, 10.25, 11.0]),
              patch("trackbench.backend.osm.time.sleep") as pause):
            search_places("甲", self.cache, endpoint=endpoint)
            search_places("乙", self.cache, endpoint=endpoint)
            self.assertEqual(fetch.call_count, 2)
            pause.assert_called_once_with(0.75)
        self.assertTrue((self.cache / "osm/places/request-clock.sqlite3").is_file())


if __name__ == "__main__":
    unittest.main()
