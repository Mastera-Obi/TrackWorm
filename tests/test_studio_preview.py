from dataclasses import replace
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest

from trackbench.geometry import Mesh, TrackModel
from trackbench.studio.preview import BATCH, HEADER, UV_HEADER, PALETTE, write_preview


def mesh(name, material, height=0.0):
    return Mesh(name, material, ((0, height, 0), (0, height, 2), (4, height, 0)),
                ((0, 1, 2),), ((0, 1, 0),) * 3, ((0, 0), (0, 1), (1, 0)))


def model(*meshes):
    return TrackModel("preview", "example", False, 6, (), (0,), meshes, "example")


class PreviewBinaryTests(unittest.TestCase):
    def test_indexed_geometry_matches_declared_material_groups(self):
        sample = model(mesh("a", "road", 2), mesh("ground", "terrain"), mesh("b", "road", 4))
        with TemporaryDirectory() as temp:
            output = Path(temp) / "preview.bin"
            result = write_preview(sample, output)
            raw = output.read_bytes()
        self.assertEqual(result["triangles"], 3)
        self.assertEqual(result["draw_calls"], 2)
        header = HEADER.unpack_from(raw)
        self.assertEqual(header, (UV_HEADER, 9, 9, 2, 0, 0, 0, 4, 4, 2, 2))
        self.assertEqual(BATCH.unpack_from(raw, HEADER.size), (0, 3, *PALETTE["terrain"], 0))
        self.assertEqual(BATCH.unpack_from(raw, HEADER.size + BATCH.size), (3, 6, *PALETTE["road"], 1))
        vertices_at = HEADER.size + 2 * BATCH.size
        self.assertEqual(struct.unpack_from("<6f", raw, vertices_at), (0, 0, 0, 0, 1, 0))
        self.assertEqual(struct.unpack_from("<8f", raw, vertices_at + 3 * 32), (0, 2, 0, 0, 1, 0, 0, 0))
        self.assertEqual(struct.unpack_from("<9H", raw, vertices_at + 9 * 32), tuple(range(9)))

    def test_large_scene_uses_32bit_indices(self):
        ground = mesh("ground", "terrain")
        ground = replace(ground, positions=ground.positions + ((0, 2, 0),) * 65534,
                         normals=((0, 1, 0),) * 65537, triangles=((0, 1, 65536),))
        with TemporaryDirectory() as temp:
            output = Path(temp) / "preview.bin"
            write_preview(model(ground), output)
            raw = output.read_bytes()
            self.assertEqual(HEADER.unpack_from(raw)[-1], 4)
            self.assertEqual(struct.unpack("<3I", raw[-12:]), (0, 1, 65536))

    def test_scene_assets_keep_independent_material_batches(self):
        assets = model(mesh("trees", "vegetation"), mesh("trunks", "bark"), mesh("guardrail", "rail"))
        with TemporaryDirectory() as temp:
            output = Path(temp) / "preview.bin"
            write_preview(assets, output)
            raw = output.read_bytes()
        self.assertEqual(
            [BATCH.unpack_from(raw, HEADER.size + i * BATCH.size) for i in range(3)],
            [(i * 3, 3, *PALETTE[material], material_id)
             for i, (material, material_id) in enumerate((("rail", 3), ("vegetation", 4), ("bark", 5)))],
        )

    def test_rejects_nonfinite_coordinates_and_bad_index_before_replacing_file(self):
        ground = mesh("ground", "terrain")
        nonfinite = replace(ground, positions=((0, float("inf"), 0), *ground.positions[1:]))
        bad_index = replace(ground, triangles=((0, 1, 3),))
        with TemporaryDirectory() as temp:
            output = Path(temp) / "preview.bin"
            output.write_bytes(b"previous")
            for broken in (nonfinite, bad_index):
                with self.subTest(broken=broken), self.assertRaises(ValueError):
                    write_preview(model(broken), output)
            self.assertEqual(output.read_bytes(), b"previous")


if __name__ == "__main__":
    unittest.main()
