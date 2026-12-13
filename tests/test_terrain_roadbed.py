import math
import unittest

import numpy as np
from shapely.geometry import LineString

from test_surface_profiles import FRAME, REGION, network
from trackbench.backend.elevation import ElevationSource
from trackbench.backend.osm import RoutePath
from trackbench.backend.scene import RoadSection, SceneSettings, build_scene
from trackbench.backend.road_corridor import _bend, endpoint_widths, rounded_alignments, width_stations
from trackbench.backend.road_profile import physical_lines
from trackbench.backend.scenery import GroundTriangles
from trackbench.export import _markers


def build(ways,height,settings=None):
    roads=network(ways)
    source=ElevationSource("test DEM",{},lambda lat,lon:height((lon-FRAME.lon)*FRAME.east_scale,
                                                              (FRAME.lat-lat)*FRAME.north_scale))
    path=roads.ways[0]
    ids=path.nodes
    route=RoutePath(ids,tuple(roads.nodes[i] for i in ids),(path.id,)*(len(ids)-1),350.)
    return build_scene(REGION,source,network=roads,routes=(route,),mode="area",settings=settings)


class RoadbedTests(unittest.TestCase):
    def test_grade_keeps_climb_summit_and_descent_while_wheel_track_is_level_across(self):
        ways=[("mountain",[(-160,0),(5,0),(160,0)],{})]
        def dem(x,z):
            return 140.-abs(x-5.)*.24+z*.16
        p=FRAME.to_wgs84(5,0)
        model,scene=build(ways,dem,SceneSettings(max_grade=.02,smoothing=100,survey=[[p.lat,p.lon,141.1]]))
        datum=scene["elevation_datum_m"]
        deck=GroundTriangles(next(m for m in model.meshes if m.material=="road"),8)
        for x in (-120,120):
            for z in (-2.5,0,2.5):
                self.assertAlmostEqual(deck.height(x,z)+datum,dem(x,0),delta=.48)
        # A sharp mathematical peak should become a vertical curve while its
        # position, approach grades and left/right wheel levels remain intact.
        heights={x:deck.height(x,0)+datum for x in range(-15,26)}
        self.assertLess(abs(max(heights,key=heights.get)-5),4.)
        self.assertTrue(1 < 140-max(heights.values()) < 2.4)
        self.assertAlmostEqual(deck.height(5,-2.5),deck.height(5,2.5),delta=.02)
        self.assertLess(np.max(np.abs(np.diff(list(heights.values()),n=2))),.12)
        comparison=scene["elevation_comparison"]
        self.assertEqual(scene["road_profile"],"terrain")
        self.assertEqual(scene["vertical_transition_radius_m"],16.)
        self.assertGreater(comparison["ascent_m"],37)
        self.assertGreater(comparison["descent_m"],35)
        self.assertGreater(comparison["grade_percent"][1],23)
        self.assertEqual(comparison["mesh_samples"],len(comparison["samples"]))
        self.assertAlmostEqual(comparison["survey"][0][0],165,delta=.01)

    def test_duplicate_split_vertex_never_sends_a_curve_backwards(self):
        sections=[RoadSection("w",LineString(points),8,0) for points in (
            [(-70,25),(0,0)],[(1e-10,0),(0,0),(70,45)])]
        both=rounded_alignments(sections)
        positions=list(both[0].line.coords)+list(both[1].line.coords)[1:]
        dx,dz=np.diff(positions,axis=0).T
        self.assertTrue(np.all(dx>0))
        bearings=np.unwrap(np.arctan2(dz,dx))
        self.assertLess(np.rad2deg(np.max(np.abs(np.diff(bearings)))),5.)
        self.assertGreater(sum(abs(math.degrees(k))>.3 for k in np.diff(bearings)),10)
        self.assertAlmostEqual(len(physical_lines(both)),1)
        self.assertEqual(positions[0],(-70,25))
        self.assertEqual(positions[-1],(70,45))
        # A loop meets a side road at a physical junction that need not be its
        # westernmost coordinate. Its longitudinal station zero stays there.
        loop=RoadSection("r",LineString([(10,0),(0,20),(-20,0),(10,0)]),7,0)
        stem=RoadSection("s",LineString([(10,0),(35,0)]),7,0)
        ring=next(line for line in physical_lines([loop,stem]) if line.is_ring)
        self.assertEqual(ring.coords[0],(10,0))

    def test_sharp_curve_spreads_the_heading_change_along_the_carriageway(self):
        a=math.radians(83)
        curve=np.array(_bend((-45,0),(0,0),(45*math.cos(a),45*math.sin(a)),4.0,None))
        delta=np.diff(curve,axis=0)
        lengths=np.linalg.norm(delta,axis=1)
        bearings=np.unwrap(np.arctan2(delta[:,1],delta[:,0]))
        turn=np.rad2deg(np.diff(bearings))
        self.assertLess(turn.max(),3.51)
        per_metre=turn/((lengths[:-1]+lengths[1:])/2)
        self.assertLess(per_metre.max(),10.0)
        self.assertLess(per_metre[0],.35*per_metre.max())
        self.assertLess(per_metre[-1],.35*per_metre.max())

    def test_width_taper_joins_painted_edge_and_pavement_at_same_metres(self):
        ways=[RoadSection(str(i),LineString([(a,0),(b,0)]),w,0)
              for i,(a,b,w) in enumerate([(-40,0,7),(0,40,13)])]
        ends=endpoint_widths(ways)
        tracks=[width_stations(r.line,r.width,[ends[r.line.coords[0]],ends[r.line.coords[-1]]])
                for r in ways]
        self.assertEqual(tracks[0][2][-1],10.)
        self.assertEqual(tracks[0][2][-1],tracks[1][2][0])
        for centers,normals,widths in tracks:
            self.assertTrue(np.all(np.diff(widths)>=-1e-9))
            paint=centers+normals*(widths[:,None]/2-.30)
            boundary=centers+normals*widths[:,None]/2
            np.testing.assert_allclose(np.linalg.norm(boundary-paint,axis=1),.30)

    def test_covered_tunnel_uses_portals_and_bridge_spans_valley_without_earth_fill(self):
        ways=[("tunnel",[(-150,0),(0,0),(150,0)],{"tunnel":"yes"})]
        def hill(x,z):
            return 20.+max(0.,110.-abs(x))*.38
        for road_type,sign in (("tunnel",1),("bridge",-1)):
            ways[0]=(road_type,[(-150,0),(0,0),(150,0)],{road_type:"yes"})
            model,scene=build(ways,lambda x,z:sign*hill(x,z))
            deck=GroundTriangles(next(m for m in model.meshes if m.material=="road"),12)
            ground=GroundTriangles(next(m for m in model.meshes if m.material=="terrain"),20)
            self.assertGreater(sign*(ground.height(0,0)-deck.height(0,0)),30)

    def test_crown_ditch_transverse_paint_and_game_markers_are_on_mesh(self):
        point=FRAME.to_wgs84(33,0)
        args=SceneSettings(road_crown_pct=3, road_offset=.4, drain_width=2, drain_depth=.6,
                           layout_points={k:[point.lat,point.lon] for k in ("pit","start","hotspot")},
                           session_type="practice",transverse_markings=True,road_markings="off")
        model,scene=build([("test",[(-150,0),(150,0)],{})],lambda x,z:40.,args)
        deck=GroundTriangles(next(m for m in model.meshes if m.material=="road"),6)
        ground=GroundTriangles(next(m for m in model.meshes if m.material=="terrain"),12)
        self.assertAlmostEqual(deck.height(0,0)-deck.height(0,3),.09,delta=.01)
        self.assertAlmostEqual(ground.height(0,6)-ground.height(0,7),.6,delta=.025)
        self.assertGreater(scene["road_markings"]["transverse_triangles"],0)
        marks=_markers(model,scene)
        self.assertNotIn("AC_AB_START_L",marks)
        for k in ("AC_START_0","AC_PIT_0","TRACKWORM_HOTSPOT_0"):
            x,y,z=marks[k][12:15]
            self.assertAlmostEqual(x,33,places=4)
            self.assertAlmostEqual(y-.45,deck.height(x,z),places=5)
