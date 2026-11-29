from dataclasses import replace
from io import BytesIO
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

from trackbench.ac_assets import read_kn5
from trackbench.ac_forest import attach_tree_assets, list_tree_assets, load_tree_asset, render_meshes
from trackbench.backend.products import load_project, write_project
from trackbench.backend.scenery import ForestSite, Parts, add_tree, forest_meshes
from trackbench.geometry import Mesh, TrackModel
from trackbench.kn5 import IDENTITY, _chunks, _mesh_record, _node_header, _string, write_kn5
from trackbench.studio.planting import PlantScene
from trackbench.studio.preview import write_preview


def local_fixture(path,flat=False):
    """A test-owned KN5 containing two mesh nodes; no game resource is needed."""
    crown,stem=Parts("tree3d_SUB1","leaf_cards"),Parts("tree3d_SUB0","bark")
    add_tree(crown,stem,9.,5.,14.,"pine",1.)
    out=BytesIO()
    out.write(b"sc6969"+struct.pack("<II",5,2))
    for i,name in enumerate(("wood.dds","leaves.dds")):
        im=Image.new("RGBA",(16,16),((111,80,58,255),(69,129,85,146))[i])
        f=BytesIO();im.save(f,format="DDS",pixel_format="DXT5");data=f.getvalue()
        out.write(struct.pack("<I",1)+_string(name)+struct.pack("<I",len(data))+data)
    out.write(struct.pack("<I",2))
    for i,(mat,shader,file) in enumerate((("Bark","ksPerPixel","wood.dds"),("Leaves","ksTree","leaves.dds"))):
        out.write(_string(mat)+_string(shader)+struct.pack("<BBiII",0,i,0,0,1))
        out.write(_string("txDiffuse")+struct.pack("<I",0)+_string(file))
    out.write(_node_header(1,"GROUP",2)+struct.pack("<16f",*IDENTITY))
    for i,mesh in enumerate((stem.mesh(),crown.mesh())):
        if flat:mesh=replace(mesh,positions=tuple((x,y,x) for x,y,z in mesh.positions))
        ids,ix=next(_chunks(mesh))
        out.write(_mesh_record(mesh.name,mesh,ids,ix,i))
    path.parent.mkdir(parents=True);path.write_bytes(out.getvalue())


def base():
    p=((-50.,0.,-50.),(-50.,0.,50.),(50.,0.,50.),(50.,0.,-50.))
    ground=Mesh("ground","terrain",p,((0,1,2),(0,2,3)),((0.,1.,0.),)*4,((0.,0.),(0.,1.),(1.,1.),(1.,0.)))
    road=replace(ground,name="road",material="road",positions=tuple((x*.06,.03,z) for x,y,z in p))
    sites=[ForestSite(i,-15.+i*8,0.,18.,"broadleaf",1.) for i in range(2)]
    model=TrackModel("Example","fixture",False,6.,(),(0,),tuple((ground,road,*forest_meshes(sites))),"fixture")
    return model,{"vegetation_count":2,"plant_instances":[s.instance() for s in sites]}


class LocalForestTests(unittest.TestCase):
    def test_native_meshes_materials_and_editor_survive_without_original_kn5(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            path=root/"content"/"tracks"/"example"/"example.kn5"
            local_fixture(path)
            selection=list_tree_assets(root,"example")
            self.assertEqual([(s["name"],s["materials"]) for s in selection],[("tree3d",2)])
            bank=load_tree_asset(root,"example")
            self.assertEqual(len(bank["materials"]),2)
            self.assertTrue(all(str(root) not in m["source"] for m in bank["materials"].values()))
            model,scene=base();model=attach_tree_assets(model,scene,bank)
            write_project(model,{"scene":scene},root/"saved.twproj")
            path.rename(path.with_suffix(".offline"))
            restored,metadata=load_project(root/"saved.twproj")
            trees=[m for m in render_meshes(restored) if m.material.startswith("ac_tree")]
            self.assertEqual(sum(len(m.triangles) for m in trees),selection[0]["triangles"]*2)
            editor=PlantScene(restored,metadata)
            self.assertTrue(all(entry["preview"].startswith("data:image/webp;base64,") for entry in editor.view["palette"]))
            one,details=editor.edit({"remove":[0]})
            self.assertEqual(len(PlantScene(one,details).plants),1)
            with (root/"result.kn5").open("wb") as out:write_kn5(one,{},out)
            game=read_kn5(root/"result.kn5")
            self.assertEqual(len([m for m in game.meshes if m.name.startswith("TREE_LOCAL")]),2)
            self.assertTrue(any(m.alpha_test and m.shader=="ksTree" for m in game.materials))
            write_preview(one,root/"preview.bin")
            self.assertTrue((root/"preview.bin").read_bytes().startswith(b"TWBVIEW\x03"))

    def test_one_flat_billboard_is_not_used_as_a_volumetric_tree(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            local_fixture(root/"content"/"tracks"/"example"/"example.kn5",flat=True)
            self.assertFalse(list_tree_assets(root,"example"))
