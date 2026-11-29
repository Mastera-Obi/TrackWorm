from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union

from trackbench.backend.scene import RoadHeights, RoadSection, SceneSettings, build_scene
from trackbench.backend.scenery import build_guardrails, GroundTriangles
from trackbench.backend.geography import Bounds
from trackbench.geometry import Mesh
from trackbench.studio.sample import sample_backend


class SceneryTests(unittest.TestCase):
    def test_junction_open_and_no_barriers_on_walkway_or_tunnel(self):
        extent = box(-50, -50, 50, 50)
        roads = [RoadSection("1", LineString([(-48,0),(48,0)]), 8, 0),
                 RoadSection("2", LineString([(0,-48),(0,48)]), 8, 0)]
        walk = RoadSection("3", LineString([(-40,20),(-20,20)]), 3, 0, False)
        layers = {0: [*roads, walk], -1: roads}
        mask = unary_union([r.line.buffer(r.width / 2) for r in layers[0]])
        profile = RoadHeights(layers[0], lambda x, z: 10, SceneSettings(), {})
        mesh, length = build_guardrails(extent, layers, {0: mask}, {0: profile})
        self.assertGreater(length, 260)
        self.assertLess(length, 350)
        self.assertTrue(all(not mask.contains(Point(x, z)) for x, _, z in mesh.positions))
        self.assertTrue(all(min(r.line.distance(Point(x, z)) for r in roads) < 5.2
                            for x, _, z in mesh.positions))

    def test_canopy_and_trunks_are_repeatable_and_disappear_when_disabled(self):
        b = Bounds(22.5687, 114.1888, 22.5711, 114.1913)
        with TemporaryDirectory() as directory:
            backend = sample_backend(Path(directory))
            kwargs = dict(network=backend.network(b), mode="area", road_scope="all")
            elevation = backend.elevation(b)
            model, report = build_scene(b, elevation, settings=SceneSettings(), **kwargs)
            self.assertEqual((report["vegetation_count"], report["guardrail_length_m"]), (0, 0))
            self.assertFalse({"vegetation", "bark", "rail"} & {m.material for m in model.meshes})
            opts = SceneSettings(vegetation=True)
            one, stats = build_scene(b, elevation, settings=opts, **kwargs)
            two, _ = build_scene(b, elevation, settings=opts, **kwargs)
            self.assertEqual(one.meshes, two.meshes)
            self.assertGreater(stats["vegetation_count"], 0)
            ground, trunk = (next(m for m in one.meshes if m.material == name) for name in ("terrain", "bark"))
            height = GroundTriangles(ground, 25).height
            for n in range(stats["vegetation_count"]):
                roots = trunk.positions[n * 8:n * 8 + 4]
                x, z = (sum(p[i] for p in roots) / 4 for i in (0, 2))
                self.assertAlmostEqual(roots[0][1] + .16, height(x, z), delta=.3)

    def test_elevation_at_triangle_edges_and_outside(self):
        points = ((0,4,0), (0,10,6), (6,10,0))
        surface = GroundTriangles(Mesh("floor", "terrain", points, ((0,1,2),), (), ()), 2)
        self.assertAlmostEqual(surface.height(2, 2), 8)
        self.assertEqual(surface.height(0, 6), 10)
        self.assertIsNone(surface.height(6, 6))


if __name__ == "__main__":
    unittest.main()
