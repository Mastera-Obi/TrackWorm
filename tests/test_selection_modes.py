"""Offline acceptance cases for map selection, guided driving and route corridors."""

import math
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from shapely import covered_by, polygons
from shapely.geometry import LineString, Point

from trackbench.backend.elevation import ElevationSource, _pixel_position, _plan_tiles
from trackbench.backend.geography import Bounds, LocalFrame
from trackbench.backend.osm import RoadNetwork, RoadWay, RoutePath
from trackbench.backend.pipeline import MapBackend
from trackbench.backend.products import load_project
from trackbench.backend.scene import SceneSettings, network_sections
from trackbench.backend.selection import SelectionArea, build_coverage, clip_network, metric_coverage
from trackbench.route import GeoPoint


FRAME = LocalFrame(40,10)


def geo(x,z):
    p = FRAME.to_wgs84(x,z)
    return [p.lat,p.lon]


def ring(*points):
    return [geo(*p) for p in points]


U = ring((-160,-135),(160,-135),(160,130),(50,130),(50,-25),(-50,-25),(-50,130),(-160,130))
HOLE = [ring((-160,-135),(160,-135),(160,130),(-160,130)),
        ring((-50,-25),(50,-25),(50,90),(-50,90))]


def road_map(*records):
    nodes, ways = {}, []
    for key,points,tags in records:
        ids = []
        for point in points:
            node = str(point)
            nodes[node] = FRAME.to_wgs84(*point)
            ids.append(node)
        ways.append(RoadWay(key,tuple(ids),{"highway":"residential","name":key,**tags}))
    return RoadNetwork(nodes,tuple(ways),"Local test roads")


ROADS = road_map(("across",[(-145,65),(-110,65),(110,65),(145,65)],{"width":"2.7","highway":"service"}),
                 ("bend",[(-110,65),(-110,-90),(110,-90),(110,65)],{}),
                 ("side",[(110,-90),(145,-115)],{}),
                 ("path",[(-135,-120),(-135,-40)],{"highway":"footway"}))


class SelectionModes(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.backend = MapBackend(self.root)
        self.backend.local_network = ROADS
        self.backend.local_elevation = ElevationSource("test",{},lambda lat,lon: 53.)

    def test_concavity_holes_disconnected_sides_and_ordered_waypoints(self):
        for polygon in (U,HOLE):
            selected = SelectionArea.from_polygon(polygon)
            clipped = clip_network(ROADS,selected)
            fragments = [w for w in clipped.ways if w.id=="across"]
            self.assertEqual(len(fragments),2)
            self.assertTrue(set(fragments[0].nodes).isdisjoint(fragments[1].nodes))
            with patch("trackbench.backend.pipeline.plan_online", side_effect=AssertionError("unexpected navigation")):
                _,paths,_,preview = self.backend.plan(geo(-105,65),geo(105,65),polygon=polygon,
                                                       route_mode="manual",roundtrip=True,
                                                       waypoints=[geo(-110,-75),geo(110,-75)])
            self.assertEqual(len(paths),1)
            self.assertEqual(len(preview["features"][0]["properties"]["waypoints"]),2)
            line = LineString([(p.lon,p.lat) for p in paths[0].points])
            self.assertTrue(selected.shape.buffer(1e-11).covers(line))
            self.assertGreater(paths[0].length_m,510)
            with self.assertRaisesRegex(ValueError,"所选区域内"):
                self.backend.plan(geo(-105,65),geo(105,65),polygon=polygon,route_mode="manual",waypoints=[geo(0,10)])

        self.backend.local_network = road_map(("cross",[(-145,65),(145,65)],{}),
                                             ("bridge",[(-110,-90),(-110,120)],{"bridge":"yes"}))
        with self.assertRaisesRegex(ValueError,"不连通"):
            self.backend.plan(geo(-140,65),geo(140,65),polygon=U,route_mode="manual")
        with self.assertRaisesRegex(ValueError,"不连通"):
            self.backend.plan(geo(-140,65),geo(-110,-85),polygon=U,route_mode="manual")

    def test_free_roam_and_guided_area_keep_branches_widths_and_all_meshes_in_boundary(self):
        options = SceneSettings(vegetation=True,guardrails=True,terrain_step=32)
        for label,guide in (("free_roam",{}),("area_with_route",{"start":geo(-105,65),"end":geo(105,65),
                                                               "waypoints":[geo(-110,-75)]})):
            model,report = self.backend.build_with_model("area",self.root/label,polygon=U,road_scope="all",
                                                       settings=options,formats=["project"],**guide)
            saved,metadata = load_project(report["outputs"]["project"]["path"])
            roads = metadata["road_network"]["features"]
            self.assertEqual({f["properties"]["name"] for f in roads},{"across","bend","side"})
            self.assertTrue(all(f["properties"]["width_m"]==2.7 for f in roads if f["properties"]["name"]=="across"))
            self.assertEqual(saved.centerline,model.centerline)
            self.assertEqual(metadata["scene"]["drive_mode"],label)
            self.assertEqual(metadata["scene"]["polygon"],U)
            self.assertGreater(metadata["scene"]["network_length_m"],650)
            self.assertGreater(metadata["scene"]["vegetation_count"],0)
            self.assertGreater(metadata["scene"]["guardrail_length_m"],0)
            self.assertNotIn("drive_layouts",metadata)
            extent = metric_coverage(metadata["scene"]).buffer(.001)
            for mesh in model.meshes:
                vertices = [(x,z) for x,_,z in mesh.positions]
                self.assertTrue(all(covered_by(polygons([[vertices[i] for i in tri] for tri in mesh.triangles]),extent)),
                                mesh.name)
            self.assertTrue(extent.covers(LineString([(x,z) for x,_,z in model.centerline])))
            if guide:
                self.assertGreater(model.length,510)
                self.assertGreater(metadata["scene"]["network_length_m"],model.length)
        selection = SelectionArea.from_polygon(U)
        for options,expected in ((SceneSettings(drive_width_min=9),9),(SceneSettings(drive_width_min=9,road_width=4),4),
                                 (SceneSettings(drive_width_min=0),2.7)):
            widths = {s.way_id:s.width for s in network_sections(ROADS,FRAME,selection.metric(FRAME),options,"all")}
            self.assertEqual((widths["across"],widths["path"]),(expected,1.5))

    def test_route_only_preserves_direction_and_terrain_only_roundtrips(self):
        points = {"start":geo(-110,65),"end":geo(110,65),"waypoints":[geo(-110,-75)]}
        model,report = self.backend.build_with_model("roundtrip",self.root/"route",polygon=U,route_mode="manual",
                                                     formats=["project"],**points)
        _,meta = load_project(report["outputs"]["project"]["path"])
        self.assertEqual(meta["scene"]["mode"],"route")
        self.assertEqual({f["properties"]["name"] for f in meta["road_network"]["features"]},{"bend"})
        self.assertEqual(len(report["scene"]["route_lengths_m"]),1)
        self.assertAlmostEqual(report["scene"]["route_lengths_m"][0],model.length,places=2)
        report = self.backend.build("terrain",self.root/"terrain",polygon=HOLE,formats=["project"])
        model,meta = load_project(report["outputs"]["project"]["path"])
        self.assertEqual(model.centerline,())
        self.assertEqual(model.distances,(0.,))
        self.assertEqual(meta["road_network"]["features"],[])
        with self.assertRaises(ValueError):
            SelectionArea.from_polygon(ring((-2,-2),(2,2),(2,-2),(-2,2)))

    def test_corridor_follows_bends_holes_and_dem_budget_uses_longest_direction(self):
        def route(points,length):
            geo_points = tuple(FRAME.to_wgs84(x,z) for x,z in points)
            return RoutePath(tuple(str(i) for i in range(len(points))),geo_points,("road",)*(len(points)-1),length)
        a=route([(0,0),(0,6000),(6000,6000)],12000)
        b=route([(6000,6000),(6000,0),(0,0)],12000)
        bounds=Bounds.around(a.points+b.points,210)
        extent,geo_shape,report=build_coverage(bounds,None,[a,b],"roundtrip",SceneSettings())
        self.assertEqual(report["mode"],"corridor")
        self.assertGreater(report["bounding_area_m2"],report["area_m2"]*4)
        frame=bounds.frame()
        for x,z in ((0,3000),(6000,3000),(3000,0),(3000,6000)):
            self.assertTrue(extent.covers(Point(*frame.to_xz(FRAME.to_wgs84(x,z)))))
        self.assertFalse(extent.covers(Point(*frame.to_xz(FRAME.to_wgs84(3000,3000)))))
        zoom,tiles = _plan_tiles(bounds.as_tuple(),24,15,geo_shape)
        self.assertLessEqual(len(tiles),24)
        for point in a.points+b.points:
            px,py=_pixel_position(point.lat,point.lon,256*2**zoom)
            self.assertTrue(all((zoom,x//256,y//256) in tiles for x in (math.floor(px),math.ceil(px))
                               for y in (math.floor(py),math.ceil(py))))
        small=route([(0,0),(4000,0)],6000)
        self.assertEqual(build_coverage(bounds,None,[small,small],"roundtrip",SceneSettings())[2]["mode"],"full")
        self.assertEqual(build_coverage(bounds,None,[a,b],"area",SceneSettings())[2]["mode"],"full")

    def test_rounded_deck_and_saved_driving_line_share_the_corner_and_t_junction(self):
        self.backend.local_network = road_map(
            ("entry",[(-120,0),(0,0)],{}), ("turn",[(0,0),(0,-110),(105,-110)],{}),
            ("side",[(0,-110),(-85,-110)],{}))
        area = ring((-160,-150),(140,-150),(140,80),(-160,80))
        model,report = self.backend.build_with_model("area",self.root/"turn",polygon=area,
                        start=geo(-100,0),end=geo(90,-110),formats=["project"])
        _,meta = load_project(report["outputs"]["project"]["path"])
        frame = Bounds(*meta["scene"]["bounds"]).frame()
        def here(x,z):
            return Point(*frame.to_xz(FRAME.to_wgs84(x,z)))
        axis = LineString([(x,z) for x,_,z in model.centerline])
        self.assertGreater(axis.distance(here(0,0)),.1)
        self.assertLess(axis.distance(here(0,0)),3.2)
        self.assertLess(axis.distance(here(0,-110)),.00001)
        relevant = [p for p in axis.coords if Point(p).distance(here(0,0))<20]
        self.assertGreater(len(relevant),12)
        angles = []
        for p,q in zip(relevant,relevant[1:]):
            angles.append(math.atan2(q[1]-p[1],q[0]-p[0]))
        self.assertLess(max(abs(math.remainder(b-a,2*math.pi)) for a,b in zip(angles,angles[1:])),math.radians(12))
        for mesh_way in meta["road_network"]["features"]:
            coords=mesh_way["geometry"]["coordinates"]
            xy=[frame.to_xz(GeoPoint(lat,lon)) for lon,lat in coords]
            if mesh_way["properties"]["name"]=="side":
                self.assertLess(LineString(xy).distance(here(0,-110)),.00001)
            if mesh_way["properties"]["name"]=="turn":
                self.assertLess(abs(LineString(xy).distance(here(0,0))-axis.distance(here(0,0))),.001)

    def test_long_route_build_compiles_only_the_bent_corridor(self):
        pts = [(0,0),(0,5300),(5600,5300)]
        self.backend.local_network=road_map(("mountain",pts,{}))
        self.backend.local_elevation=ElevationSource("test",{},lambda lat,lon: 20.)
        model,report=self.backend.build_with_model("route",self.root/"long",start=geo(*pts[0]),end=geo(*pts[-1]),
                        settings=SceneSettings(terrain_step=80,road_step=20,vegetation=True,vegetation_density=1),
                        formats=["project"])
        _,meta=load_project(report["outputs"]["project"]["path"])
        scene=meta["scene"]
        self.assertEqual(scene["coverage"]["mode"],"corridor")
        self.assertGreater(scene["coverage"]["longest_route_m"],10000)
        self.assertLess(scene["coverage"]["area_m2"],scene["coverage"]["bounding_area_m2"]*.14)
        extent=metric_coverage(scene).buffer(.001)
        frame=Bounds(*scene["bounds"]).frame()
        self.assertFalse(extent.covers(Point(*frame.to_xz(FRAME.to_wgs84(2800,2650)))))
        for mesh in model.meshes:
            self.assertTrue(all(extent.covers(Point(x,z)) for x,_,z in mesh.positions),mesh.name)
