"""Check design widths against the actual surface triangles and their recorded source."""

import unittest

from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

from trackbench.backend.elevation import ElevationSource
from trackbench.backend.geography import Bounds
from trackbench.backend.osm import RoadNetwork, RoadWay
from trackbench.backend.road_design import resolve_width
from trackbench.backend.scene import SceneSettings, build_scene


class WidthTests(unittest.TestCase):
    def test_precedence_units_and_minimum(self):
        tags = {"highway": "residential", "lanes": "4", "est_width": "9",
                "width": "8", "width:carriageway": "20 ft"}
        auto = SceneSettings(width_compensation=1.6)
        tagged = resolve_width(tags, auto)
        self.assertEqual((tagged.source, tagged.factor, tagged.minimum_applied), ("osm_width", 1, False))
        self.assertAlmostEqual(tagged.metres, 6.096)
        self.assertAlmostEqual(resolve_width({**tags, "width:carriageway": "20' 6\""}, auto).metres, 6.2484)
        self.assertEqual(resolve_width(tags, auto, minimum=7).metres, 7)
        self.assertTrue(resolve_width(tags, auto, minimum=7).minimum_applied)
        explicit = resolve_width(tags, SceneSettings(road_width=4.5), minimum=7)
        self.assertEqual((explicit.source, explicit.metres), ("manual", 4.5))
        self.assertEqual(resolve_width({"highway": "footway"}, auto, minimum=7).metres, 1.5)

    def test_mountain_playable_width_preserves_measurements(self):
        tags = {"highway":"residential","oneway":"yes"}
        opts = SceneSettings(road_environment="mountain")
        self.assertEqual(resolve_width(tags, opts).metres,6.5)
        self.assertEqual(resolve_width({"highway":"tertiary","oneway":"yes"},opts).metres,7.)
        self.assertEqual(resolve_width({"highway":"tertiary","lanes":"3"},opts).metres,11.9)
        from trackbench.backend.road_markings import _stripe_plan
        main=resolve_width({"highway":"residential"},opts)
        self.assertEqual(main.paved_margin,.7)
        lines=_stripe_plan({"highway":"residential"},main.metres,main.lanes,main.paved_margin)
        self.assertEqual([line[0] for line in lines],[-3.5,3.5,0.])
        self.assertEqual(resolve_width({**tags,"width":"5.7"},opts).paved_margin,0.)
        self.assertEqual(resolve_width({**tags,"lanes":"1"}, opts).metres,6.5)
        self.assertEqual(resolve_width({**tags,"width":"5.7"}, opts).metres,5.7)
        self.assertEqual(resolve_width({**tags,"width":"5.7"}, opts,9).metres,9)
        self.assertEqual(resolve_width(tags,opts,0).metres,6.5)
        self.assertEqual(resolve_width(tags, SceneSettings(road_width=5,road_environment="mountain"),9).metres,5)

    def test_relative_mountain_width(self):
        from trackbench.studio.server import _scene_settings
        main = {"highway": "tertiary", "lanes": "2"}
        for delta in (-1,0,1):
            cfg = _scene_settings({"mountain_bias":delta, "road_environment":"mountain"}, "route")
            self.assertEqual(resolve_width(main, cfg).metres, 8.4+delta)
            self.assertEqual(resolve_width({"highway":"residential","oneway":"yes"},cfg).metres,6.5+delta)
            self.assertEqual(resolve_width({**main,"width":"6.8"},cfg).metres,6.8)
            self.assertEqual(resolve_width({**main,"est_width":"7.1"},cfg).metres,7.1)
            self.assertEqual(resolve_width(main,cfg,10).metres,10)
        for invalid in (True, 2, -3, .5):
            with self.assertRaises(ValueError):
                SceneSettings(mountain_bias=invalid)

    def test_estimates_and_overrides(self):
        tags = {"highway": "residential", "lanes": "2"}
        for mode, expected in (("auto", 8.5), ("urban", 8.5), ("rural", 7.0), ("mountain", 8.4)):
            result = resolve_width(tags, SceneSettings(road_environment=mode))
            self.assertEqual((result.source, result.lanes, result.metres), ("lanes", 2, expected))
        estimated = resolve_width({**tags, "width": "5;8", "est_width": "7.5"}, SceneSettings())
        self.assertEqual((estimated.source, estimated.metres), ("osm_estimate", 7.5))
        self.assertEqual(resolve_width(tags, SceneSettings(width_compensation=1)).metres, 6.5)
        self.assertEqual(resolve_width({**tags, "lanes": "1;2"}, SceneSettings()).source, "road_class")
        for value in (0, .99, 1.61, True, float("nan")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                SceneSettings(width_compensation=value)

    def test_width_measured_through_exportable_mesh(self):
        bounds = Bounds(39.9994, 9.9985, 40.0006, 10.0015)
        frame = bounds.frame()
        nodes = {str(x): frame.to_wgs84(x, 0) for x in (-80, 80)}
        way = RoadWay("1", tuple(nodes), {"highway": "residential", "lanes": "2"})
        network = RoadNetwork(nodes, (way,), "fixture")
        heights = ElevationSource("test", {}, lambda lat, lon: 100.)
        models = []
        for factor, desired in ((1., 6.5), (None, 8.5)):
            model, scene = build_scene(bounds, heights, network=network, terrain=False,
                                       settings=SceneSettings(width_compensation=factor))
            deck = next(m for m in model.meshes if m.name == "1ROAD_L0")
            triangles = [Polygon([(deck.positions[i][0], deck.positions[i][2]) for i in ids])
                         for ids in deck.triangles]
            section = unary_union(triangles).intersection(LineString([(0, -40), (0, 40)]))
            self.assertAlmostEqual(section.length, desired, places=4)
            self.assertEqual(scene["road_widths"]["sources"], {"lanes": 1})
            properties = scene["road_network"]["features"][0]["properties"]
            self.assertEqual((properties["width_m"], properties["base_width_m"]), (desired, 6.5))
            models.append(scene)
        self.assertEqual(models[0]["network_length_m"], models[1]["network_length_m"])

    def test_city_class_direction_and_tagged_lanes(self):
        auto = SceneSettings()
        cases = [
            ({"highway":"secondary"}, "road_class", 4, 15.),
            ({"highway":"primary"}, "road_class", 6, 22.),
            ({"highway":"secondary","oneway":"yes"}, "road_class", 2, 8.),
            ({"highway":"secondary","lanes:forward":"2","lanes:backward":"1"}, "lanes", 3, 11.5),
            ({"highway":"secondary","lanes":"4","width:lanes":"3|3.25|3.25|3"}, "osm_lane_widths", 4, 12.5),
            ({"highway":"primary","width:lanes:forward":"3|3.5","width:lanes:backward":"3.25"}, "osm_lane_widths", 3, 9.75),
            ({"highway":"primary","oneway":"-1","lanes:backward":"3"}, "lanes", 3, 11.5),
            ({"highway":"secondary","lanes":"4","width:lanes":"3.5||3.5"}, "lanes", 4, 15.),
            ({"highway":"residential","width":"3.1"}, "osm_width", None, 3.1),
            ({"highway":"residential","width":"4.2","source:width":"estimated"}, "osm_estimate", None, 4.2),
            ({"highway":"secondary","zone:traffic":"CN:rural"}, "road_class", 2, 7.),
        ]
        for tags, source, lanes, width in cases:
            with self.subTest(tags=tags):
                result=resolve_width(tags, auto, near_houses=True)
                self.assertEqual((result.source,result.lanes,result.metres),(source,lanes,width))

    def test_missing_section_tapers_between_connected_surveys_and_ignores_parallel_road(self):
        bounds = Bounds(39.9992, 9.9975, 40.0008, 10.0025)
        frame = bounds.frame()
        nodes = {str(x): frame.to_wgs84(x,0) for x in (-160,-60,60,160)}
        nodes.update({str(x)+"p":frame.to_wgs84(x,14) for x in (-60,60)})
        tags = {"name":"山海路","highway":"residential","lanes":"2"}
        ways = (RoadWay("west",("-160","-60"),{**tags,"width":"8"}),
                RoadWay("gap",("-60","60"),tags), RoadWay("east",("60","160"),{**tags,"width":"12"}),
                RoadWay("parallel",("-60p","60p"),{**tags,"width":"24"}))
        heights=ElevationSource("test",{},lambda lat,lon:0.)
        model,scene=build_scene(bounds,heights,network=RoadNetwork(nodes,ways,"fixture"),terrain=False)
        features=[f["properties"] for f in scene["road_network"]["features"] if f["properties"]["osm_way_id"]=="gap"]
        self.assertTrue(all(p["width_source"]=="neighbor_width" and p["width_anchor_osm_way_ids"]==["west","east"] for p in features))
        self.assertLess(features[0]["width_m"],features[-1]["width_m"])
        deck=next(m for m in model.meshes if m.name=="1ROAD_L0")
        surface=unary_union([Polygon([(deck.positions[i][0],deck.positions[i][2]) for i in tri]) for tri in deck.triangles])
        # Left/downward half-section stays separate from the parallel carriageway above the road.
        for x, half in ((-43,4.28),(0,5.),(43,5.72)):
            inside=surface.intersection(LineString([(x,0),(x,-13)]))
            self.assertAlmostEqual(inside.length,half,delta=.19)

    def test_single_anchor_stops_at_120m_and_rejects_grade_and_lane_changes(self):
        from shapely.geometry import LineString
        from trackbench.backend.scene import RoadSection
        from trackbench.backend.width_neighbors import NeighborWidths
        frame=Bounds(39.9992,9.99,40.0008,10.01).frame()
        nodes={str(x):frame.to_wgs84(x,0) for x in (-50,0,300)}
        left={"name":"A","highway":"secondary","width":"12","lanes":"2"}
        for change, expected in (({},True),({"bridge":"yes"},False),({"lanes":"4"},False),({"name":"B"},False)):
            gap={"name":"A","highway":"secondary","lanes":"2",**change}
            network=RoadNetwork(nodes,(RoadWay("a",("-50","0"),left),RoadWay("b",("0","300"),gap)),"test")
            w=resolve_width(gap,SceneSettings())
            road=RoadSection("b",LineString([(0,0),(300,0)]),w.metres,0,True,w)
            pieces=list(NeighborWidths(network,frame,SceneSettings()).sections(road,None))
            anchored=[p for p in pieces if p.width_decision.anchors]
            self.assertEqual(bool(anchored),expected)
            if expected:
                self.assertAlmostEqual(anchored[0].line.length,120,places=3)
                self.assertFalse(pieces[-1].width_decision.anchors)

    def test_motorway_and_marked_multilane_dimensions_in_sparse_navigation(self):
        auto=SceneSettings()
        main={"highway":"primary","oneway":"yes","lanes":"4","maxspeed":"60"}
        self.assertEqual(resolve_width(main,auto).metres,15.)
        self.assertEqual(resolve_width({**main,"lanes":"3"},auto).metres,11.5)
        motorway={"highway":"motorway","oneway":"yes","lanes":"3"}
        for speed in (None,"80","50 mph"):
            tags={**motorway,"maxspeed":speed} if speed else motorway
            self.assertEqual(resolve_width(tags,auto).metres,12.25)
        self.assertEqual(resolve_width({**motorway,"maxspeed":"60"},auto).metres,11.5)
        self.assertEqual(resolve_width({**main,"width":"12.3"},auto).metres,12.3)
        self.assertEqual(resolve_width(main,SceneSettings(road_environment="mountain")).metres,15.4)
        self.assertEqual(resolve_width({"highway":"secondary","lanes":"2"},auto).metres,7.)

    def test_neighbouring_tagged_lane_counts_require_unambiguous_continuity(self):
        from trackbench.backend.scene import RoadSection
        from trackbench.backend.width_neighbors import NeighborWidths

        frame=Bounds(39.99,9.99,40.01,10.01).frame()
        xs=(-30,0,100,140,400)
        nodes={str(x):frame.to_wgs84(x,0) for x in xs}
        nodes["side"]=frame.to_wgs84(120,30)
        tags={"name":"Coast Road","highway":"motorway","oneway":"yes"}
        origin=RoadWay("gap",("0","100"),tags)
        init=RoadSection("gap",LineString([(0,0),(100,0)]),8.5,0,True,resolve_width(tags,SceneSettings()))
        west=RoadWay("west",("-30","0"),{**tags,"lanes":"3"})
        east=RoadWay("east",("100","140"),{**tags,"lanes":"3"})
        def infer(options,way,section,*context):
            index=NeighborWidths(RoadNetwork(nodes,(way,*context),"fixture"),frame,options)
            return list(index.sections(section,None))
        options=SceneSettings()
        inferred,=infer(options,origin,init,west,east)
        self.assertEqual((inferred.width,inferred.width_decision.source,inferred.width_decision.lanes,
                          inferred.width_decision.anchors),(12.25,"neighbor_lanes",3,("west","east")))
        for change in ({"lanes":"4"},{"bridge":"yes"},{"tunnel":"yes"},{"layer":"1"},{"name":"Other road"}):
            changed=RoadWay("east",east.nodes,{**east.tags,**change})
            sections=infer(options,origin,init,changed,*((west,) if "lanes" in change else ()))
            self.assertTrue(all(p.width_decision.source=="road_class" for p in sections))
        fork=RoadWay("fork",("100","side"),east.tags)
        for alternative in (fork,RoadWay("ramp",("100","side"),{**tags,"highway":"motorway_link"}),
                            RoadWay("wrong_direction",("140","100"),east.tags)):
            ways=(alternative,) if alternative.id=="wrong_direction" else (east,alternative)
            rejected,=infer(options,origin,init,*ways)
            self.assertEqual(rejected.width_decision.source,"road_class")
        # A directly tagged width still takes precedence even if a neighbour has a lane count.
        survey=RoadWay("east",east.nodes,{**east.tags,"width":"8.2"})
        surveyed,=infer(options,origin,init,west,survey)
        self.assertEqual((surveyed.width_decision.source,surveyed.width),("neighbor_width",8.2))
        longway=RoadWay("gap",("0","400"),tags)
        longsection=RoadSection("gap",LineString([(0,0),(400,0)]),8.5,0,True,init.width_decision)
        near,far=infer(options,longway,longsection,west)
        self.assertEqual((near.width_decision.source,far.width_decision.source),("neighbor_lanes","road_class"))
        self.assertAlmostEqual(near.line.length,120.,places=3)
