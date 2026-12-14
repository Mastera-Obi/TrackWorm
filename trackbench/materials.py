"""Original surface palette shared by the scene, physics and editable exports."""

import json
from pathlib import Path

# Keep the historical mesh keys for asphalt and grass so geometry snapshots
# written by previous releases retain their material identity.
ROAD_MATERIALS = {"asphalt": "road", "asphalt_coarse": "road_coarse", "asphalt_patched": "road_patched",
                  "concrete": "road_concrete", "gravel": "road_gravel"}
GROUND_MATERIALS = {"grass": "terrain", "earth": "ground_earth", "rock": "ground_rock"}

# AC node prefix, diffuse RGB, texture grain amplitude, ksSpecular.
MATERIALS = {
    "road": ("1ROAD", (65, 67, 68), 14, .012),
    "road_coarse": ("1ROAD", (76, 75, 72), 20, .008),
    "road_patched": ("1ROAD", (70, 70, 68), 16, .010),
    "terrain": ("1GRASS", (87, 111, 65), 17, .010),
    "paint": ("MARKING", (162, 161, 149), 30, .018),
    "rail": ("1WALL", (114, 119, 122), 16, .043),
    "vegetation": ("TREE_CANOPY", (76, 118, 66), 13, .015),
    "leaf_cards": ("TREE_CANOPY", (83, 113, 59), 0, .009),
    "bark": ("TREE_TRUNK", (98, 77, 52), 11, .014),
    "road_concrete": ("1CONCRETE", (126, 122, 114), 8, .016),
    "road_gravel": ("1GRAVEL", (117, 98, 76), 26, .006),
    "ground_earth": ("1EARTH", (118, 84, 57), 16, .012),
    "ground_rock": ("1ROCK", (123, 128, 132), 13, .035),
    "water": ("TW_LAKE", (56,108,131), 4, .18),
    "plaster": ("TW_WALL", (199,185,162), 9, .013),
    "brick": ("TW_BRICK", (150,103,77), 14, .012),
    "tile": ("TW_TILE", (123,64,48), 12, .015),
    "glazing": ("TW_GLASS", (54,76,92), 3, .19),
    "concrete_wall": ("TW_FACADE", (143,148,152), 8, .01),
    "stone": ("TW_STONE", (98,99,96), 0, .009),
    "paint_yellow": ("MARKING_YELLOW", (177, 139, 60), 26, .016),
}

# AC KEY, friction, dirt accumulation, valid track.
LOCAL_TREE_MATERIALS = tuple(f"ac_tree_{slot}" for slot in range(12))
MATERIALS.update((key,("TREE_LOCAL",(84,107,59),0,.009)) for key in LOCAL_TREE_MATERIALS)

# AC KEY, friction, dirt accumulation, valid track.
# AC supplies rigid chassis contact for 1WALL meshes. Registering WALL here
# overrides that behaviour with a tyre surface and allows the body through.
PHYSICS = {
    "road": ("ROAD", .98, 0, 1),
    "road_coarse": ("ROAD", .98, 0, 1),
    "road_patched": ("ROAD", .98, 0, 1),
    "road_concrete": ("CONCRETE", .95, 0, 1),
    "road_gravel": ("GRAVEL", .76, .4, 1),
    "terrain": ("GRASS", .62, .6, 0),
    "ground_earth": ("EARTH", .57, .8, 0),
    "ground_rock": ("ROCK", .82, .12, 0),
}


def is_road(material):
    return material in ROAD_MATERIALS.values()


def is_ground(material):
    return material in GROUND_MATERIALS.values()


def has_surface_normal(material):
    return is_road(material) or is_ground(material) or material == "stone"


_MANIFEST=Path(__file__).resolve().parent/"studio"/"data"/"surface-photo-sources.json"
SURFACE_PHOTOS={entry["material"]:entry for entry in json.loads(_MANIFEST.read_text(encoding="utf8"))}
PHOTO_CREDITS = {
    "stone": ("Rock Face 03 by Dario Barresi and Rico Cilliers / Poly Haven, CC0 — https://polyhaven.com/a/rock_face_03",),
    "leaf_cards": (
        "Leaf photography by paramecij (para), CC0 — https://opengameart.org/content/paramecijs-vegetation-base-texture-pack",
        "Pine Tree 01 twig imagery, Poly Haven, CC0 — https://polyhaven.com/a/pine_tree_01",
    ),
    "bark": ("Pine Tree 01 bark, Poly Haven, CC0 — https://polyhaven.com/a/pine_tree_01",),
    **{key:(f'{entry["name"]} by {", ".join(entry["authors"])} / Poly Haven, CC0 — {entry["page"]}',)
       for key,entry in SURFACE_PHOTOS.items()},
}


_PRESETS = {
    "asphalt": ("细粒沥青", "深灰色干燥路面，骨料细密。"),
    "asphalt_coarse": ("粗粒沥青", "裸露的浅色骨料和磨旧的灰褐色结合料。"),
    "asphalt_patched": ("修补沥青", "磨损的沥青路面，可以看见深色焦油状接缝。"),
    "concrete": ("混凝土", "户外混凝土路面的浅灰颗粒、细小擦痕和磨损。"),
    "gravel": ("碎石路", "暖褐色碎石、石间阴影和粗糙表面。"),
    "grass": ("草地", "绿色草皮和混合草色。"),
    "earth": ("泥地", "土褐色地表和深浅斑块。"),
    "rock": ("岩地", "灰色石面和连续岩纹。"),
}


def shader_settings(key):
    if key == "leaf_cards":
        return "ksTree", {"ksAmbient": .34, "ksDiffuse": .28, "ksSpecular": .003,
                          "ksSpecularEXP": 20., "ksEmissive": 0., "ksAlphaRef": .43}
    if key == "bark":
        return "ksPerPixel", {"ksAmbient": .44, "ksDiffuse": .36, "ksSpecular": .003,
                              "ksSpecularEXP": 12., "ksEmissive": 0., "ksAlphaRef": 0.}
    if is_ground(key) or key=="stone":
        return "ksPerPixelNM", {"ksAmbient": .31, "ksDiffuse": .33, "ksSpecular": .007,
                                "ksSpecularEXP": 18., "ksEmissive": 0., "ksAlphaRef": 0.,
                                "fresnelC": .001, "fresnelEXP": 5., "fresnelMaxLevel": .008,
                                "nmObjectSpace": 0.}
    if is_road(key):
        return "ksPerPixelNM", {"ksAmbient": .285, "ksDiffuse": .34, "ksSpecular": MATERIALS[key][3],
                                "ksSpecularEXP": 22., "ksEmissive": 0., "ksAlphaRef": 0.,
                                "fresnelC": .004, "fresnelEXP": 5., "fresnelMaxLevel": .018,
                                "nmObjectSpace": 0.}
    if key in ("paint", "paint_yellow", "rail"):
        return "ksPerPixel", {"ksAmbient": .32, "ksDiffuse": .42, "ksSpecular": MATERIALS[key][3],
                              "ksSpecularEXP": 22., "ksEmissive": 0., "ksAlphaRef": 0.}
    return "ksPerPixel", {"ksAmbient": .42, "ksDiffuse": .62, "ksSpecular": MATERIALS[key][3],
                          "ksSpecularEXP": 28., "ksEmissive": 0., "ksAlphaRef": 0.}


def material_catalog():
    def entry(preset, key):
        shader, properties = shader_settings(key)
        label, description = _PRESETS[preset]
        return {"id": preset, "label": label, "description": description, "material": key,
                "preview_url": f"/api/materials/{preset}/preview.png", "shader": shader,
                "properties": properties, "rgb": list(MATERIALS[key][1])}
    return {role: [entry(preset, key) for preset, key in choices.items()]
            for role, choices in (("road", ROAD_MATERIALS), ("ground", GROUND_MATERIALS))}


def surface_sources(road=None, ground=None):
    sources = {}
    for role, key in (("road", road), ("ground", ground)):
        if key is None:
            continue
        shader, properties = shader_settings(key)
        info = {"mesh_material": key, "ac_surface": PHYSICS[key][0], "friction": PHYSICS[key][1],
                "texture": key + ".dds", "shader": shader, "shader_properties": properties,
                "source": " ".join(PHOTO_CREDITS.get(key, ("Original TrackWorm procedural surface",)))}
        if has_surface_normal(key):
            info.update(normal_texture=key + "_nm.dds", texture_size_px=1024)
        sources[role] = info
    return sources
