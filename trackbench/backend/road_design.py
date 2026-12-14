"""Select a carriageway width from OSM evidence and record every estimation decision."""

from collections import defaultdict
from dataclasses import dataclass
from math import floor
import re

from .osm import MOTOR_CLASSES
from .progress import checkpoint


ENVIRONMENTS = ("auto", "urban", "rural", "mountain")
NARROW = {"service", "living_street", "track"}
MAJOR = {"motorway", "trunk", "primary", "secondary"}
LOCAL = {"residential", "living_street"}


@dataclass(frozen=True)
class RoadWidth:
    metres: float
    source: str
    base: float
    factor: float = 1.
    minimum_applied: bool = False
    lanes: int | None = None
    environment: str | None = None
    anchors: tuple[str, ...] = ()
    paved_margin: float = 0.
    clearance_trim: float = 0.


def tagged_metres(value):
    value = str(value or "").strip().lower()
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(m|ft|feet)?", value)
    if match:
        metres = float(match[1]) * (.3048 if match[2] in {"ft", "feet"} else 1.)
    else:
        imperial = re.fullmatch(r"""(\d+)\s*'\s*(\d+(?:\.\d+)?)?\s*"?""", value)
        if not imperial:
            return None
        metres = .3048 * int(imperial[1]) + .0254 * float(imperial[2] or 0)
    return metres if 1.4 <= metres <= 100 else None


def count(tags, key):
    value = str(tags.get(key, "")).strip()
    return int(value) if value.isascii() and value.isdecimal() and len(value) <= 2 and int(value) <= 24 else None


def one_way(tags):
    direction = tags.get("oneway", "")
    return direction in {"yes", "1", "true", "-1", "reverse"} or (
        direction not in {"no", "0", "false"} and
        (tags.get("highway") == "motorway" or tags.get("junction") in {"roundabout", "circular"}))


def lane_count(tags):
    total = count(tags, "lanes")
    if total:
        return total
    forward, backward = count(tags, "lanes:forward"), count(tags, "lanes:backward")
    if forward is not None and backward is not None:
        total = forward + backward + (count(tags, "lanes:both_ways") or 0)
        return total if 0 < total <= 24 else None
    if one_way(tags):
        return (backward if tags.get("oneway") in {"-1", "reverse"} else forward) or None
    return None


def _lane_widths(tags, lanes):
    """Use complete labelled traffic-lane widths. A partial list cannot establish total width."""
    raw = tags.get("width:lanes")
    if not raw:
        directions = ("backward",) if tags.get("oneway") in {"-1", "reverse"} else ("forward",)
        if not one_way(tags):
            directions = ("forward", "backward")
        if count(tags, "lanes:both_ways") or tags.get("width:lanes:both_ways"):
            directions += ("both_ways",)
        parts = []
        for direction in directions:
            part = tags.get("width:lanes:" + direction, "")
            n = count(tags, "lanes:" + direction)
            if not part or (n is not None and len(part.split("|")) != n):
                return None
            parts.append(part)
        raw = "|".join(parts)
    values = [tagged_metres(v) for v in raw.split("|")]
    if (lanes and len(values) != lanes) or len(values) > 24 or any(v is None or v > 7 for v in values):
        return None
    return round(sum(values), 3), len(values)


def urban_ways(network, frame, progress=None):
    """Find roads near at least three mapped residential streets, independently along long routes."""
    cells = defaultdict(list)
    centres = {}
    for i, way in enumerate(network.ways):
        if i % 128 == 0:
            checkpoint(progress)
        if not way.nodes:
            continue
        p = network.nodes.get(way.nodes[len(way.nodes)//2])
        if p is None:
            continue
        x, z = frame.to_xz(p)
        cell = floor(x/500), floor(z/500)
        centres[way.id] = (x, z, cell)
        if way.tags.get("highway") in LOCAL:
            cells[cell].append((x, z))
    result = set()
    for i, (way_id, (x, z, (cx, cz))) in enumerate(centres.items()):
        if i % 128 == 0:
            checkpoint(progress)
        n = 0
        for a in range(cx-1, cx+2):
            for b in range(cz-1, cz+2):
                for xx, zz in cells.get((a,b), ()):
                    if (xx-x)**2 + (zz-z)**2 <= 500**2:
                        n += 1
                        if n == 3:
                            break
                if n == 3:
                    break
            if n == 3:
                result.add(way_id)
                break
    return result


def _environment(tags, selection, near_houses):
    if selection != "auto":
        return selection
    for key in ("zone:traffic", "maxspeed:type", "source:maxspeed"):
        place = str(tags.get(key, "")).lower().split(":")[-1]
        if place in ("urban", "rural"):
            return place
    if tags.get("urban") in {"yes", "no"}:
        return "urban" if tags["urban"] == "yes" else "rural"
    return "urban" if near_houses or tags.get("highway") in LOCAL else "rural"


def _assumed_lanes(kind, environment, single):
    if kind in NARROW or kind.endswith("_link"):
        return 1
    if environment == "urban":
        if kind in {"motorway", "trunk", "primary"}:
            return 3 if single else 6
        if kind in {"secondary", "tertiary"}:
            return 2 if single else 4
    if kind in {"motorway", "trunk"}:
        return 2 if single else 4
    return 1 if single else 2


def resolve_width(tags, settings, minimum=None, *, near_houses=False, neighbor_lanes=None, way_id=None):
    kind = tags.get("highway", "road")
    tagged = tagged_metres(tags.get("width:carriageway")) or tagged_metres(tags.get("width"))
    if kind not in MOTOR_CLASSES:
        metres = tagged or (2.5 if kind in {"cycleway", "pedestrian", "busway"} else 1.5)
        return RoadWidth(metres, "osm_width" if tagged else "road_class", metres)
    env = _environment(tags, settings.road_environment, near_houses)
    lanes = lane_count(tags)
    if way_id is not None and str(way_id) in settings.width_overrides:
        measured = settings.width_overrides[str(way_id)]
        return RoadWidth(measured,"manual_section",measured,lanes=lanes,environment=env)
    if settings.road_width is not None:
        return RoadWidth(settings.road_width, "manual", settings.road_width, lanes=lanes, environment=env)
    width_source = str(tags.get("source:width") or tags.get("width:source") or "").lower()
    labelled_estimate = tagged is not None and width_source in {"estimated", "estimate", "estimation", "guess"}
    lane_widths = _lane_widths(tags, lanes)
    # Kerb-to-kerb width can include parallel parking and cycle lanes.
    # Only subtract explicitly measured strips, never assumed dimensions.
    shared_edges = []
    for key, edge_kind in (("parking","lane"),("cycleway","lane")):
        for side in ("left","right"):
            prefix = key+":"+side if key+":"+side in tags else key+":both"
            if tags.get(prefix)==edge_kind:
                shared_edges.append(tagged_metres(tags.get(prefix+":width")))
    if tagged and shared_edges and not labelled_estimate and not tags.get("width:carriageway"):
        if lane_widths and lane_widths[0] <= tagged:
            tagged = None
        elif all(shared_edges):
            remainder = round(tagged-sum(shared_edges),3)
            if remainder >= max(2.5,2.35*(lanes or 1)):
                return RoadWidth(max(minimum or 0.,remainder),"osm_moving_lanes",remainder,1.,
                                 remainder<(minimum or 0.),lanes,env)
    if (tagged is not None and not labelled_estimate) or lane_widths is not None:
        if tagged is not None and not labelled_estimate:
            base, source = tagged, "osm_width"
        else:
            base, lanes = lane_widths
            source = "osm_lane_widths"
        floor_m = minimum or 0.
        return RoadWidth(max(floor_m, base), source, base, 1., base < floor_m, lanes, env)

    margin = 0.
    base = tagged if labelled_estimate else tagged_metres(tags.get("est_width"))
    if base is not None:
        source = "osm_estimate"
        allowance = 0.  # Retain the contributor's estimate unless the user supplies a factor.
    else:
        source = "lanes" if lanes else ("neighbor_lanes" if neighbor_lanes else "road_class")
        observed_lanes = lanes or neighbor_lanes
        lanes = observed_lanes or _assumed_lanes(kind, env, one_way(tags))
        # Sparse route context often omits the residential streets around an arterial.
        # Motorway class and an explicitly multilane main carriageway still support
        # mixed-traffic lane dimensions, even with no neighbourhood classification.
        single = one_way(tags)
        multilane = observed_lanes is not None and observed_lanes >= (2 if single else 3)
        major_carriageway = kind == "motorway" or (kind in MAJOR and (multilane or kind == "trunk" and single))
        if env == "mountain":
            # Local V25 reference: 7 m between edge lines plus 0.70 m
            # of paved run-out per side. Connectors are a separate family.
            lane_m = 3.5
            if lanes == 1:
                connector = kind in NARROW or kind.endswith("_link") or kind in LOCAL
                target = 6.5 if connector else 7.
                margin = .35 if connector else .50
            else:
                margin = .70
                target = lanes * lane_m + 2 * margin
            allowance = target + settings.mountain_bias - lanes * lane_m
            if settings.width_compensation is not None:
                margin = 0.
        elif env == "urban" or major_carriageway:
            mixed = kind in MAJOR or kind == "tertiary" or tags.get("bus") in {"yes","designated"}
            # Posted speed is a proxy for design conditions, not a surveyed design speed.
            speed = re.fullmatch(r"(\d{1,3})\s*(mph|km/h|kph)?", str(tags.get("maxspeed","")).strip().lower())
            indicated_kmh = int(speed[1]) * (1.609344 if speed[2] == "mph" else 1) if speed else None
            fast = kind == "motorway" if indicated_kmh is None else indicated_kmh > 60
            lane_m = (3.75 if fast else 3.5) if mixed else (3.5 if fast else 3.25)
            allowance = .65 if lanes == 1 else (1.0 if kind in MAJOR or kind == "tertiary" else 2.)
        else:
            lane_m, allowance = 3.25, .5
        base = round(lanes * lane_m, 3)
    factor = settings.width_compensation
    scaled = round(base*factor if factor is not None else base+allowance, 3)
    floor_m = minimum if minimum is not None else (0. if source == "osm_estimate" else (3.5 if lanes == 1 else 6.))
    return RoadWidth(max(floor_m, scaled), source, base, round(scaled/base, 5),
                     scaled < floor_m, lanes, env, paved_margin=margin)
