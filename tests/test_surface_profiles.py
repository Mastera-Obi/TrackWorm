"""Cross-sections, stacked decks, material round-trips and their AC collision keys."""

from configparser import ConfigParser
from hashlib import sha256
from math import sin
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from trackbench.backend.elevation import ElevationSource
from trackbench.backend.geography import Bounds
from trackbench.backend.osm import RoadNetwork, RoadWay, RoutePath
from trackbench.backend.products import export_products, load_project
from trackbench.backend.scene import SceneSettings, build_scene
from trackbench.backend.scenery import GroundTriangles
from trackbench.kn5 import surface_dds, surface_png
from trackbench.geometry import Settings, build_track
from trackbench.materials import GROUND_MATERIALS, ROAD_MATERIALS
from trackbench.route import GeoPoint, Route, load_route
from trackbench.studio.server import _import_model
from trackbench.studio.preview import BATCH, HEADER, write_preview


REGION = Bounds(39.9975, 9.996, 40.0025, 10.004)
FRAME = REGION.frame()


def network(records):
    points, ways = {}, []
    for label, line, tags in records:
        ids = []
        for x, z in line:
            ident = f"{x}/{z}"
            points[ident] = FRAME.to_wgs84(x, z)
            ids.append(ident)
        ways.append(RoadWay(label, tuple(ids), {"highway": "residential", "width": "7", **tags}))
    return RoadNetwork(points, tuple(ways), "Synthetic OSM")


def elevation(lat, lon):
    x, z = (lon-FRAME.lon)*FRAME.east_scale, (FRAME.lat-lat)*FRAME.north_scale
    return 50 + x*.06 + z*.065 + 10*sin(x/27) + 2.5*sin(z/13)


HEIGHTS = ElevationSource("Synthetic mountains", {}, elevation)


class SurfaceTests(unittest.TestCase):
    def test_new_gpx_preserves_measured_climb_and_explicit_flat_mode_remains_available(self):
        with TemporaryDirectory() as temp:
            file = Path(temp)/"hill.gpx"
            points = [FRAME.to_wgs84(x,0) for x in (-175,0,175)]
            heights = (90,160,125)
            rows = "".join(f'<trkpt lat="{p.lat}" lon="{p.lon}"><ele>{h}</ele></trkpt>'
                           for p,h in zip(points,heights))
            file.write_text("<gpx><trk><trkseg>"+rows+"</trkseg></trk></gpx>",encoding="utf-8")
            model, meta = _import_model(file,file.name,(),None)
            info = meta["scene"]
            self.assertGreater(max(p[1] for p in model.meshes[0].positions)-min(p[1] for p in model.meshes[0].positions),60)
            self.assertEqual(info["road_profile"],"terrain")
            self.assertEqual(info["source_elevation_range_m"],[90,160])
            self.assertEqual([v[1] for v in info["source_elevation_profile_m"]],list(heights))
            self.assertAlmostEqual(heights[0],model.centerline[0][1]+info["elevation_datum_m"])
            estimated = next(m for m in model.meshes if m.material=="terrain")
            self.assertGreater(max(p[1] for p in estimated.positions)-min(p[1] for p in estimated.positions),20)
            class Tile:
                def sample(self,lat,lon):
                    return 150+(FRAME.lat-lat)*FRAME.north_scale*.25
            route=load_route(file)
            actual=build_track(route,Settings(closed=False,guardrails=True),(Tile(),),flat=True)
            deck=actual.centerline[0][1]
            for rail in [m for m in actual.meshes if m.material=="rail"]:
                self.assertAlmostEqual(max(p[1] for p in rail.positions),deck+.89)
            ground=GroundTriangles(next(m for m in actual.meshes if m.material=="terrain"),12)
            self.assertAlmostEqual(ground.height(100,5),deck,places=5)
            self.assertAlmostEqual(ground.height(100,43),150+43*.25-90,delta=.04)
            old=build_track(route,Settings(closed=False,terrain=False))
            self.assertGreater(max(p[1] for p in old.centerline)-min(p[1] for p in old.centerline),60)

    def test_raw_gps_height_separated_crossing_has_specific_diagnostic(self):
        points=[]
        for x,z,y in ((-100,-60,0),(100,60,0),(130,110,2),(120,145,5),(70,170,8),
                      (-55,170,11),(-110,145,13),(-125,110,14),(-100,60,15),(100,-60,15)):
            p=FRAME.to_wgs84(x,z)
            points.append(GeoPoint(p.lat,p.lon,y))
        route=Route("grade-separated path",tuple(points),"GPS")
        settings=Settings(closed=False,terrain=False)
        self.assertGreater(build_track(route,settings).length,400)
        with self.assertRaisesRegex(ValueError,"上下层重叠"):
            build_track(route,settings,flat=True)

    def test_explicit_flat_and_shared_round_trip(self):
        road = network([("a", [(-150,0),(-40,0),(20,25),(150,7)], {})])
        ids = road.ways[0].nodes
        points = tuple(road.nodes[i] for i in ids)
        paths = (RoutePath(ids, points, ("a",)*3, 310), RoutePath(ids[::-1], points[::-1], ("a",)*3, 310))
        model, scene = build_scene(REGION, HEIGHTS, network=road, routes=paths, mode="roundtrip",
                                   settings=SceneSettings(road_profile="flat",guardrails=True))
        pavement, ground, rail = (next(m for m in model.meshes if m.material == key)
                                  for key in ("road", "terrain", "rail"))
        heights = {y for _, y, _ in pavement.positions}
        self.assertEqual(len(heights), 1)
        y, = heights
        self.assertEqual({p[1] for layout in scene["layouts"].values() for p in layout["centerline"]}, {y})
        self.assertAlmostEqual(max(p[1] for p in rail.positions)-y, .88)
        self.assertGreater(max(p[1] for p in ground.positions)-min(p[1] for p in ground.positions), 20.)
        terrain = GroundTriangles(ground, 24)
        for x in (-120,-85,-65):
            self.assertAlmostEqual(terrain.height(x, 4.45), y, places=6)
            self.assertAlmostEqual(terrain.height(x, -4.45), y, places=6)
        self.assertEqual(scene["road_profile"],"flat")

        smooth, details = build_scene(REGION, HEIGHTS, network=road, routes=paths, mode="roundtrip",
                                      settings=SceneSettings(road_profile="smooth"))
        a, b = (details["layouts"][k]["centerline"] for k in ("outbound", "return"))
        self.assertEqual(len(a),len(b))
        for left, right in zip(a,reversed(b)):
            for axis in range(3):
                self.assertAlmostEqual(left[axis],right[axis],places=8)
        self.assertGreater(max(p[1] for p in a)-min(p[1] for p in a),5)
        for p,q,s,t in zip(a,a[1:],smooth.distances,smooth.distances[1:]):
            self.assertLessEqual(abs(q[1]-p[1])/(t-s),.080001)

    def test_bridge_and_open_tunnel_keep_their_crossing_clear(self):
        for tag, level in (("bridge",1),("tunnel",-1)):
            with self.subTest(tag=tag):
                roads = network([("through",[(-150,0),(150,0)],{}),
                                 ("approach",[(0,-170),(0,-70)],{}),
                                 ("crossing",[(0,-70),(0,70)],{tag:"yes"}),
                                 ("exit",[(0,70),(0,170)],{})])
                for profile in ("flat","smooth"):
                    model, scene = build_scene(REGION,HEIGHTS,network=roads,
                                               settings=SceneSettings(road_profile=profile))
                    levels = {m.name:GroundTriangles(m,12) for m in model.meshes}
                    road = levels["1ROAD_L0"].height
                    structure = levels[f"1ROAD_L{level}"].height
                    for x in (-2.,0.,2.):
                        for z in (-2.,0.,2.):
                            self.assertAlmostEqual((structure(x,z)-road(x,z))*level,4.5,delta=.012)
                    self.assertIsNone(levels["1GRASS_TERRAIN"].height(0., 0.))
                    self.assertAlmostEqual(road(0,-72),structure(0,-65),delta=.6)
                    self.assertEqual(scene["layer_height_m"],4.5)

    def test_materials_in_all_exports_and_standalone_obj_bundle(self):
        roads = network([("one",[(-95,0),(95,0)],{})])
        keys = [*ROAD_MATERIALS.values(),*GROUND_MATERIALS.values()]
        self.assertTrue({"road","terrain","road_gravel","road_concrete","ground_earth","ground_rock"} <= set(keys))
        self.assertEqual(len({sha256(surface_dds(k)).digest() for k in keys}),len(keys))
        self.assertEqual(len({sha256(surface_png(k)).digest() for k in keys}),len(keys))
        with TemporaryDirectory() as directory:
            dest = Path(directory)
            model, reports = build_scene(REGION,HEIGHTS,network=roads,
                                           settings=SceneSettings(road_material="gravel",ground_material="rock"))
            result = export_products(model,dest,{"scene":reports},track_id="gravel")
            restored,_ = load_project(Path(result["project"]["path"]))
            self.assertEqual([m.material for m in restored.meshes],["road_gravel","ground_rock"])
            with ZipFile(result["ac"]["path"]) as ac:
                ini = ConfigParser()
                ini.read_string(ac.read("content/tracks/gravel/data/surfaces.ini").decode())
                data = {ini[s]["KEY"]:(ini[s].getfloat("FRICTION"),ini[s].getboolean("IS_VALID_TRACK")) for s in ini.sections()}
                self.assertEqual(data,{"GRAVEL":(.76,True),"ROCK":(.82,False)})
                kn5=ac.read("content/tracks/gravel/gravel.kn5")
                self.assertIn(b"1GRAVEL_000",kn5)
                self.assertIn(b"1ROCK_001",kn5)
                self.assertIn(surface_dds("road_gravel"),kn5)
            with ZipFile(result["obj_bundle"]["path"]) as bundle:
                self.assertEqual(set(bundle.namelist()),set(result["obj_bundle"]["files"]))
                self.assertIn(b"mtllib gravel.mtl",bundle.read("gravel.obj"))
                self.assertIn(b"usemtl road_gravel",bundle.read("gravel.obj"))
                self.assertIn(b"map_Kd gravel.ground_rock.png",bundle.read("gravel.mtl"))
                self.assertEqual(bundle.read("gravel.ground_rock.png"),surface_png("ground_rock"))
            fbx=Path(result["fbx"]["path"]).read_bytes()
            self.assertIn(surface_png("road_gravel"),fbx)
            self.assertIn(surface_png("ground_rock"),fbx)
            view=dest/"model.twview"
            write_preview(model,view)
            blob=view.read_bytes()
            self.assertEqual({BATCH.unpack_from(blob,HEADER.size+BATCH.size*i)[-1] for i in range(2)}, {7,9})


if __name__ == "__main__":
    unittest.main()
