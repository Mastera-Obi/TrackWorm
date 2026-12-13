import configparser
import io
import json
import math
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace

from trackbench.export import export_ac, export_obj
from trackbench.kn5 import write_kn5


def sample(closed=False):
    points = [(0, 0, 0), (0, 2, 80), (65, 2, 80), (65, 0, 0)]
    if closed:
        points.append(points[0])
    distances = [0.0]
    for a, b in zip(points, points[1:]):
        distances.append(distances[-1] + math.dist(a, b))
    mesh = SimpleNamespace(name="test", material="road", positions=[(-4,0,0), (4,0,0), (-4,0,10)],
                           normals=[(0,1,0)]*3, uvs=[(0,0),(1,0),(0,1)], triangles=[(0,2,1)])
    return SimpleNamespace(name="试跑 Test", source="unit test", centerline=points, distances=distances,
                           length=distances[-1], closed=closed, width=8.0, meshes=[mesh])


class ModelReader:
    """Small test-only KN5 parser that consumes the entire file, including mapped DDS."""
    def __init__(self, raw):
        self.f = io.BytesIO(raw)
        self.textures, self.materials, self.dummies, self.meshes = {}, [], {}, {}
        if self.f.read(6) != b"sc6969" or self.integer() != 5:
            raise ValueError("Unexpected header")
        for _ in range(self.integer()):
            self.integer()
            name = self.string()
            self.textures[name] = self.f.read(self.integer())
        for _ in range(self.integer()):
            name, shader = self.string(), self.string()
            self.data("BBi")
            for _ in range(self.integer()):
                self.string()
                self.data("10f")
            maps = [(self.string(), self.integer(), self.string()) for _ in range(self.integer())]
            self.materials.append((name, shader, maps))
        self.node()
        if self.f.tell() != len(raw):
            raise ValueError("Unexpected trailing data")

    def data(self, fmt):
        record = struct.Struct("<" + fmt)
        return record.unpack(self.f.read(record.size))

    def integer(self):
        return self.data("I")[0]

    def string(self):
        return self.f.read(self.integer()).decode()

    def node(self):
        kind, name, count = self.integer(), self.string(), self.integer()
        self.data("B")
        if kind == 1:
            self.dummies[name] = self.data("16f")
        elif kind == 2:
            self.data("3B")
            vertices = self.integer()
            self.f.seek(vertices * 44, io.SEEK_CUR)
            indices = self.data(str(self.integer()) + "H")
            material = self.data("II6fB")[0]
            self.meshes[name] = vertices, indices, material
        else:
            raise ValueError("Unsupported node")
        for _ in range(count):
            self.node()


class ExportTests(unittest.TestCase):
    def test_guardrail_uses_native_wall_collision_outside_the_tyre_surface_table(self):
        from trackbench.export import _surfaces
        road = sample().meshes[0]
        entries = configparser.ConfigParser()
        wall = SimpleNamespace(name="1WALL_ROADSIDE",material="rail",triangles=road.triangles)
        entries.read_string(_surfaces([road,wall]))
        self.assertEqual({entries[section]["KEY"] for section in entries.sections()},{"ROAD"})

    def test_native_package(self):
        track = sample(True)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"track.zip"
            export_ac(track, path, "demo")
            with zipfile.ZipFile(path) as package:
                self.assertIsNone(package.testzip())
                base = "content/tracks/demo/"
                ui = json.loads(package.read(base+"ui/ui_track.json"))
                self.assertEqual(ui["pitboxes"], "1")
                self.assertEqual(ui["name"], track.name)
                models = configparser.ConfigParser()
                models.read_string(package.read(base+"models.ini").decode())
                model = ModelReader(package.read(base + models["MODEL_0"]["FILE"]))
                surfaces = configparser.ConfigParser()
                surfaces.read_string(package.read(base+"data/surfaces.ini").decode())
                self.assertEqual(surfaces["SURFACE_0"]["KEY"], "ROAD")
                self.assertTrue(package.read(base+"ui/outline.png").startswith(b"\x89PNG"))
                self.assertTrue(package.read(base+"ui/preview.png").startswith(b"\x89PNG"))
        self.assertEqual(model.materials[0][1:], ("ksPerPixelNM", [("txDiffuse",0,"road.dds"),
                                                                   ("txNormal",1,"road_nm.dds")]))
        dds = model.textures["road.dds"]
        self.assertEqual(dds[:4], b"DDS ")
        self.assertEqual(struct.unpack_from("<II", dds, 12), (1024,1024))
        self.assertEqual(len(dds), 128 + 4*sum(4**i for i in range(11)))
        self.assertEqual(len(model.textures["road_nm.dds"]), len(dds))
        self.assertEqual(sum(len(m[1])//3 for m in model.meshes.values()), 1)
        self.assertIn("AC_PIT_0", model.dummies)
        self.assertIn("AC_TIME_2_R", model.dummies)
        for i in range(3):
            left = model.dummies[f"AC_TIME_{i}_L"]
            right = model.dummies[f"AC_TIME_{i}_R"]
            self.assertGreater((right[12]-left[12])*(-left[10]) + (right[14]-left[14])*left[8], 9.9)
        self.assertGreater(model.dummies["AC_START_0"][10], 0.99)

    def test_open_gates_and_obj(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"open.zip"
            stats = export_ac(sample(), path)
            with zipfile.ZipFile(path) as package:
                kn5 = next(name for name in package.namelist() if name.endswith(".kn5"))
                self.assertIn(stats["track_id"], kn5)
                model = ModelReader(package.read(kn5))
            self.assertIn("AC_AB_START_L", model.dummies)
            self.assertIn("AC_AB_FINISH_R", model.dummies)
            self.assertNotIn("AC_TIME_0_L", model.dummies)
            obj = Path(folder)/"open.obj"
            self.assertEqual(export_obj(sample(), obj)["triangles"], 1)
            self.assertIn("f 1/1/1 3/3/3 2/2/2", obj.read_text())

    def test_reject_road_with_no_drivable_footprint(self):
        track = sample()
        mesh = track.meshes[0]
        mesh.positions = [(i, 0, i) for i in range(len(mesh.positions))]
        with self.assertRaisesRegex(ValueError, "no road surface"):
            write_kn5(track, {}, io.BytesIO())

    def test_large_mesh_round_trip(self):
        track = sample()
        mesh = track.meshes[0]
        count = 65538
        # Non-collinear groups of three exercise index partitioning on valid pavement.
        mesh.positions = [(i,0,int(i%3 == 1)) for i in range(count)]
        mesh.normals = [(0,1,0)]*count
        mesh.uvs = [(0,0)]*count
        mesh.triangles = [(i,i+1,i+2) for i in range(0,count,3)]
        blob = io.BytesIO()
        stats = write_kn5(track, {}, blob)
        model = ModelReader(blob.getvalue())
        self.assertEqual(stats["meshes"], 2)
        self.assertEqual(stats["vertices"], count)
        self.assertEqual(sum(len(ix) for _, ix, _ in model.meshes.values()), count)
        for vertices, indices, _ in model.meshes.values():
            self.assertLess(max(indices), vertices)

    def test_existing_file_survives_export_error(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"keep.zip"
            path.write_bytes(b"preserve")
            track = sample()
            for unsafe_id in ("../../x", "x/y", "con", "a\nb"):
                with self.assertRaises(ValueError):
                    export_ac(track, path, unsafe_id)
            track.meshes[0].triangles = [(0,1,42)]
            with self.assertRaises(ValueError):
                export_ac(track, path)
            self.assertEqual(path.read_bytes(), b"preserve")
            self.assertEqual(list(path.parent.iterdir()), [path])


if __name__ == "__main__":
    unittest.main()
