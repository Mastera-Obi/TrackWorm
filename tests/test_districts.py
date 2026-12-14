from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from shapely.geometry import Point,shape
from test_surface_profiles import REGION, FRAME, HEIGHTS, network
from trackbench.backend.osm import _parse_overpass,_parse_osm
from trackbench.backend.scene import build_scene,SceneSettings
from trackbench.backend.elevation import ElevationSource
from trackbench.studio.preview import write_preview
from trackbench.kn5 import write_kn5
from trackbench.ac_assets import read_kn5
from trackbench.ac_forest import _POT
from trackbench.studio.server import _scene_settings

def scene_net():
    elems=[]
    def way(i,tags,pts):
        coords=[]
        for x,z in pts:
            p=FRAME.to_wgs84(x,z)
            coords.append(dict(lat=p.lat,lon=p.lon))
        elems.append(dict(type='way',id=i,tags=tags,nodes=list(range(i*100,i*100+len(pts))),geometry=coords))
    way(1,dict(highway="primary"),[(-300,0),(300,0)])
    way(2,dict(natural='water'),[(30,-100),(170,-100),(170,90),(30,90),(30,-100)])
    way(3,dict(landuse='residential'),[(-180,-120),(180,-120),(180,120),(-180,120),(-180,-120)])
    way(4,{"building":"house","building:levels":"2"},[(-101,-55),(-85,-55),(-85,-45),(-101,-45),(-101,-55)])
    return _parse_overpass(json.dumps({"elements":elems}).encode(),"test")

def zone(kind,pts):
    return dict(kind=kind,points=[[p.lat,p.lon] for p in (FRAME.to_wgs84(x,z) for x,z in pts)])

class DistrictTests(unittest.TestCase):
    def test_osm_blocks_native_export_and_no_trees_underwater(self):
        net=scene_net()
        self.assertEqual((len(net.ways),len(net.scenery)),(1,3))
        height=ElevationSource("flat",{},lambda a,b:25.)
        options=SceneSettings(district_density=95,vegetation=True,vegetation_density=12)
        m,s=build_scene(REGION,height,network=net,settings=options)
        self.assertGreater(s["districts"]["buildings"],6)
        self.assertEqual(s["districts"]["mapped_buildings"],1)
        self.assertGreater(s["districts"]["water_m2"],18000)
        blocked=shape(s['no_plant'])
        self.assertFalse(blocked.contains(Point(100,0)))
        self.assertTrue(blocked.contains(Point(100,42)))
        from trackbench.backend.scenery import AUTO_MESHES
        trees=next(mesh for mesh in m.meshes if mesh.name==AUTO_MESHES[1])
        for x,y,z in trees.positions[::8]:
            self.assertFalse(blocked.contains(Point(x,z)))
        with TemporaryDirectory() as tmp:
            write_preview(m,Path(tmp)/"scene.bin")
            with (Path(tmp)/"test.kn5").open('wb') as f:write_kn5(m,{},f)
            doc=read_kn5(Path(tmp)/"test.kn5")
            self.assertTrue(any(n.name.startswith("TW_LAKE") for n in doc.meshes))

    def test_repeatable_districts(self):
        patches=[zone(kind,[(x,-90),(x+110,-90),(x+110,120),(x,120)]) for x,kind in
                 zip((-300,-170,-40,90,210),("industrial","residential","commercial","village","water"))]
        def build(seed):
            opts=_scene_settings(dict(zones=patches,district_seed=seed,district_density=95),"terrain")
            m,s=build_scene(REGION,ElevationSource("flat",{},lambda a,b:25.),mode="terrain",roads=False,settings=opts)
            self.assertEqual(len(s['districts']['types']),4)
            return s['no_plant']
        self.assertEqual(build(1),build(1))
        self.assertNotEqual(build(1),build(2))
        with self.assertRaises(ValueError):
            SceneSettings(zones=[zone('water',[(0,0),(1,1),(1,0),(0,1)])])

    def test_xml_pond_and_screening(self):
        net=_parse_osm(b'<osm><node id="1" lat="1" lon="1"/><node id="2" lat="1" lon="2"/><node id="3" lat="2" lon="2"/><way id="5"><nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="1"/><tag k="natural" v="water"/></way></osm>',"test")
        self.assertEqual(len(net.scenery),1)
        for label in ("vase_01_d","Tree_Potted","planterTree","pot_tree"):
            self.assertTrue(_POT.search(label))
        self.assertFalse(_POT.search("tree_b_d.dds"))

    def test_bridge_endpoints_match_road(self):
        net=network([("approach",[(-240,0),(-100,0)],{}),
                     ("bridge",[(-100,0),(100,0)],{"bridge":"yes","layer":"1"}),
                     ("departure",[(100,0),(240,0)],{})])
        m,s=build_scene(REGION,HEIGHTS,network=net,settings=SceneSettings(road_step=2))
        self.assertEqual(s["deck_audit"][1]["matched_portals"],2)
        from trackbench.backend.scenery import GroundTriangles
        decks=[GroundTriangles(next(mesh for mesh in m.meshes if mesh.name.endswith("_L"+str(i)) and "ROAD" in mesh.name),4.) for i in (0,1)]
        for x in (-100.,100.):
            for z in (-1.,0.,1.):
                # The lower deck owns the rounded cap. Probe either side of its seam.
                lo,hi=0.,9.
                direction=1 if x<0 else -1
                for _ in range(20):
                    mid=(lo+hi)*.5
                    if decks[0].height(x+direction*mid,z) is None:hi=mid
                    else:lo=mid
                self.assertLess(abs(decks[0].height(x+direction*(lo-.001),z)-
                                    decks[1].height(x+direction*(hi+.001),z)),.015)

    def test_slope_and_t_junction(self):
        net=network([("bend",[(-120,0),(0,0),(8,9),(100,14)],{}),
                     ("side",[(0,0),(0,-130)],{})])
        m,s=build_scene(REGION,HEIGHTS,network=net,settings=SceneSettings(road_step=2))
        self.assertLess(s["deck_audit"][0]["max_deg"],8)
        self.assertGreater(s["deck_audit"][0]["edges"],500)

