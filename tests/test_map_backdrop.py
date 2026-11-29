import base64
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
import sqlite3
from contextlib import closing
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PIL import Image
from shapely.geometry import LineString

from test_selection_modes import FRAME, ROADS, U, geo
from trackbench.backend import map_backdrop
from trackbench.backend.elevation import ElevationSource
from trackbench.backend.geography import Bounds
from trackbench.backend.map_backdrop import MapSnapshotStore, context_roads, decode_snapshot
from trackbench.backend.osm import OSM_ATTRIBUTION, RoadNetwork, RoadWay
from trackbench.backend.pipeline import MapBackend
from trackbench.backend.products import load_project
from trackbench.backend.scene import SceneSettings
from trackbench.backend.selection import SelectionArea


def png(size=(25,17), color=(42,93,104)):
    stream=BytesIO()
    Image.new("RGB",size,color).save(stream,format="PNG")
    return stream.getvalue()


def snapshot(raw=None):
    return {"data":base64.b64encode(png() if raw is None else raw).decode(),
            "bounds":list(SelectionArea.from_polygon(U).bounds.as_tuple()),"attribution":"© OpenStreetMap contributors"}


class MapSnapshots(TestCase):
    def setUp(self):
        self.dir=TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path=Path(self.dir.name)

    def test_atomic_cache_concurrent_ids_and_count_and_byte_limits(self):
        s=MapSnapshotStore(self.path)
        same=snapshot()
        with ThreadPoolExecutor(max_workers=5) as pool:
            ids=list(pool.map(s.save,[same]*12))
        self.assertEqual(len(set(ids)),1)
        self.assertRegex(ids[0],r"^[0-9a-f]{64}$")
        self.assertEqual(MapSnapshotStore(self.path).load(ids[0]),{**same,"projection":"EPSG:4326"})
        different=s.save({**same,"bounds":[13.,2.,14.,3.]})
        self.assertNotEqual(different,ids[0])
        self.assertIsNone(s.load("0"*64))
        for invalid in ("../x","AA"*32,None):
            with self.assertRaises(ValueError):
                s.load(invalid)
        s.MAX_ITEMS=3
        labels=[s.save({**same,"attribution":f"地图 {i}"}) for i in range(7)]
        self.assertIsNone(s.load(ids[0]))
        self.assertFalse(any(s.load(x) is not None for x in labels[:-3]))
        self.assertTrue(all(s.load(x) is not None for x in labels[-3:]))
        s.MAX_BYTES=380
        last=s.save({**same,"attribution":"last"})
        with closing(sqlite3.connect(s.database)) as db:
            self.assertLessEqual(db.execute("SELECT SUM(length(description)+length(png)) FROM snapshots").fetchone()[0],380)
        self.assertIsNotNone(s.load(last))

    def test_untrusted_content_size_decoding_geographic_limits_and_credits(self):
        source=snapshot()
        image,region=decode_snapshot(source)
        self.assertIsInstance(region,Bounds)
        self.assertEqual(image.size,(25,17))
        self.assertEqual(image.mode,"RGB")
        self.assertEqual(image.getpixel((12,5)),(42,93,104))
        broken=bytearray(png());broken[-19]^=0x0f
        for data in (snapshot(b"not-png"),snapshot(png((2561,2))),snapshot(png((1500,1500))),
                     snapshot(bytes(broken)),snapshot(png()+b"trailer"),{**source,"data":"% %"},
                     {**source,"data":"A"*(4*1024*1024)},{**source,"bounds":[10,2,10,3]},
                     {**source,"bounds":[10,2,11,False]},{**source,"bounds":[10,float("nan"),11,35]},
                     {**source,"attribution":" "},{**source,"attribution":"x\nother"},
                     {**source,"projection":"EPSG:3857"}):
            with self.subTest(keys=list(data)):
                with self.assertRaises(ValueError):
                    decode_snapshot(data)

    def test_new_and_reopened_project_contains_visible_surrounding_roads_and_snapshot(self):
        backend=MapBackend(self.path/"work")
        backend.local_network=ROADS
        backend.local_elevation=ElevationSource("local DEM",{},lambda lat,lon:20.)
        snapshot_store=MapSnapshotStore(self.path/"cache")
        ident=snapshot_store.save(snapshot())
        options=SceneSettings(road_step=7,terrain_step=28)
        with patch("trackbench.backend.pipeline.plan_online",side_effect=AssertionError("unexpected navigation")), \
             patch("trackbench.backend.pipeline.fetch_network",side_effect=AssertionError("unexpected network")):
            for mode,anchors in (("area",{}),("area",{"start":geo(-110,65),"end":geo(110,65),
                                                        "waypoints":[geo(-100,-90)]})):
                folder=self.path/("guided" if anchors else "roam")
                result=backend.build(mode,folder,polygon=U,map_snapshot=snapshot_store.load(ident),
                                     terrain=False,settings=options,formats=("project",),**anchors)
                _,metadata=load_project(Path(result["outputs"]["project"]["path"]))
                img,bounds=decode_snapshot(metadata["cartography"]["snapshot"])
                self.assertEqual(img.getpixel((2,3)),(42,93,104))
                self.assertEqual(bounds,SelectionArea.from_polygon(U).bounds)
                context=metadata["cartography"]["context"]
                self.assertEqual(context["source"],ROADS.source)
                ways=[f for f in context["features"] if f["properties"]["name"]=="across"]
                self.assertEqual(len(ways),1)
                self.assertFalse(SelectionArea.from_polygon(U).shape.covers(LineString(ways[0]["geometry"]["coordinates"])))
                self.assertTrue(any(f["properties"]["highway"]=="footway" for f in context["features"]))
                self.assertTrue(all(SelectionArea.from_polygon(U).shape.buffer(1e-9).covers(
                    LineString(f["geometry"]["coordinates"])) for f in metadata["road_network"]["features"]))
                self.assertIn(OSM_ATTRIBUTION,metadata["attribution"])
        stale={**snapshot(),"bounds":[3,1,4,2]}
        result=backend.build("terrain",self.path/"terrain",polygon=U,map_snapshot=stale,settings=options,formats=("project",))
        _,meta=load_project(Path(result["outputs"]["project"]["path"]))
        self.assertNotIn("snapshot",meta["cartography"])
        self.assertTrue(meta["cartography"]["context"]["features"])

    def test_background_splits_missing_nodes_and_respects_output_budget(self):
        latlon=[FRAME.to_wgs84(j*6,0) for j in range(6)]
        nodes={str(i):pt for i,pt in enumerate(latlon)}
        way=RoadWay("split",("0","1","missing","3","4"),{"highway":"path","name":"trail"})
        network=RoadNetwork(nodes,(way,)*40,"fixture")
        bounds=Bounds.around(latlon,50)
        with patch.object(map_backdrop,"MAX_POINTS",11),patch.object(map_backdrop,"MAX_FEATURES",4):
            data=context_roads(network,bounds)
        self.assertEqual(len(data["features"]),4)
        coords=[f["geometry"]["coordinates"] for f in data["features"]]
        self.assertLessEqual(sum(map(len,coords)),11)
        self.assertFalse(any(abs(line[-1][0]-line[0][0])>7/FRAME.east_scale for line in coords))
