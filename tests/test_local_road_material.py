import base64
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

import numpy as np
from PIL import Image

from trackbench.ac_assets import ac_kn5_files, read_kn5
from trackbench.ac_road_material import apply_local_road
from trackbench.backend.products import export_products, load_project
from trackbench.backend.scene import SceneSettings
from trackbench.geometry import Mesh, TrackModel
from trackbench.kn5 import write_kn5


def png(rgb):
    out=BytesIO()
    Image.fromarray(rgb.astype(np.uint8)).save(out,format="PNG")
    return base64.b64encode(out.getvalue()).decode("ascii")


def road(normal=True):
    vertices=((0,0,0),(8,0,0),(8,0,4),(0,0,4))
    mesh=Mesh("Road","road",vertices,((0,2,1),(0,3,2)),((0,1,0),)*4,((0,0),(1,0),(1,1),(0,1)))
    y,x=np.indices((128,128))
    shade=83+12*np.sin(x*np.pi/16)*np.cos(y*np.pi/8)
    image=png(np.stack([shade+2,shade,shade-1],axis=2))
    mat={"diffuse":image,"source":"Synthetic road texture fixture"}
    if normal:
        mat["normal_gl"]=png(np.stack((127+17*np.sin(x*.1),127+18*np.cos(y*.13),np.full_like(x,253)),axis=2))
    return TrackModel("Fixture","synthetic OSM",False,8.,((1,0,2),(7,0,2)),(0.,6.),(mesh,),"flat",
                      {"materials":{"road":mat}})


def install(root, donor):
    target=root/"content/tracks/fixture/fixture.kn5"
    target.parent.mkdir(parents=True)
    with target.open("wb") as stream:
        write_kn5(donor,{},stream)
    return target


class LocalRoadTests(unittest.TestCase):
    def test_file_index_selected_uv_and_portable_export(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            track=road()
            file=install(root,track)
            self.assertEqual(list(ac_kn5_files(root,"fixture")),[file.resolve()])
            self.assertEqual(list(ac_kn5_files(root,"../outside")),[])
            doc=read_kn5(file)
            component=next(m for m in doc.meshes if m.name.startswith("1ROAD"))
            mat=doc.materials[component.material_id]
            self.assertEqual(mat.textures["txNormal"],"road_nm.dds")
            self.assertTrue(doc.texture_bytes("ROAD.DDS").startswith(b"DDS "))
            vertices,faces=doc.geometry(component)
            np.testing.assert_allclose(vertices[:,:3].max(axis=0),[8.,0.,4.])
            self.assertEqual(faces.shape,(2,3))
            track=replace(track,local_assets={})
            scene={}
            baked,source=apply_local_road(track,scene,root,SceneSettings(asset_track="fixture"))
            self.assertEqual(source["mode"],"local_ac")
            self.assertEqual(source["uv_period_m"],[8.,4.])
            self.assertEqual(source["uv_crop"],[0.,0.,1.,1.])
            self.assertEqual(baked.meshes[0].uvs,track.meshes[0].uvs)
            self.assertEqual(scene["local_road_material"],source)
            # Removing the fixture proves the saved project supplies both channels on other PCs.
            file.unlink()
            result=export_products(baked,root/"output",{"scene":scene},formats=("project","obj","ac"))
            reopened,meta=load_project(result["project"]["path"])
            self.assertEqual(reopened.local_assets,baked.local_assets)
            self.assertEqual(meta["scene"]["local_road_material"]["texture_sha256"],source["texture_sha256"])
            obj=Path(result["obj"]["path"])
            self.assertEqual(obj.with_suffix(".road.png").read_bytes(),
                             base64.b64decode(baked.local_assets["materials"]["road"]["diffuse"]))
            self.assertEqual(obj.with_suffix(".road_nm.png").read_bytes(),
                             base64.b64decode(baked.local_assets["materials"]["road"]["normal_gl"]))
            with ZipFile(result["ac"]["path"]) as bundle:
                target=root/"result.kn5"
                target.write_bytes(bundle.read(next(n for n in bundle.namelist() if n.endswith(".kn5"))))
            saved=read_kn5(target)
            for filename in ("road.dds","road_nm.dds"):
                pixels=np.asarray(Image.open(BytesIO(saved.texture_bytes(filename))).convert("RGB"))
                self.assertEqual(pixels.shape,(128,128,3))
                self.assertGreater(np.std(pixels[:,:,0]),2.)

    def test_reject_laneline_only_image_unsupported_or_missing_normal_and_bundled_choice(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            model=road()
            file=install(root,road(normal=False))
            for settings in (SceneSettings(),SceneSettings(asset_track="unknown"), SceneSettings(scenery_assets="bundled")):
                returned,summary=apply_local_road(model,{},root,settings)
                self.assertIs(returned,model)
                self.assertEqual(summary["mode"],"bundled")
            bad=road()
            bad.local_assets["materials"]["road"]["diffuse"]=png(np.full((128,128,3),242))
            with file.open("wb") as output:
                write_kn5(bad,{},output)
            returned,summary=apply_local_road(model,{},root,SceneSettings(asset_track="fixture"))
            self.assertIs(returned,model)
            self.assertEqual(summary["mode"],"bundled")


if __name__=="__main__":
    unittest.main()
