import io
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon, box

from test_road_materials_collision import MeshReader
from test_surface_profiles import HEIGHTS, REGION, network
from trackbench.backend.progress import BuildCancelled
from trackbench.backend.road_markings import MarkingPlan, PAINT_LIFT, _paint_mesh
from trackbench.backend.scene import RoadSection, SceneSettings, build_scene, material_mesh
from trackbench.export import _surfaces, export_obj
from trackbench.kn5 import write_kn5


def generate(roads, mask=None, height=None, shapes=None, progress=None):
    mask = mask if mask is not None else box(-1,-12,101,12)
    mesh = material_mesh(shapes or [mask], height or (lambda x,z: 0.), "1ROAD_L0", "road")
    layer = MarkingPlan("auto")
    layer.ways = {r.way_id: SimpleNamespace(tags=tags) for r,tags in roads}
    paint = layer.for_layer([r for r,_ in roads], mesh, mask, 0, progress)
    return {m.material: m for m in paint}, mesh, layer.stats


def footprint(mesh):
    triangles = np.asarray(mesh.positions)[np.asarray(mesh.triangles)]
    return shapely.union_all(shapely.polygons(triangles[:,:,[0,2]]))


class MarkingTests(unittest.TestCase):
    def test_lane_direction_metric_dashes_edges_and_retraced_way(self):
        road = RoadSection("arterial", LineString([(0,0),(100,0)]), 12., 0)
        tags = {"highway":"primary","lanes":"3","lanes:backward":"1","lanes:forward":"2"}
        paints,_,stats = generate([(road,tags)])
        white, yellow = footprint(paints["paint"]), footprint(paints["paint_yellow"])
        self.assertEqual(stats["tagged_sections"],1)
        self.assertEqual(stats["yellow_triangles"],len(paints["paint_yellow"].triangles))
        self.assertTrue(yellow.covers(Point(50,-2)))
        self.assertTrue(white.covers(Point(51,5.7)))
        self.assertTrue(white.covers(Point(51,-5.7)))
        for x in (1,2.99,10,11.99,19):
            self.assertTrue(white.covers(Point(x,2)), x)
        for x in (3.01,7,12.01,16):
            self.assertFalse(white.covers(Point(x,2)), x)
        one_way,_,_ = generate([(road,{**tags,"oneway":"-1"})])
        self.assertNotIn("paint_yellow",one_way)
        left,_,_ = generate([(road,{**tags,"driving_side":"left"})])
        self.assertTrue(footprint(left["paint_yellow"]).covers(Point(50,2)))
        opposite = RoadSection(road.way_id,road.line.reverse(),12.,0)
        again,_,same = generate([(road,tags),(opposite,tags)])
        self.assertEqual(same,stats)
        self.assertEqual(paints,again)

    def test_directions_follow_original_osm_order_on_reverse_navigation(self):
        from trackbench.backend.osm import RoutePath
        roads = network([("three",[(-125,0),(125,0)],{"lanes":"3","lanes:backward":"1",
                         "lanes:forward":"2","width":"12"})])
        ids = roads.ways[0].nodes
        footprints = []
        for nodes in (ids,ids[::-1]):
            route = RoutePath(nodes,tuple(roads.nodes[n] for n in nodes),("three",),250)
            model,_ = build_scene(REGION,HEIGHTS,network=roads,routes=(route,),mode="route",terrain=False)
            footprints.append(footprint(next(m for m in model.meshes if m.material=="paint_yellow")))
        self.assertLess(footprints[0].symmetric_difference(footprints[1]).area,1e-6)
        # A three-lane estimate inherited from neighbouring OSM ways must also retain that side.
        from test_surface_profiles import FRAME
        from trackbench.backend.scene import layer_of
        untagged = network([("three",[(-125,0),(125,0)],{})])
        mask = box(-126,-7,126,7)
        deck = material_mesh([mask],lambda x,z: 0., "1ROAD_L0","road")
        for points in ([(-125,0),(125,0)],[(125,0),(-125,0)]):
            section = RoadSection("three",LineString(points),12.,0,width_decision=SimpleNamespace(lanes=3))
            plan = MarkingPlan("auto")
            plan.read_network(untagged,[section],FRAME,layer_of)
            yellow = next(m for m in plan.for_layer([section],deck,mask,0) if m.material=="paint_yellow")
            self.assertTrue(footprint(yellow).covers(Point(30,-2)))

    def test_single_lane_surface_and_opt_out_tags(self):
        road = RoadSection("road",LineString([(0,0),(100,0)]),8.,0)
        for tags in ({"lane_markings":"no"}, {"surface":"gravel"}, {"surface":"compacted"},
                     {"highway":"footway"}, {"highway":"track"}, {"highway":"service","service":"driveway"}):
            with self.subTest(tags=tags):
                self.assertEqual(generate([(road,tags)])[0],{})
        single,_,stats = generate([(road,{"lanes":"1"})])
        self.assertEqual(set(single),{"paint"})
        self.assertFalse(footprint(single["paint"]).covers(Point(50,0)))
        self.assertEqual(stats["tagged_sections"],1)
        _,_,inferred = generate([(road,{"highway":"residential"})])
        self.assertEqual(inferred["inferred_sections"],1)
        self.assertIn("练习",inferred["source"])
        design = SimpleNamespace(lanes=3)
        designed = RoadSection("road",road.line,11.,0,width_decision=design)
        projected,_,evidence = generate([(designed,{"highway":"residential"})])
        self.assertTrue(footprint(projected["paint_yellow"]).covers(Point(50,-11/6)))
        self.assertEqual(evidence["inferred_sections"],1)

    def test_tangent_clipping_sliver_cannot_write_a_repeated_vertex(self):
        # Two intersections at x=0 and x=3 nanometres merge at the editable mesh precision.
        triangles = np.array([[[0.,0.,0.],[3e-9,0.,0.],[0.,0.,10.]],
                              [[0.,0.,0.],[0.,0.,10.],[.07,0.,1.]]])
        mesh = _paint_mesh(triangles,"paint",0)
        self.assertEqual(len(mesh.triangles),1)
        self.assertEqual(len(set(mesh.triangles[0])),3)

    def test_real_wutong_mountain_route_roundtrips_project_ac_and_obj(self):
        from zipfile import ZipFile
        from trackbench.backend.products import load_project
        from trackbench.studio.catalog import Sources
        from trackbench.route import GeoPoint
        a,b = (22.5682958,114.1773556),(22.5650853,114.1709102)
        with TemporaryDirectory() as folder:
            root = Path(folder)
            backend = Sources(root/"cache").select(points=[GeoPoint(*a),GeoPoint(*b)])
            model,report = backend.build_with_model("route",root/"build",start=a,end=b,formats=("project","ac","obj"),
                                 settings=SceneSettings(road_environment="mountain",road_profile="smooth",
                                 drive_width_min=6.7,width_compensation=1.25,terrain_step=48.,road_step=6.,
                                 smoothing=54., side_blend=26.))
            loaded,_ = load_project(report["outputs"]["project"]["path"])
            count = lambda m: sum(len(p.triangles) for p in m.meshes if p.material in ("paint","paint_yellow"))
            self.assertGreater(count(model),100)
            self.assertEqual(count(loaded),count(model))
            with ZipFile(report["outputs"]["ac"]["path"]) as package:
                reader = MeshReader(package.read(next(n for n in package.namelist() if n.endswith(".kn5"))))
                self.assertEqual(sum(len(node[1]) for n,node in reader.meshes.items() if n.startswith("MARKING")),
                                 count(model))
            obj = Path(report["outputs"]["obj"]["path"]).read_text("utf-8")
            self.assertIn("usemtl paint\n",obj)

    def test_clipping_on_every_actual_bank_and_slope_triangle(self):
        road = RoadSection("bend",LineString([(0,-2),(30,0),(50,3),(68,9),(90,9)]),8.,0)
        mask = box(0,-7,90,14).difference(box(43,-7,53,1.5))
        cells = [box(x,z,x+8,z+6).intersection(mask) for x in range(0,90,8) for z in range(-7,14,6)]
        height = lambda x,z: 12+np.sin(x*.1)*.22+z*z*.005+.035*x
        paint,mesh,_ = generate([(road,{"lanes":"4"})],mask,height,cells)
        pavement = np.asarray(mesh.positions)[np.asarray(mesh.triangles)]
        deck_faces = shapely.polygons(pavement[:,:,[0,2]])
        deck = shapely.STRtree(deck_faces)
        for coat in paint.values():
            triangles = np.asarray(coat.positions)[np.asarray(coat.triangles)]
            self.assertGreater(len(triangles),20)
            for tri in triangles:
                polygon = Polygon(tri[:,[0,2]])
                self.assertTrue(mask.buffer(2e-7).covers(polygon))
                self.assertGreater(np.cross(tri[1]-tri[0],tri[2]-tri[0])[1],0)
                ids = deck.query(polygon.centroid,predicate="intersects")
                covering = [i for i in ids if deck_faces[i].buffer(2e-7).covers(polygon)]
                self.assertTrue(covering)
                p,q,r = pavement[covering[0]]
                normal = np.cross(q-p,r-p)
                # Check the entire decal face belongs to one pavement plane, including its centre.
                for sample in (*tri,tri.mean(axis=0)):
                    self.assertAlmostEqual(np.dot(normal,sample-p)/normal[1],PAINT_LIFT,places=6)

    def test_same_level_junctions_clear_but_overpass_paint_crosses(self):
        roads = network([("main",[(-110,0),(0,0),(110,0)],{"lanes":"2"}),
                         ("side",[(0,0),(0,80)],{"lanes":"2"}),
                         ("bridge",[(-60,-50),(-60,50)],{"lanes":"2","bridge":"yes"})])
        model,_ = build_scene(REGION,HEIGHTS,network=roads,terrain=False)
        coats = {m.name:footprint(m) for m in model.meshes if m.material in ("paint","paint_yellow")}
        self.assertGreaterEqual(len(coats),4)
        for name,coat in coats.items():
            if name.endswith("_L0"):
                self.assertGreater(coat.distance(Point(0,0)),5.5)
        for level in (0,1):
            self.assertTrue(coats[f"MARKING_YELLOW_L{level}"].buffer(1e-6).covers(Point(-60,0)))

    def test_acute_branch_mouth_is_open_beyond_the_intersection_radius(self):
        main = RoadSection("main",LineString([(0,0),(100,0)]),8.,0)
        ramp = RoadSection("ramp",LineString([(20,0),(100,12)]),7.,0)
        paints,_,_ = generate([(main,{"lanes":"2"}),(ramp,{"lanes":"1"})])
        white = footprint(paints["paint"])
        self.assertFalse(white.covers(Point(43,3.7)))
        self.assertTrue(white.covers(Point(43,-3.7)))

    def test_serialized_colours_are_renderable_nonphysical_and_off_preserves_physics(self):
        roads = network([("main",[(-80,0),(0,0),(80,11)],{"lanes":"4","width":"13"})])
        def build(mode, surface="asphalt"):
            return build_scene(REGION,HEIGHTS,network=roads,terrain=False,
                               settings=SceneSettings(guardrails=True,road_markings=mode,road_material=surface))
        auto,report = build("auto")
        off,disabled = build("off")
        self.assertEqual(tuple(m for m in auto.meshes if m.material not in ("paint","paint_yellow")),off.meshes)
        self.assertEqual(report["guardrail_length_m"],disabled["guardrail_length_m"])
        self.assertEqual((disabled["road_markings"]["white_triangles"],disabled["road_markings"]["yellow_triangles"]),(0,0))
        gravel,_ = build("auto","gravel")
        self.assertFalse(any(m.material in ("paint","paint_yellow") for m in gravel.meshes))
        raw = io.BytesIO()
        write_kn5(auto,{},raw)
        parsed = MeshReader(raw.getvalue())
        total = {"paint":0,"paint_yellow":0}
        for name,(_,faces,flags,material) in parsed.meshes.items():
            if name.startswith("MARKING"):
                key = "paint_yellow" if name.startswith("MARKING_YELLOW") else "paint"
                self.assertEqual(flags,(1,1,1,0))
                self.assertEqual(parsed.materials[material][2],[("txDiffuse",0,key+".dds")])
                self.assertTrue(parsed.textures[key+".dds"].startswith(b"DDS "))
                total[key] += len(faces)
        self.assertEqual(total,{"paint":report["road_markings"]["white_triangles"],
                                "paint_yellow":report["road_markings"]["yellow_triangles"]})
        self.assertNotIn("MARKING",_surfaces(auto.meshes).upper())
        self.assertEqual(_surfaces(auto.meshes),_surfaces(off.meshes))
        with TemporaryDirectory() as folder:
            path = Path(folder)/"road.obj"
            export_obj(auto,path)
            obj = path.read_text(encoding="utf-8").splitlines()
            material = ""
            faces = {key:0 for key in total}
            for line in obj:
                if line.startswith("usemtl "):
                    material = line[7:]
                elif line.startswith("f ") and material in faces:
                    faces[material] += 1
            self.assertEqual(faces,total)
            for key in total:
                self.assertIn("newmtl "+key+"\n",path.with_suffix(".mtl").read_text())
                self.assertTrue(path.with_suffix("."+key+".png").is_file())

    def test_long_route_cancel_while_generating_paint(self):
        class Cancel:
            def __init__(self):
                self.checks = 0
            def check(self):
                self.checks += 1
                if self.checks >= 18:
                    raise BuildCancelled()
        stop = Cancel()
        road = RoadSection("long",LineString([(0,0),(50000,0)]),12.,0)
        with self.assertRaises(BuildCancelled):
            generate([(road,{"lanes":"4"})],box(-1,-7,50001,7),progress=stop)
        self.assertEqual(stop.checks,18)


if __name__ == "__main__":
    unittest.main()
