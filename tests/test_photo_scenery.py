from dataclasses import replace
from io import BytesIO
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest

from PIL import Image
import numpy as np

from trackbench.backend.fbx import export_fbx
from trackbench.backend.products import _attribution
from trackbench.backend.scenery import AUTO_MESHES, ForestSite, LEAF_FAMILIES, PHOTO_CROWN_BLOCK, Parts, add_tree, forest_meshes
from trackbench.export import export_obj
from trackbench.geometry import Mesh, TrackModel
from trackbench.kn5 import _material_record, write_kn5
from trackbench.materials import shader_settings
from trackbench.studio.planting import PlantScene
from trackbench.surface_textures import surface_dds, surface_png


def plane(name, material, width):
    p=((-width,0.,-50.),(-width,0.,50.),(width,0.,50.),(width,0.,-50.))
    return Mesh(name,material,p,((0,1,2),(0,2,3)),((0,1,0),)*4,tuple((x/3,z/3) for x,y,z in p))


class PhotoSceneryTests(unittest.TestCase):
    def setUp(self):
        self.ground=plane("ground","terrain",60)
        self.road=plane("road","road_coarse",3)
        self.sites=[ForestSite(i,-28+i*15,0.,-20,s,1.) for i,s in enumerate(("broadleaf","pine","shrub"))]
        self.forest=forest_meshes(self.sites)
        self.model=TrackModel("Trees","fixture",False,7.,(),(0,),tuple([self.ground,self.road,*self.forest]),"fixture")

    def test_alpha_mip_coverage_and_distinct_crown_uvs(self):
        raw=surface_dds("leaf_cards")
        self.assertEqual(raw[84:88],b"DXT5")
        side,mips=2048,12
        self.assertEqual(struct.unpack_from("<I",raw,28),(mips,))
        pos=128
        coverages=[]
        for i in range(mips):
            n=side>>i
            length=max(1,(n+3)//4)**2*16
            header=bytearray(raw[:128])
            struct.pack_into("<III",header,12,n,n,length)
            leaf=np.asarray(Image.open(BytesIO(header+raw[pos:pos+length])).convert("RGBA"))
            coverages.append(float(np.mean(leaf[:,:,3]>=110)))
            pos+=length
        self.assertEqual(pos,len(raw))
        self.assertTrue(.23<coverages[0]<.72)
        self.assertTrue(all(abs(level-coverages[0])<.055 for level in coverages[:7]),coverages)
        crown=self.forest[0]
        self.assertEqual((len(crown.positions),len(crown.triangles)),tuple(v*3 for v in PHOTO_CROWN_BLOCK))
        for i,site in enumerate(self.sites):
            a=i*PHOTO_CROWN_BLOCK[0]
            points=crown.positions[a:a+PHOTO_CROWN_BLOCK[0]]
            self.assertGreater(min(max(p[k] for p in points)-min(p[k] for p in points) for k in (0,2)),1.)
            cells={(int(2*u),int(2*(1-v))) for u,v in crown.uvs[a:a+PHOTO_CROWN_BLOCK[0]]}
            family=LEAF_FAMILIES[site.species]
            self.assertEqual(cells,{(family%2,family//2)})
        shader, props=shader_settings("leaf_cards")
        self.assertEqual((shader,props["ksAlphaRef"]),("ksTree",.43))
        record=_material_record("leaf_cards")
        flags=4+len("TrackWorm_leaf_cards")+4+len(shader)
        self.assertEqual(record[flags:flags+2],bytes((0,1)))

    def test_forest_palette_keeps_coverage_and_canopy_gradation(self):
        from trackbench.surface_textures import _photo, _rgb_map
        leaves = _rgb_map("leaf_cards","diffuse")
        ref = _photo("foliage","RGBA")
        np.testing.assert_array_equal(leaves[:,:,3],ref[:,:,3])
        lit = leaves[:,:,3]>110
        self.assertLess(leaves[lit,:3].mean(),ref[lit,:3].mean()*.85)
        self.assertGreater(leaves[lit,:3].std(),12.)
        self.assertLess(_rgb_map("terrain","diffuse").mean(),_photo("grass","RGB").mean())

    def test_legacy_hand_group_and_new_photo_tree_remain_individually_editable(self):
        crowns,stems=Parts("TW_PLANT_CROWNS","vegetation"),Parts("TW_PLANT_STEMS","bark")
        add_tree(crowns,stems,21.,0.,20.,"broadleaf",1.)
        legacy=replace(self.model,meshes=(self.ground,self.road,crowns.mesh(),stems.mesh()))
        scene=PlantScene(legacy,{"scene":{"plant_instances":[{"id":12,"species":"broadleaf","scale":1.}]}})
        current=PlantScene(*scene.edit({"add":[{"x":-32.,"z":9.,"species":"pine"}]}))
        self.assertEqual([m for m in current.model.meshes if m.name in ("TW_PLANT_CROWNS","TW_PLANT_STEMS")],
                         list(legacy.meshes[-2:]))
        self.assertEqual([p["id"] for p in current.plants],[12,13])
        current=PlantScene(*current.edit({"remove":[12]}))
        self.assertEqual([p["species"] for p in current.plants],["pine"])
        self.assertIn("leaf_cards",{m.material for m in current.model.meshes})
        self.assertFalse(PlantScene(*current.edit({"remove":[13]})).plants)

    def test_kn5_fbx_obj_share_the_photos_and_opacity(self):
        kn5=BytesIO()
        write_kn5(self.model,{},kn5)
        raw=kn5.getvalue()
        for key,channel in (("leaf_cards","diffuse"),("bark","diffuse"),("terrain","normal"),("road_coarse","normal")):
            self.assertIn(surface_dds(key,channel),raw)
        self.assertIn("Tarred Gravel",_attribution(self.model,{}))
        self.assertIn("paramecij",_attribution(self.model,{}))
        with TemporaryDirectory() as temp:
            dest=Path(temp)
            export_obj(self.model,dest/"wood.obj")
            self.assertIn("map_d wood.leaf_cards_opacity.png",(dest/"wood.mtl").read_text())
            self.assertEqual((dest/"wood.leaf_cards.png").read_bytes(),surface_png("leaf_cards"))
            self.assertEqual((dest/"wood.leaf_cards_opacity.png").read_bytes(),surface_png("leaf_cards","opacity"))
            export_fbx(self.model,dest/"wood.fbx")
            fbx=(dest/"wood.fbx").read_bytes()
            self.assertIn(b"TransparentColor",fbx)
            self.assertIn(surface_png("leaf_cards","transparency"),fbx)
