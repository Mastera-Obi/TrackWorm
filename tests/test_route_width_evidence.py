from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest
from unittest.mock import patch

from trackbench.backend.osm import ProviderFailure,RoadNetwork,RoadWay,RoutePath
from trackbench.backend.route_width_tags import enrich_route
from trackbench.route import GeoPoint


class RouteWidthEvidenceTests(unittest.TestCase):
    def test_matches_adjacent_osm_ids_and_geometry_and_reuses_cached_query(self):
        points=tuple(GeoPoint(22.5,114+i*.0001) for i in range(5))
        synthetic=RoadWay("router",tuple(f"s{i}" for i in range(5)),{"highway":"road"})
        network=RoadNetwork(dict(zip(synthetic.nodes,points)),(synthetic,),"local OSRM")
        route=RoutePath(synthetic.nodes,points,("router",)*4,40,osm_node_ids=(11,12,13,14,15))
        rows=[{"lat":p.lat,"lon":p.lon} for p in points]
        ways=[{"type":"way","id":202,"nodes":[11,12,13],"geometry":rows[:3],
               "tags":{"highway":"primary","oneway":"yes","lanes":"3","width":"10.8"}},
              {"type":"way","id":203,"nodes":[13,14,15],"geometry":[rows[2],rows[3],{"lat":23.1,"lon":114.1}],
               "tags":{"highway":"residential","lanes":"2","width":"7"}}]
        payload=json.dumps({"elements":ways}).encode()
        with TemporaryDirectory() as temp:
            with patch("trackbench.backend.route_width_tags.provider_download",return_value=payload) as download:
                enriched,routes=enrich_route(network,[route],Path(temp))
                self.assertEqual(download.call_count,1)
            self.assertEqual(routes[0].way_ids,("202","202","203","router"))
            self.assertEqual(routes[0].points,route.points)
            matched=enriched.provenance["osm_carriageway_match"]
            self.assertEqual((matched["matched_edges"],matched["total_edges"]),(3,4))
            self.assertEqual(next(w for w in enriched.ways if w.id=="202").tags["width"],"10.8")
            with patch("trackbench.backend.route_width_tags.provider_download",side_effect=AssertionError("cache missed")):
                _,replayed=enrich_route(network,[route],Path(temp))
                self.assertEqual(replayed,routes)
        with TemporaryDirectory() as temp, patch("trackbench.backend.route_width_tags.provider_download",
                                                  side_effect=ProviderFailure("network unavailable",502)):
            recovered,fallback=enrich_route(network,[route],Path(temp))
            self.assertEqual(fallback[0].way_ids,route.way_ids)
            self.assertEqual(recovered.provenance["osm_carriageway_match"]["matched_edges"],0)
