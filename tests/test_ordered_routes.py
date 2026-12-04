import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

from trackbench.backend.elevation import ElevationSource
from trackbench.backend.osm import RoadNetwork, RoadWay, RouteLegError, _Restriction, find_guided_route
from trackbench.backend.pipeline import MapBackend
from trackbench.backend.products import load_project
from trackbench.backend.scene import SceneSettings
from trackbench.route import GeoPoint
from trackbench.studio.jobs import JobResult, Jobs, RequestError
from trackbench.studio.server import make_studio
from trackbench.backend.progress import Progress


A, VIA, B, C, X = [GeoPoint(22+y, 114+x) for x, y in
                    ((0,0), (.001,0), (.002,0), (.003,0), (.0005,.001))]


def roads(detour):
    nodes = dict(zip("AMBCX", (A, VIA, B, C, X)))
    edges = [("fast", "AM"), ("through", "MB"), ("next", "BC")]
    if detour:
        edges.append(("legal", "AXM"))
    ways = tuple(RoadWay(k, tuple(ids), {"highway": "residential", "oneway": "yes"}) for k, ids in edges)
    return RoadNetwork(nodes, ways, "offline", restrictions=(_Restriction("fast", "M", "through", "no_straight_on"),))


def coord(point):
    return [point.lat, point.lon]


def osrm_route(stops, length):
    legs = []
    for a, b in zip(stops, stops[1:]):
        shape = {"type":"LineString", "coordinates":[[p.lon,p.lat] for p in (a,b)]}
        legs.append({"steps":[{"mode":"driving", "geometry":shape, "name":"test road"}]})
    return {"distance":length, "duration":60, "legs":legs,
            "geometry":{"type":"LineString", "coordinates":[[p.lon,p.lat] for p in stops]}}


def child_preview(cache, marker, directory, progress):
    marker.touch()
    _, routes, _, _ = MapBackend(cache).plan(coord(A), coord(B), progress=progress)
    return JobResult({"length":routes[0].length_m}, {}, None)


def disconnected_child(directory, progress):
    find_guided_route(roads(False), [A,VIA,B,C], progress=progress)


class OrderedRoutes(unittest.TestCase):
    def test_preview_and_build_worker_share_one_response_and_keep_error_legs(self):
        from time import monotonic, sleep
        entered,release=Event(),Event()
        response=json.dumps({"code":"Ok","routes":[osrm_route([A,B],210)]}).encode()
        requested=[]

        class Provider(BaseHTTPRequestHandler):
            def do_GET(self):
                requested.append(self.path)
                entered.set()
                release.wait(8)
                self.send_response(200)
                self.send_header("Content-Length",str(len(response)))
                self.end_headers()
                self.wfile.write(response)
            def log_message(self,*_):
                pass

        with TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1",0),Provider) as provider:
            root=Path(tmp)
            thread=Thread(target=provider.serve_forever,kwargs={"poll_interval":.03},daemon=True)
            thread.start()
            with patch.dict("os.environ",{"TRACKWORM_OSRM":f"http://127.0.0.1:{provider.server_port}"}):
                jobs=Jobs(root/"out",cache=root)
                got=[]
                client=Thread(target=lambda: got.append(MapBackend(root).plan(coord(A),coord(B),
                                                                          progress=Progress(lambda *_:None))))
                client.start()
                try:
                    self.assertTrue(entered.wait(4))
                    marker=root/"started"
                    ident=jobs.submit("build",lambda dest,p:jobs.builder.run(child_preview,(root,marker),dest,p))["id"]
                    deadline=monotonic()+5
                    while not marker.exists() and monotonic()<deadline:
                        sleep(.01)
                    self.assertTrue(marker.exists())
                    sleep(.25)
                    self.assertEqual(len(requested),1)
                    release.set()
                    client.join(4)
                    with jobs._changed:
                        self.assertTrue(jobs._changed.wait_for(lambda:jobs.get(ident)["status"] in ("ready","error"),4))
                    self.assertEqual(jobs.get(ident)["scene"]["length"],210)
                    self.assertEqual(got[0][1][0].length_m,210)
                    self.assertEqual(len(requested),1)
                    broken=jobs.submit("broken",lambda dest,p:jobs.builder.run(disconnected_child,(),dest,p))["id"]
                    with jobs._changed:
                        self.assertTrue(jobs._changed.wait_for(lambda:jobs.get(broken)["status"]=="error",4))
                    self.assertEqual(jobs.get(broken)["details"]["failed_leg"],2)
                    self.assertNotIn("details",jobs.list()[-1])
                finally:
                    release.set()
                    client.join(4)
                    jobs.close()
                    provider.shutdown()
                    thread.join(4)

    def test_legal_arrival_at_waypoint_and_partial_real_legs(self):
        for navigation in (False, True):
            line = find_guided_route(roads(True), [A,VIA,B,C], navigation=navigation)
            self.assertEqual(line.node_ids, tuple("AXMBC"))
            with self.assertRaises(RouteLegError) as caught:
                find_guided_route(roads(False), [A,VIA,B,C], navigation=navigation)
            self.assertEqual(caught.exception.details, {
                "failed_leg":2, "legs":[
                    {"from":0,"to":1,"connected":True,"geometry":[coord(A),coord(VIA)]},
                    {"from":1,"to":2,"connected":False,"geometry":[]},
                    {"from":2,"to":3,"connected":True,"geometry":[coord(B),coord(C)]}]})
            with self.assertRaises(RouteLegError):
                find_guided_route(roads(True), [C,B,VIA,A], navigation=navigation)
        start = GeoPoint(A.lat+.00002, A.lon+.0001)
        line = find_guided_route(roads(False), [start,VIA])
        self.assertAlmostEqual(line.points[0].lat, A.lat, places=7)
        self.assertGreater(line.provenance["waypoint_snap_distances_m"][0], 1)

    def test_return_leg_refers_to_the_original_end_and_waypoint(self):
        with TemporaryDirectory() as tmp:
            backend = MapBackend(Path(tmp))
            backend.local_network = roads(True)
            with self.assertRaises(RouteLegError) as caught:
                backend.plan(coord(A), coord(B), roundtrip=True, waypoints=[coord(VIA)])
            details = caught.exception.details
            self.assertEqual((details["direction"], details["failed_leg"]), ("return", 1))
            self.assertEqual([(leg["from"], leg["to"]) for leg in details["legs"]], [(2, 1), (1, 0)])

    def test_osrm_candidate_and_project_bind_the_same_geometry(self):
        default = osrm_route([A,B], 210)
        alternate = osrm_route([A,X,B], 346)
        # Two possible A/B routes, each with one leg. X is a bend on the second.
        alternate["legs"] = [{"steps": alternate["legs"][0]["steps"] + alternate["legs"][1]["steps"]}]
        response = json.dumps({"code":"Ok", "routes":[default,alternate]}).encode()
        with TemporaryDirectory() as tmp, patch.dict("os.environ", {"TRACKWORM_OSRM":"https://example.invalid"}):
            backend = MapBackend(Path(tmp))
            backend.local_elevation = ElevationSource("fixture",{},lambda *_: 48.)
            choices = []
            with (patch("trackbench.backend.online_route.provider_download", return_value=response) as transport,
                  patch("trackbench.backend.pipeline.enrich_route", side_effect=lambda net,r,*_: (net,r))):
                _, routes, _, preview = backend.plan(coord(A), coord(B), alternatives=choices, route_choice=1)
                _, result = backend.build_with_model("route", Path(tmp)/"product", start=coord(A), end=coord(B),
                    route_choice=1, terrain=False, formats=["project"],settings=SceneSettings(vegetation=False))
                selected = routes[0].provenance
                self.assertEqual(preview["features"][0]["properties"]["route_source"], selected)
                raw = load_project(result["outputs"]["project"]["path"])[1]
                self.assertEqual(raw["map"]["features"][0]["properties"]["route_source"], selected)
                self.assertEqual(result["scene"]["source_route_lengths_m"], [346.])
                self.assertEqual([o["choice"] for o in choices], [0,1])
                self.assertEqual(choices[1]["geometry"], [coord(p) for p in (A,X,B)])
                self.assertIn("alternatives=true", transport.call_args.args[0])
                transport.assert_called_once()
                with self.assertRaisesRegex(ValueError, "不可用"):
                    backend.plan(coord(A), coord(B), route_choice=2)

    def test_online_vias_in_each_direction_are_one_complete_legal_request(self):
        responses = [json.dumps({"code":"Ok","routes":[osrm_route(stops, 345)]}).encode()
                     for stops in ([A,VIA,B], [B,VIA,A])]
        with TemporaryDirectory() as tmp, patch.dict("os.environ", {"TRACKWORM_OSRM":"https://example.invalid"}):
            with patch("trackbench.backend.online_route.provider_download", side_effect=responses) as transport:
                _, routes, _, preview = MapBackend(Path(tmp)).plan(coord(A),coord(B),roundtrip=True,waypoints=[coord(VIA)])
                self.assertEqual(transport.call_count, 2)
                self.assertEqual([r.points for r in routes], [(A,VIA,B),(B,VIA,A)])
                self.assertEqual(len(preview["features"][1]["properties"]["waypoints"]), 1)
                for sent, stops in zip(transport.call_args_list, ([A,VIA,B], [B,VIA,A])):
                    self.assertIn(";".join(f"{p.lon:.7f},{p.lat:.7f}" for p in stops), sent.args[0])
                    self.assertIn("radiuses=750%3B750%3B750", sent.args[0])

    def test_latest_preview_cancels_older_client_only(self):
        with TemporaryDirectory() as tmp, make_studio(Path(tmp)/"cache", Path(tmp)/"projects") as server:
            studio = server.studio
            entered, other_ready, release = Event(), Event(), Event()
            old_errors, others = [], []
            def preview(client, revision, signal, results):
                try:
                    with studio._preview_progress({"preview_client":client,"preview_revision":revision}) as p:
                        signal.set()
                        while not release.wait(.02):
                            p.check()
                        p.check()
                    results.append("complete")
                except RequestError as exc:
                    results.append(exc.status)
            older = Thread(target=preview, args=("one",1,entered,old_errors))
            other = Thread(target=preview, args=("two",1,other_ready,others))
            older.start()
            other.start()
            try:
                self.assertTrue(entered.wait(2) and other_ready.wait(2))
                with studio._preview_progress({"preview_client":"one","preview_revision":2}):
                    older.join(2)
                    self.assertEqual(old_errors, [409])
                    self.assertTrue(other.is_alive())
                with self.assertRaises(RequestError):
                    with studio._preview_progress({"preview_client":"one","preview_revision":1}):
                        self.fail("stale request ran")
                with studio._preview_progress({"preview_client":"one","preview_revision":2}) as retry:
                    retry.check()
                    self.assertFalse(studio.cancel_preview({"preview_client":"one","preview_revision":1})["cancelled"])
                    retry.check()
                self.assertFalse(studio.cancel_preview({"preview_client":"one","preview_revision":3})["cancelled"])
                with self.assertRaises(RequestError):
                    with studio._preview_progress({"preview_client":"one","preview_revision":3}):
                        self.fail("aborted request ran after cancellation arrived first")
                self.assertTrue(studio.cancel_preview({"preview_client":"two","preview_revision":1})["cancelled"])
            finally:
                release.set()
                older.join()
                other.join()
            self.assertEqual(others, [409])
