from hashlib import sha256
from io import BytesIO
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

import numpy as np
from PIL import Image

from trackbench.ac_assets import read_kn5
from trackbench.backend.products import export_products
from trackbench.geometry import Mesh, TrackModel
from trackbench.materials import ROAD_MATERIALS, SURFACE_PHOTOS, surface_sources
from trackbench.surface_textures import material_preview, surface_dds, surface_png


def package_photo(preset, directory):
    key=ROAD_MATERIALS[preset]
    source=SURFACE_PHOTOS[key]
    points=((-3.,0.,0.),(-3.,0.,30.),(3.,0.,30.),(3.,0.,0.))
    mesh=Mesh("test_pavement",key,points,((0,1,2),(0,2,3)),((0.,1.,0.),)*4,tuple((x/3,z/3) for x,y,z in points))
    model=TrackModel("Material QA","Original fixture",False,6.,((0.,0.,0.),(0.,0.,30.)),(0.,30.),(mesh,),"Flat")
    dest=directory/preset
    export_products(model,dest,{"scene":{"surface_materials":surface_sources(key)}},track_id="sample",formats=("ac",))
    package=next(dest.glob("*.zip"))
    with ZipFile(package) as archive:
        entries=archive.namelist()
        kn5=next(n for n in entries if n.endswith(".kn5"))
        output=dest/"check.kn5"
        output.write_bytes(archive.read(kn5))
        attribution=archive.read(next(n for n in entries if n.endswith("ATTRIBUTION.txt"))).decode("utf8")
    doc=read_kn5(output)
    material=doc.materials[0]
    groups={slot:doc.texture_bytes(material.textures[slot]) for slot in ("txDiffuse","txNormal")}
    images={}
    grid=Path(__file__).resolve().parents[1]/"trackbench"/"studio"/"web"/"surfaces"
    for slot,channel,suffix in (("txDiffuse","diffuse",""),("txNormal","normal","-normal")):
        dds=groups[slot]
        assert dds==surface_dds(key,channel)
        assert dds[:4]==b"DDS " and struct.unpack_from("<I",dds,28)==(11,)
        extracted=np.asarray(Image.open(BytesIO(dds)).convert("RGB"))
        with Image.open(grid/(source["basename"]+suffix+".webp")) as img:
            provided=np.array(img.convert("RGB"))
        if channel=="normal":provided[:,:,1]=255-provided[:,:,1]
        np.testing.assert_array_equal(extracted,provided)
        images[slot]=sha256(dds).hexdigest()
    height=surface_png(key,"height")
    with Image.open(grid/(source["basename"]+"-height.webp")) as img:
        np.testing.assert_array_equal(np.asarray(Image.open(BytesIO(height)))[:,:,0],np.asarray(img.convert("L")))
    assert material.shader=="ksPerPixelNM" and source["name"] in attribution and source["page"] in attribution
    return {"asset":source["asset"],"authors":source["authors"],"page":source["page"],"licence":source["spdx"],
            "source_sha256":{k:v["sha256"] for k,v in source["maps"].items()},"dds_sha256":images,
            "swatch_sha256":sha256(material_preview(preset)).hexdigest(),"height_png_sha256":sha256(height).hexdigest(),
            "pack_sha256":sha256(package.read_bytes()).hexdigest(),"pack_bytes":package.stat().st_size,"size":[1024,1024],"mips":11}


class BundledRoadPhotoTests(unittest.TestCase):
    def test_each_native_package_uses_its_own_scanned_pair_and_measured_displacement(self):
        with TemporaryDirectory() as temp:
            records=[package_photo(preset,Path(temp)) for preset in ROAD_MATERIALS]
        self.assertEqual(len(records),5)
        for values in ([r["asset"] for r in records],[r["swatch_sha256"] for r in records],
                       [r["height_png_sha256"] for r in records],*[ [r["dds_sha256"][slot] for r in records] for slot in ("txDiffuse","txNormal")]):
            self.assertEqual(len(set(values)),5)
        for entry in records:
            self.assertEqual(set(entry["source_sha256"]),{"Diffuse","nor_gl","Displacement"})
            self.assertTrue(all(len(v)==64 for v in entry["source_sha256"].values()))
