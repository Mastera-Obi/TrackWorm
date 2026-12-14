import unittest
import numpy as np
from shapely.geometry import LineString
from trackbench.backend.scene import RoadSection
from trackbench.backend.terrain_profile import TerrainProfile


class MountainFitTests(unittest.TestCase):
    def test_motor_scope_keeps_pedestrian_crossing_out_of_driving_mesh(self):
        from test_terrain_roadbed import build
        from trackbench.backend.scene import SceneSettings
        ways = [("main",[(-140,0),(140,0)],{}),
                ("foot",[(0,-34),(0,34)],{"highway":"footway","bridge":"yes"})]
        model, scene = build(ways, lambda x,z:100.)
        self.assertEqual(scene["road_layers"],[0])
        self.assertEqual(scene["bridge_assets"]["footbridges"],1)
        piers = next(m for m in model.meshes if m.name=="TW_BRIDGE_PIERS")
        self.assertTrue(all(abs(z)>5 for x,y,z in piers.positions))
        self.assertGreater(scene["bridge_assets"]["piers"],1)
        _,disabled = build(ways,lambda x,z:100.,SceneSettings(bridge_assets=False))
        self.assertEqual(disabled["bridge_assets"],{})

    def test_dropouts_on_a_sustained_grade(self):
        road = RoadSection("a", LineString([(0,0),(600,0)]), 8, 0)
        for spacing in (1, 3, 6):
            def dem(x,z):
                return 1800 + .09*x - (72 if 202 < x < 242 else 0)
            profile = TerrainProfile([road], dem, spacing)
            y = np.array([profile.height(x,0) for x in range(601)])
            self.assertLess(np.max(np.abs(y - 1800 - .09*np.arange(601))), .5)
            self.assertGreater(profile.repairs, 0)

    def test_distant_boulevard_cannot_flatten_separate_mountain_lanes(self):
        lanes = [RoadSection(str(z),LineString([(0,z),(250,z)]),6.5,0) for z in (0,9)]
        lanes.append(RoadSection("wide",LineString([(0,60),(250,60)]),16,0))
        profile = TerrainProfile(lanes,lambda x,z:100+.09*x+z,2,grade=.16)
        for x in (35,120,205):
            self.assertAlmostEqual(profile.height(x,9)-profile.height(x,0),9.,delta=.1)
        self.assertAlmostEqual(profile.height(205,0)-profile.height(35,0),15.3,delta=.1)

    def test_hairpin_sides_share_a_passable_grade(self):
        road = RoadSection("h",LineString([(0,0),(150,0),(153,3),(150,6),(0,6)]),8,0)
        profile = TerrainProfile([road],lambda x,z: 1400 + z*7,2)
        self.assertLess(abs(profile.height(70,0)-profile.height(70,6)),1.)
        self.assertLess(np.max(abs(np.diff(profile.curves[0][1]))),.55)

    def test_road_to_bridge_uses_repaired_portal(self):
        road = RoadSection("r",LineString([(0,0),(100,0)]),8,0)
        bridge = RoadSection("b",LineString([(100,0),(300,0)]),8,1)
        def dem(x,z):
            return 300 if x==100 else 220.
        ground = TerrainProfile([road],dem,2)
        elevated = TerrainProfile([bridge],dem,2,1,[road,bridge],ground=ground)
        self.assertAlmostEqual(ground.height(100,0),elevated.height(100,0))
        self.assertAlmostEqual(ground.height(100,0),220.)

    def test_parallel_clearance_only_uses_estimated_width(self):
        from trackbench.backend.road_corridor import fit_mountain_clearance, footprints
        from trackbench.backend.scene import SceneSettings
        from trackbench.backend.road_design import resolve_width
        d=resolve_width({"highway":"tertiary","lanes":"2"},SceneSettings(road_environment="mountain"))
        a=RoadSection("a",LineString([(0,0),(240,0)]),8.4,0,True,d)
        b=RoadSection("b",LineString([(60,8),(180,8)]),8.4,0,True,d)
        trimmed,count,warnings=fit_mountain_clearance([a,b],None)
        self.assertEqual((count,warnings),(2,0))
        self.assertEqual([r.width for r in trimmed],[8.4,7.55,8.4,7.55])
        self.assertGreater(footprints(trimmed)[1].distance(footprints(trimmed)[3]),.3)
        self.assertAlmostEqual(sum(r.line.length for r in trimmed),360)
        manual=RoadSection("c",b.line,8.4,0)
        constrained,_,warnings=fit_mountain_clearance([a,manual],8.2)
        self.assertTrue(warnings)
        self.assertEqual(constrained[-1].width,8.4)
        self.assertGreaterEqual(min(r.width for r in constrained),8.2)
        self.assertEqual(fit_mountain_clearance([a,a],None)[1:],(0,0))

    def test_rolling_relief_and_abrupt_crest(self):
        road=RoadSection("hill",LineString([(0,0),(600,0)]),8.4,0)
        def dem(x,z):
            return 300+.06*x+1.55*np.sin(2*np.pi*x/115)+(1.7 if 288<x<297 else 0)
        for spacing in (1,2,4):
            profile=TerrainProfile([road],dem,spacing,grade=.16,mountain=True)
            x=np.arange(601)
            deck=np.array([profile.height(float(s),0) for s in x])
            self.assertGreater(np.ptp((deck-.06*x)[120:240]),2.0)
            self.assertLess(np.max(np.abs(np.diff(deck,2))),.012)
            self.assertLess(np.max(np.abs(np.diff(deck))),.17)

    def test_selected_grade_limits_a_long_ramp(self):
        road = RoadSection("a",LineString([(0,0),(300,0)]),8,0)
        profile = TerrainProfile([road],lambda x,z:600+.22*x,2,grade=.14)
        y = [profile.height(x,0) for x in range(301)]
        self.assertLessEqual(max(np.diff(y)),.14001)
        self.assertGreater(y[-1]-y[0],40)
