from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from shapely.geometry import MultiPoint, box
from shapely.ops import unary_union

from trackbench.backend.products import load_project, write_project
from trackbench.backend.scenery import (
    AUTO_MESHES, MAX_FOREST_TREES, MAX_ROADSIDE_TREES, scatter_address, PHOTO_CROWN_BLOCK, SPECIES, ForestLayout, Parts, add_tree, at_density, forest_meshes,
)
from trackbench.backend.geography import Bounds
from trackbench.backend.scene import SceneSettings, build_scene
from trackbench.geometry import Mesh, TrackModel
from trackbench.studio.planting import PlantScene
from trackbench.studio.preview import write_preview
from trackbench.studio.sample import sample_backend


def quad(name, material, west, north, east, south, height=0):
    points = ((west, height, north), (west, height, south), (east, height, south), (east, height, north))
    return Mesh(name, material, points, ((0, 1, 2), (0, 2, 3)), ((0., 1., 0.),) * 4, ((0., 0.),) * 4)


def scatter(density, distribution="balanced"):
    return {"scatter": {"density": density, "distribution": distribution}}


class ForestTests(unittest.TestCase):
    def setUp(self):
        self.meshes = (
            quad("1EARTH_LEFT", "ground_earth", -120, -90, -5, 90, 7),
            quad("1ROCK_RIGHT", "ground_rock", 5, -90, 120, 90, 9),
            quad("1GRAVEL_ROAD", "road_gravel", -5, -90, 5, 90, 8),
        )
        self.model = TrackModel("forest", "fixture", False, 10, (), (0.,), self.meshes, "fixture DEM")

    def test_density_prefix_near_far_coverage_and_budget(self):
        extent = box(-7000, -1300, 7000, 1300)
        road = box(-7000, -4, 7000, 4)
        layout = ForestLayout(extent, road, "14-km road")
        counts = {}
        for mode in ("balanced", "roadside", "uniform"):
            sites = layout.sites(lambda x, z: .003 * x, mode)
            self.assertEqual(len(sites), MAX_ROADSIDE_TREES if mode == 'roadside' else MAX_FOREST_TREES)
            empty, sparse, dense, maximum = [at_density(sites, d) for d in (0, 15, 65, 100)]
            self.assertFalse(empty)
            self.assertEqual(sparse, dense[:len(sparse)])
            self.assertEqual(dense, maximum[:len(dense)])
            self.assertGreater(len(dense), 2500)
            if mode == "roadside":
                self.assertTrue(all(abs(p.z)-4 > max(2.5, .42 + SPECIES[p.species][3]*p.scale*1.08) for p in maximum))
                self.assertTrue(all(scatter_address(p.id)==(mode,i) for i,p in enumerate(maximum)))
                for side in (-1,1):
                    trunks = sorted(p.x for p in dense if 0 < side*p.z-4 < 6 and SPECIES[p.species][2]>6)
                    self.assertGreater(len(trunks), 3800)
                    self.assertLess(max(b-a for a,b in zip(trunks,trunks[1:])), 7)
                self.assertGreater(sum(abs(p.z)-4 < 8 for p in dense), len(dense)*.18)
            else:
                self.assertTrue(all(abs(p.z) - 4 >= 8 for p in maximum))
            self.assertEqual(len({(p.x, p.z) for p in maximum}), len(maximum))
            self.assertGreaterEqual(len({p.species for p in dense}), 7)
            counts[mode] = sum(abs(p.z) < 84 for p in dense) / len(dense)
            if mode == "balanced":
                far = [p for p in dense if abs(p.z) > 350]
                self.assertGreater(len(far), 600)
                self.assertEqual(len({(p.x > 0, p.z > 0) for p in far}), 4)
                self.assertEqual(len({int((p.x + 7000) / 1000) for p in far}), 14)
                # Two material batches with 48 triangles per complete tree.
                near_meshes = forest_meshes(sparse[:20])
                self.assertEqual(sum(len(m.triangles) for m in near_meshes), 20 * 48)
                self.assertEqual(len(near_meshes), 2)
        self.assertGreater(counts["roadside"], counts["balanced"] + .2)
        self.assertGreater(counts["balanced"], counts["uniform"] + .25)

    def test_offline_revision_replaces_automatic_group_and_preserves_hand_placements(self):
        hand = {"x": 58., "z": 25., "species": "pine", "scale": 1.4}
        with TemporaryDirectory() as folder, patch("socket.socket.connect", side_effect=AssertionError("network")):
            output = Path(folder)
            source = PlantScene(self.model, {})
            self.assertTrue(source.view["can_plant"])
            self.assertEqual(source.view["scatter"]["density"], 0)
            self.assertEqual(len(source.view["palette"]), 8)
            planted = PlantScene(*source.edit({"add": [hand]}))
            manual_meshes = tuple(m for m in planted.model.meshes if m.name.startswith("TW_PLANT"))
            plan = scatter(48, "roadside")
            plan["add"] = [{"x": -70., "z": 27., "species": "birch", "scale": .8}]
            draft = planted.distribute(plan)
            candidate = next(p for p in draft["plants"] if p["source"] == "auto")
            plan["remove"] = [candidate["id"]]
            revised = planted.distribute(plan)
            model, data = planted.edit(plan)
            write_preview(model, output / "preview.bin")
            write_project(model, data, output / "saved.twproj")
            new = PlantScene(*load_project(output / "saved.twproj"))
            write_preview(new.model, output / "reopened.bin")
            self.assertEqual((output / "preview.bin").read_bytes(), (output / "reopened.bin").read_bytes())
            self.assertEqual({p["id"] for p in revised["plants"]}, {p["id"] for p in new.view["plants"]})
            self.assertNotIn(candidate["id"], {p["id"] for p in new.view["plants"]})
            for a, b in zip(revised["plants"], new.view["plants"], strict=True):
                self.assertEqual((a["species"], a["scale"]), (b["species"], b["scale"]))
                for axis in "xyz":
                    self.assertAlmostEqual(a[axis], b[axis])
            # Reapply a recipe in successive saved revisions. No duplicate trees or meshes accumulate.
            unchanged = scatter(48, "roadside")
            first = PlantScene(*new.edit(unchanged))
            second = PlantScene(*first.edit(unchanged))
            self.assertEqual(first.model, second.model)
            self.assertEqual(first.view["plants"], second.view["plants"])
            self.assertEqual(sum(m.name in AUTO_MESHES for m in second.model.meshes), 2)
            cleared = PlantScene(*second.edit(scatter(0)))
            self.assertEqual(len(cleared.view["plants"]), 2)
            self.assertTrue(all(p["source"] == "manual" for p in cleared.view["plants"]))
            for original in manual_meshes:
                updated = next(m for m in cleared.model.meshes if m.name == original.name)
                self.assertEqual(updated.positions[:len(original.positions)], original.positions)
                self.assertEqual(updated.triangles[:len(original.triangles)], original.triangles)
            empty = PlantScene(*cleared.edit({"remove": [p["id"] for p in cleared.view["plants"]]}))
            self.assertFalse(empty.view["plants"])
            self.assertGreater(len(empty.distribute(scatter(75))["plants"]), len(empty.distribute(scatter(8))["plants"]))
            for p in empty.distribute(scatter(75))["plants"]:
                self.assertEqual(p["y"], 7 if p["x"] < 0 else 9)
                self.assertGreaterEqual(abs(p["x"]), 13)

    def test_legacy_meshes_without_instance_metadata_keep_individual_editing(self):
        crowns, stems = Parts(AUTO_MESHES[0], "vegetation"), Parts(AUTO_MESHES[1], "bark")
        add_tree(crowns, stems, 51, 9, 30, "broadleaf", 1, root_depth=.16)
        source = PlantScene(replace(self.model, meshes=(*self.meshes, crowns.mesh(), stems.mesh())), {})
        self.assertEqual(source.view["plants"][0]["id"], 0)
        self.assertEqual(source.view["plants"][0]["source"], "auto")
        self.assertEqual(len(source.edit({"remove": [0]})[0].meshes), len(self.meshes))
        self.assertGreater(len(source.distribute(scatter(80))["plants"]), 1)
        for value in (True, -1, 101, 4.3):
            with self.assertRaises(ValueError):
                source.distribute(scatter(value))
        with self.assertRaises(ValueError):
            source.distribute(scatter(5, "unknown"))
        with self.assertRaises(ValueError):
            source.distribute(scatter(5) | {"remove": [-1]})

    def test_all_eight_legacy_palette_entries_survive_replanting_as_original_meshes(self):
        crowns, stems = Parts("TW_PLANT_CROWNS", "vegetation"), Parts("TW_PLANT_STEMS", "bark")
        records = []
        for i, species in enumerate(SPECIES):
            add_tree(crowns, stems, -100 + 10 * i, 7, 23, species, 1.1)
            records.append({"species": species, "scale": 1.1})
        saved = (crowns.mesh(), stems.mesh())
        model = replace(self.model, meshes=(*self.meshes, *saved))
        original = PlantScene(model, {"scene": {"plant_instances": records}})
        after = PlantScene(*original.edit(scatter(60)))
        hand = [p for p in after.view["plants"] if p["source"] == "manual"]
        self.assertEqual([p["species"] for p in hand], list(SPECIES))
        self.assertTrue(all(p["scale"] == 1.1 for p in hand))
        self.assertEqual(tuple(m for m in after.model.meshes if m.name.startswith("TW_PLANT")), saved)

    def test_new_scene_and_local_replant_use_identical_sites_and_clear_guardrails(self):
        bounds = Bounds(22.5687, 114.1888, 22.5711, 114.1913)
        settings = SceneSettings(vegetation=True, guardrails=True, ground_material="earth",
                                 road_material="concrete", vegetation_density=49)
        with TemporaryDirectory() as folder:
            provider = sample_backend(Path(folder))
            model, data = build_scene(bounds, provider.elevation(bounds), network=provider.network(bounds),
                                      mode="area", road_scope="all", settings=settings)
        source = PlantScene(model, {"scene": data})
        before = source.view["plants"]
        after = source.distribute(scatter(49))["plants"]
        self.assertGreater(len(before), 30)
        self.assertEqual(len(before), len(after))
        for old, generated in zip(before, after, strict=True):
            self.assertEqual(old["id"], generated["id"])
            self.assertEqual(old["species"], generated["species"])
            for axis in "xyz":
                self.assertAlmostEqual(old[axis], generated[axis], places=6)
        rail = next(m for m in model.meshes if m.material == "rail")
        rail_faces = [MultiPoint([(rail.positions[i][0], rail.positions[i][2]) for i in face]).convex_hull
                      for face in rail.triangles]
        guardrail = unary_union(rail_faces)
        canopy = next(m for m in model.meshes if m.name == AUTO_MESHES[0])
        vertices = PHOTO_CROWN_BLOCK[0]
        for i in range(0, len(canopy.positions), vertices):
            crown = MultiPoint([(x, z) for x, _, z in canopy.positions[i:i+vertices]]).convex_hull
            self.assertGreater(crown.distance(source.road), 1.2)
            self.assertGreater(crown.distance(guardrail), .2)


if __name__ == "__main__":
    unittest.main()
