from dataclasses import replace
from hashlib import sha256
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile

from trackbench.backend.fbx import export_fbx
from trackbench.backend.mesh_import import _replace_geometry, convert_fbx
from trackbench.backend.products import _mesh_record, load_project, write_project
from trackbench.geometry import Mesh, TrackModel


def sample():
    road = Mesh(
        "1ROAD_EDIT", "road",
        ((-3.0, 5.0, 0.0), (3.0, 5.0, 0.0), (-3.0, 7.0, 24.0), (3.0, 7.0, 24.0)),
        ((0, 2, 1), (1, 2, 3)), ((0.0, 0.9965457582, -0.0830454799),) * 4,
        ((0.0, 0.0), (1.0, 0.0), (0.0, 1.0), (1.0, 1.0)),
    )
    terrain = replace(road, name="1GRASS_EDIT", material="terrain",
                      positions=((-30, 4, -12), (30, 4, -12), (-30, 9, 36), (30, 9, 36)))
    return TrackModel("Mesh Edit QA", "© OpenStreetMap contributors", False, 6.0,
                      ((0.0, 5.0, 0.0), (0.0, 7.0, 24.0)), (0.0, 24.0), (road, terrain), "Remote DEM")


def decoded(*meshes):
    return {"meshes": [_mesh_record(mesh) for mesh in meshes]}


class MeshImportTests(unittest.TestCase):
    def test_replaces_geometry_and_keeps_route_frame(self):
        original = sample()
        road, terrain = original.meshes
        raised = replace(road, positions=tuple((x, y + 0.1, z) for x, y, z in road.positions))
        result = _replace_geometry(original, decoded(terrain, raised))
        self.assertEqual(result, replace(original, meshes=(raised, terrain)))

    def test_rejects_unknown_mesh_or_changed_material(self):
        original = sample()
        road, terrain = original.meshes
        with self.assertRaisesRegex(ValueError, "网格名称"):
            _replace_geometry(original, decoded(replace(road, name="SomethingElse"), terrain))
        with self.assertRaisesRegex(ValueError, "材质"):
            _replace_geometry(original, decoded(replace(road, material="paint"), terrain))

    def test_rejects_obvious_unit_and_axis_mismatches(self):
        original = sample()
        road, terrain = original.meshes
        scaled = replace(road, positions=tuple((100 * x, 100 * y, 100 * z) for x, y, z in road.positions))
        rotated = replace(road, positions=tuple((x, z, -y) for x, y, z in road.positions))
        shifted = replace(road, positions=tuple((x + 40, y, z) for x, y, z in road.positions))
        for wrong in (scaled, rotated, shifted):
            with self.subTest(positions=wrong.positions), self.assertRaisesRegex(ValueError, "范围偏离模板"):
                _replace_geometry(original, decoded(wrong, terrain))

    def test_repackaging_cannot_overwrite_the_inputs(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            with patch("trackbench.backend.mesh_import.import_fbx_scene", return_value=(sample(), {})):
                with self.assertRaisesRegex(ValueError, "覆盖输入工程或 FBX"):
                    convert_fbx(work / "edited.fbx", work / "template.twproj", work / "blender.exe", work,
                                track_id="edited", formats=("fbx",))
                with self.assertRaisesRegex(ValueError, "覆盖输入工程或 FBX"):
                    convert_fbx(work / "edited.fbx", work / "template.twproj", work / "blender.exe", work,
                                track_id="template", formats=("project",))

    @unittest.skipUnless(os.environ.get("TRACKBENCH_TEST_BLENDER"), "set TRACKBENCH_TEST_BLENDER for real FBX test")
    def test_real_blender_edit_can_be_repackaged(self):
        blender = Path(os.environ["TRACKBENCH_TEST_BLENDER"])
        editor_script = """\
import sys
import bpy

source, target = sys.argv[sys.argv.index("--") + 1:]
bpy.ops.object.select_all(action="SELECT")
bpy.ops.object.delete(use_global=False)
assert bpy.ops.import_scene.fbx(filepath=source, use_image_search=False, use_anim=False) == {"FINISHED"}
road = bpy.data.objects["1ROAD_EDIT"]
vertex = road.data.vertices[0]
world = road.matrix_world @ vertex.co
world.z += 0.10
vertex.co = road.matrix_world.inverted() @ world
road.data.update()
assert bpy.ops.export_scene.fbx(filepath=target, object_types={"MESH"}, bake_anim=False,
                                axis_forward="-Z", axis_up="Y", apply_scale_options="FBX_SCALE_ALL") == {"FINISHED"}
"""
        with TemporaryDirectory(prefix="trackbench-blender-qa-") as tmp:
            work = Path(tmp)
            original = sample()
            metadata = {"attribution": "© OpenStreetMap contributors"}
            template, source, edited = (work / file for file in ("original.twproj", "original.fbx", "edited.fbx"))
            write_project(original, metadata, template)
            export_fbx(original, source)
            script = work / "edit.py"
            script.write_text(editor_script, encoding="utf-8")
            command = [
                str(blender), "--background", "--factory-startup", "--disable-autoexec", "--offline-mode",
                "--python-exit-code", "17", "--python", str(script), "--", str(source), str(edited),
            ]
            execution = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       timeout=120, check=False)
            self.assertEqual(execution.returncode, 0, execution.stdout.decode(errors="replace"))
            result = convert_fbx(edited, template, blender, work / "rebuilt", track_id="edited_scene")
            rebuilt, new_metadata = load_project(Path(result["project"]["path"]))
            self.assertEqual(rebuilt.centerline, original.centerline)
            self.assertEqual(rebuilt.distances, original.distances)
            self.assertEqual([mesh.material for mesh in rebuilt.meshes], ["road", "terrain"])
            road_positions = {tuple(round(axis, 3) for axis in point) for point in rebuilt.meshes[0].positions}
            self.assertIn((-3.0, 5.1, 0.0), road_positions)
            self.assertNotIn((-3.0, 5.0, 0.0), road_positions)
            self.assertEqual(new_metadata["attribution"], metadata["attribution"])
            self.assertEqual(new_metadata["mesh_import"]["fbx_sha256"], sha256(edited.read_bytes()).hexdigest())
            self.assertEqual(new_metadata["mesh_import"]["template_sha256"], sha256(template.read_bytes()).hexdigest())
            with zipfile.ZipFile(result["ac"]["path"]) as package:
                self.assertTrue(package.read("content/tracks/edited_scene/edited_scene.kn5").startswith(b"sc6969"))
            self.assertEqual(result["ac"]["triangles"], 4)


if __name__ == "__main__":
    unittest.main()
