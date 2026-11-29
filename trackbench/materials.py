"""Original surface palette shared by the scene, physics and editable exports."""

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
    "paint": ("MARKING", (220, 220, 205), 8, .045),
    "rail": ("1WALL", (158, 169, 170), 7, .24),
    "vegetation": ("TREE_CANOPY", (76, 118, 66), 13, .015),
    "bark": ("TREE_TRUNK", (98, 77, 52), 11, .014),
    "road_concrete": ("1CONCRETE", (126, 122, 114), 8, .016),
    "road_gravel": ("1GRAVEL", (117, 98, 76), 26, .006),
    "ground_earth": ("1EARTH", (118, 84, 57), 16, .012),
    "ground_rock": ("1ROCK", (123, 128, 132), 13, .035),
}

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


_PRESETS = {
    "asphalt": ("细粒沥青", "深灰色干燥路面，骨料细密。"),
    "asphalt_coarse": ("粗粒沥青", "裸露的浅色骨料和磨旧的灰褐色结合料。"),
    "asphalt_patched": ("修补沥青", "新铺的深色补面、细接缝和旧路面。"),
    "concrete": ("拉毛混凝土", "浅灰色水泥、横向拉毛和伸缩缝。"),
    "gravel": ("碎石路", "暖褐色碎石、石间阴影和粗糙表面。"),
    "grass": ("草地", "绿色草皮和混合草色。"),
    "earth": ("泥地", "土褐色地表和深浅斑块。"),
    "rock": ("岩地", "灰色石面和连续岩纹。"),
}


def shader_settings(key):
    if is_road(key):
        return "ksPerPixelNM", {"ksAmbient": .32, "ksDiffuse": .39, "ksSpecular": MATERIALS[key][3],
                                "ksSpecularEXP": 22., "ksEmissive": 0., "ksAlphaRef": 0.,
                                "fresnelC": .004, "fresnelEXP": 5., "fresnelMaxLevel": .018,
                                "nmObjectSpace": 0.}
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
                "source": "Original Track Workbench procedural surface"}
        if is_road(key):
            info.update(normal_texture=key + "_nm.dds", texture_size_px=512)
        sources[role] = info
    return sources
