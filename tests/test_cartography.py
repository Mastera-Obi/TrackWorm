import configparser
import base64
from dataclasses import replace
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from PIL import Image, ImageDraw
import numpy as np

from trackbench.cartography import Frame, _map_panel, render_maps
from trackbench.backend.geography import LocalFrame
from trackbench.export import export_ac
from trackbench.geometry import Mesh, TrackModel


def street(x):
    vertices = ((x-3,2,0),(x+3,2,0),(x-3,2,120),(x+3,2,120))
    return Mesh("1ROAD_"+str(x),"road",vertices,((0,2,1),(1,2,3)),
                ((0,1,0),)*4,((0,0),(1,0),(0,1),(1,1)))


def model():
    return TrackModel("海滨支路","test",False,6,((0,2,0),(0,2,120)),
                      (0,120),(street(0),street(60)),"test")


def pixel_reader(ini, image):
    cfg = configparser.ConfigParser()
    cfg.read_string(ini)
    par = cfg["PARAMETERS"]
    alpha = Image.open(BytesIO(image)).getchannel("A")
    assert alpha.size == (par.getint("WIDTH"),par.getint("HEIGHT"))
    def sample(x,z):
        u = round((x+par.getfloat("X_OFFSET"))/par.getfloat("SCALE_FACTOR"))
        v = round((z+par.getfloat("Z_OFFSET"))/par.getfloat("SCALE_FACTOR"))
        return alpha.getpixel((u,v)) if 0<=u<alpha.width and 0<=v<alpha.height else 0
    return sample


class CartographyTests(unittest.TestCase):
    def test_geographic_snapshot_preserves_context_beyond_selected_road_and_north_is_up(self):
        world = LocalFrame(22.55,114.23)
        frame = Frame(1.,120.,60.,(240,120))
        s,w = world.to_wgs84(-120,60).lat, world.to_wgs84(-120,60).lon
        n,e = world.to_wgs84(120,-60).lat, world.to_wgs84(120,-60).lon
        canvas = Image.new("RGB",(480,240),"white")
        # A street outside the eventual L-shaped selection, at X=52 and Z=-38.
        ImageDraw.Draw(canvas).line((344,17,344,70),fill="#272727",width=8)
        out = BytesIO()
        canvas.save(out,"PNG")
        snapshot = {"data":base64.b64encode(out.getvalue()).decode(),"bounds":[s,w,n,e],
                    "projection":"EPSG:4326","attribution":"© OpenStreetMap contributors"}
        scene = {"origin_wgs84":{"lat":world.lat,"lon":world.lon}}
        image,credit = _map_panel(frame,scene,{"snapshot":snapshot},[],None)
        self.assertIn("OpenStreetMap",credit)
        self.assertLess(image.getpixel((172,22))[0],160)
        self.assertGreater(image.getpixel((172,98))[0],235)
        self.assertGreater(image.getpixel((40,22))[0],235)

    def test_areas_include_disconnected_streets_but_never_join_them(self):
        for mode in ("free_roam","area_with_route"):
            with self.subTest(mode=mode):
                art = render_maps(model(),{"scene":{"mode":"area","drive_mode":mode,"network_length_m":240}})
                sample = pixel_reader(art["map_ini"], art["minimap"])
                self.assertEqual([sample(x,60) for x in (0,30,60)],[255,0,255])
                poster = Image.open(BytesIO(art["poster"]))
                self.assertEqual(poster.size,(1120,630))
                pixels = np.asarray(poster.convert("RGB"),dtype=int)
                self.assertGreater(np.all(pixels==[24,188,169],axis=2).sum(),200)
                self.assertGreater((pixels.max(axis=2)-pixels.min(axis=2)<4).mean(),.80)
                self.assertFalse(((pixels[:,:,1]-pixels[:,:,0]>15) &
                                  (pixels[:,:,1]-pixels[:,:,2]>35)).any())
                self.assertEqual(poster.getpixel((5,600)),(255,255,255))
        art = render_maps(model(),{"scene":{"mode":"route"}})
        sample = pixel_reader(art["map_ini"],art["minimap"])
        self.assertEqual([sample(0,84),sample(60,84)],[255,0])

    def test_cm_full_network_title_and_true_in_game_map(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"roads.zip"
            export_ac(model(),path,"shore",metadata={"scene":{"mode":"area","network_length_m":240}})
            with ZipFile(path) as package:
                root = "content/tracks/shore/"
                info = json.loads(package.read(root+"ui/ui_track.json"))
                self.assertIn("全路网",info["name"])
                self.assertEqual(info["length"],"240")
                self.assertNotIn("run",info)
                sample = pixel_reader(package.read(root+"data/map.ini").decode(),package.read(root+"map.png"))
                self.assertEqual(sample(60,30),255)
                rgba = np.asarray(Image.open(BytesIO(package.read(root+"map.png"))))
                self.assertTrue(((rgba[:,:,3]>160)&(rgba[:,:,0]<90)).any())
                self.assertNotEqual(package.read(root+"ui/preview.png"),package.read(root+"ui/outline.png"))

    def test_every_roundtrip_layout_has_its_own_calibration_and_cover(self):
        forward = model()
        back = replace(forward, name="返程",centerline=((60,2,120),(60,2,0)))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"layouts.zip"
            export_ac(forward,path,"shore",layouts={"outbound":forward,"return":back})
            with ZipFile(path) as package:
                for layout, xs in (("outbound",(0,60)),("return",(60,0))):
                    root = "content/tracks/shore/"
                    sample = pixel_reader(package.read(f"{root}{layout}/data/map.ini").decode(),
                                          package.read(f"{root}{layout}/map.png"))
                    self.assertEqual([sample(x,50) for x in xs],[255,0])
                    self.assertIn(f"{root}ui/{layout}/preview.png",package.namelist())
