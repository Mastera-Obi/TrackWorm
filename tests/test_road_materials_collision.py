import io
import struct
import unittest
import zlib
from collections import Counter
from copy import copy

import numpy as np
from shapely.geometry import LineString

from test_export import ModelReader, sample
from trackbench.backend.scenery import Parts, _rail_run
from trackbench.kn5 import write_kn5
from trackbench.materials import ROAD_MATERIALS, material_catalog, shader_settings
from trackbench.surface_textures import material_preview, surface_dds, surface_pixels, surface_png


class MeshReader(ModelReader):
    def node(self):
        kind, name, children = self.integer(), self.string(), self.integer()
        active, = self.data("B")
        if kind == 1:
            self.dummies[name] = self.data("16f")
        else:
            shadows, visible, transparent = self.data("3B")
            verts = np.frombuffer(self.f.read(self.integer()*44),"<f4").reshape(-1,11)
            faces = np.frombuffer(self.f.read(self.integer()*2),"<u2").reshape(-1,3)
            mid,_,*_,render = self.data("II6fB")
            self.meshes[name] = verts,faces,(active,visible,render,shadows),mid
        for _ in range(children):
            self.node()


def hit_distance(tris, start, direction):
    """Front-facing ray/triangle test. A back-facing plane does not pass."""
    d = np.array(direction,dtype=float)
    a = tris[:,1]-tris[:,0]
    b = tris[:,2]-tris[:,0]
    p = np.cross(d,b)
    det = np.sum(a*p,axis=1)
    safe = np.where(det>1.e-7,det,1.)
    tvec = np.asarray(start)-tris[:,0]
    u = np.sum(tvec*p,axis=1) / safe
    q = np.cross(tvec,a)
    v = (q@d) / safe
    distance = np.sum(b*q,axis=1) / safe
    valid = (det>1.e-7)&(u>=-1.e-7)&(v>=-1.e-7)&(u+v<=1.000001)&(distance>=0.)
    return distance[valid].min() if valid.any() else np.inf


def curved_guardrail():
    road = sample()
    path = LineString([(0,0),(10,0),(19,3),(27,11)])
    parts = Parts("1WALL_ROADSIDE","rail")
    _rail_run(parts,path,lambda x,z: .032*x+.014*z,8.,engineered=True)
    road.meshes.append(parts.mesh())
    blob = io.BytesIO()
    write_kn5(road,{},blob)
    return MeshReader(blob.getvalue()),path


class MaterialTests(unittest.TestCase):
    def test_kn5_road_winding_after_float32_quantization(self):
        from trackbench.kn5 import _road_faces_at_file_precision
        # At X=32768, a 1 mm strip vanishes. A second very thin face
        # between stations 0 and 2 reverses as its midpoint rounds out.
        points = np.array([[32768.,0,0],[32768.,0,1],[32768.001,0,0],
                           [32768.002,0,1],[32768.0045,0,2],[32769.,0,0]])
        faces = np.array([[0,1,2],[0,3,4],[0,1,5]],dtype="<u2")
        fixed = _road_faces_at_file_precision(points, faces)
        np.testing.assert_array_equal(fixed, [[0,4,3],[0,1,5]])
        np.testing.assert_array_equal(faces[1], [0,3,4])

    def test_dense_road_and_ground_keep_every_collision_face_in_ac_sized_nodes(self):
        track = sample()
        # Shared vertices allowed all 80,000 triangles into one old KN5 node.
        cells = 200
        z, x = np.indices((cells+1, cells+1))
        surface = track.meshes[0]
        surface.positions = np.column_stack((x.ravel(), (.02*x).ravel(), z.ravel())).tolist()
        surface.normals = [(0,1,0)]*len(surface.positions)
        surface.uvs = np.column_stack((x.ravel(), z.ravel())).tolist()
        base = (z*(cells+1)+x)[:-1,:-1].ravel()
        faces = np.stack((np.column_stack((base,base+cells+1,base+1)),
                          np.column_stack((base+1,base+cells+1,base+cells+2))),axis=1).reshape(-1,3)
        surface.triangles = faces.tolist()
        ground = copy(surface)
        ground.material = "terrain"
        track.meshes.append(ground)
        buf = io.BytesIO()
        write_kn5(track, {}, buf)
        nodes = MeshReader(buf.getvalue()).meshes
        expected = np.asarray(surface.positions, dtype="<f4")[faces]
        for prefix in ("1ROAD_", "1GRASS_"):
            pieces = []
            for name, (points, indices, flags, _) in nodes.items():
                if name.startswith(prefix):
                    self.assertLessEqual(indices.size, 65_535)
                    self.assertLessEqual(len(points), 65_535)
                    self.assertTrue(all(flags[:3]))
                    pieces.append(points[indices,:3])
            np.testing.assert_array_equal(np.concatenate(pieces), expected)

    def test_preview_uses_each_registered_preset_and_real_maps(self):
        catalog = material_catalog()
        self.assertEqual({p["id"] for p in catalog["road"]}, set(ROAD_MATERIALS))
        swatches = set()
        for preset in catalog["road"]+catalog["ground"]:
            preview = material_preview(preset["id"])
            self.assertEqual(struct.unpack_from(">II", preview,16), (384,144))
            self.assertEqual(preset["properties"],shader_settings(preset["material"])[1])
            self.assertEqual(preset["preview_url"], f"/api/materials/{preset['id']}/preview.png")
            swatches.add(zlib.crc32(preview))
        self.assertEqual(len(swatches),8)
        with self.assertRaises(KeyError):
            material_preview("../unknown")
        for key in ROAD_MATERIALS.values():
            side,color = surface_pixels(key)
            self.assertEqual(surface_dds(key)[128:128+len(color)],color)
            self.assertEqual(side,1024)
            size,normal = surface_pixels(key,"normal")
            normals = np.frombuffer(normal,dtype=np.uint8).reshape(size,size,4)
            # Top DDS level viewed as BGRA; the blue tangent-space axis points outwards.
            self.assertGreater(float(normals[:,:,0].mean()),241.)
            self.assertGreater(float(normals[:,:,1].std()),4.)
            self.assertNotEqual(surface_png(key,"normal"),surface_png(key,"normal_gl"))

    def test_road_tangent_tracks_rotated_uv(self):
        road = sample()
        mesh = road.meshes[0]
        mesh.uvs = [(0,0),(0,1),(1,0)]
        raw = io.BytesIO()
        write_kn5(road,{},raw)
        vertices = next(iter(MeshReader(raw.getvalue()).meshes.values()))[0]
        np.testing.assert_allclose(vertices[:,8:11],np.tile([0.,0.,1.],(3,1)),atol=1.e-6)

    def test_collision_shell_in_kn5_is_closed_and_stops_low_front_facing_rays(self):
        reader,path = curved_guardrail()
        visible = next(node for key,node in reader.meshes.items() if key.startswith("GUARDRAIL_"))
        points,faces,flags,_ = next(node for key,node in reader.meshes.items() if key.startswith("1WALL_"))
        self.assertEqual(visible[2],(1,1,1,1))
        self.assertEqual(flags,(1,1,0,0))
        tris = points[faces,:3].astype(float)
        directed = Counter((int(a),int(b)) for face in faces for a,b in zip(face,np.roll(face,-1)))
        self.assertTrue(all(n==1 and directed[b,a]==1 for (a,b),n in directed.items()))
        volume = np.einsum("ij,ij->i",tris[:,0],np.cross(tris[:,1],tris[:,2])).sum()/6.
        self.assertGreater(volume,4.)
        stations = [2.4,7.6,11.3,16.4,20.7,24.3,28.2]
        for distance in stations:
            p = np.asarray(path.interpolate(distance).coords[0])
            tangent = np.asarray(path.interpolate(distance+.02).coords[0])-p
            lateral = np.array([-tangent[1],tangent[0]])/np.linalg.norm(tangent)
            y = .032*p[0]+.014*p[1]
            for sign in (-1.,1.):
                origin = p+sign*2.*lateral
                d = -sign*lateral
                for height in (-.21,.05,.24,.54,.82,1.12,1.35):
                    hit = hit_distance(tris,[origin[0],y+height,origin[1]],[d[0],0.,d[1]])
                    self.assertTrue(1.46 < hit < 1.78,(distance,sign,height,hit))
                self.assertTrue(np.isinf(hit_distance(tris,[origin[0],y+1.62,origin[1]],[d[0],0.,d[1]])))
        self.assertAlmostEqual(hit_distance(tris,[-2.,.45,0.],[1.,0.,0.]),2.,places=5)
        self.assertTrue(np.isinf(hit_distance(tris,[-2.,.45,2.],[0.,0.,-1.])))

    def test_solid_grows_away_from_pavement_with_level_separation(self):
        from types import SimpleNamespace
        from trackbench.backend.guardrail_collision import PavementIndex, guardrail_wall
        axis=LineString([(0,0),(15,0),(30,0)])
        parts=Parts("1WALL_ROADSIDE","rail")
        _rail_run(parts,axis,lambda x,z:0.,8.,engineered=True)
        # At this rail the real pavement lies south. A higher, unrelated deck spans the north side.
        def surface(z0,z1,y):
            return SimpleNamespace(positions=[(0,y,z0),(31,y,z0),(0,y,z1),(31,y,z1)],
                                   triangles=[(0,2,1),(1,2,3)])
        pavement=PavementIndex([surface(.85,8,0),surface(-8,-.85,6)])
        solid=guardrail_wall(parts.mesh(),pavement=pavement)
        tris=np.asarray(solid.positions)[np.asarray(solid.triangles)]
        lo=tris.reshape(-1,3).min(axis=0);hi=tris.reshape(-1,3).max(axis=0)
        np.testing.assert_allclose(lo,[0,-.30,-.485],atol=.001)
        np.testing.assert_allclose(hi,[30,1.44,.285],atol=.001)
        for y in (-.20,.30,.90,1.35):
            self.assertAlmostEqual(hit_distance(tris,[8.,y,1.],[0.,0.,-1.]),.715,places=4)
            self.assertAlmostEqual(hit_distance(tris,[8.,y,-1.],[0.,0.,1.]),.515,places=4)


if __name__ == "__main__":
    unittest.main()
