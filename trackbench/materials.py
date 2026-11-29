"""Original surface palette shared by the scene, physics and editable exports."""

# Keep the historical mesh keys for asphalt and grass so geometry snapshots
# written by previous releases retain their material identity.
ROAD_MATERIALS = {"asphalt": "road", "concrete": "road_concrete", "gravel": "road_gravel"}
GROUND_MATERIALS = {"grass": "terrain", "earth": "ground_earth", "rock": "ground_rock"}

# AC node prefix, diffuse RGB, texture grain amplitude, ksSpecular.
MATERIALS = {
    "road": ("1ROAD", (89, 91, 92), 14, .033),
    "terrain": ("1GRASS", (87, 111, 65), 17, .010),
    "paint": ("MARKING", (220, 220, 205), 8, .045),
    "rail": ("1WALL", (158, 169, 170), 7, .24),
    "vegetation": ("TREE_CANOPY", (76, 118, 66), 13, .015),
    "bark": ("TREE_TRUNK", (98, 77, 52), 11, .014),
    "road_concrete": ("1CONCRETE", (161, 157, 146), 8, .055),
    "road_gravel": ("1GRAVEL", (149, 128, 99), 26, .014),
    "ground_earth": ("1EARTH", (118, 84, 57), 16, .012),
    "ground_rock": ("1ROCK", (123, 128, 132), 13, .035),
}

# AC KEY, friction, dirt accumulation, valid track.
PHYSICS = {
    "road": ("ROAD", .98, 0, 1),
    "road_concrete": ("CONCRETE", .95, 0, 1),
    "road_gravel": ("GRAVEL", .76, .4, 1),
    "terrain": ("GRASS", .62, .6, 0),
    "ground_earth": ("EARTH", .57, .8, 0),
    "ground_rock": ("ROCK", .82, .12, 0),
    "rail": ("WALL", .48, 0, 0),
}


def is_road(material):
    return material in ROAD_MATERIALS.values()


def is_ground(material):
    return material in GROUND_MATERIALS.values()


def surface_sources(road=None, ground=None):
    return {role: {"mesh_material": key, "ac_surface": PHYSICS[key][0], "friction": PHYSICS[key][1],
                   "texture": key + ".dds", "source": "Original Track Workbench procedural diffuse tile"}
            for role, key in (("road", road), ("ground", ground)) if key is not None}
