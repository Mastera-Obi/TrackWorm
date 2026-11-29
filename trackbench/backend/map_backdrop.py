"""Bounded, georeferenced map backdrops for offline project covers."""
import base64
import binascii
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import sqlite3
from time import time_ns

from PIL import Image, UnidentifiedImageError
from shapely import clip_by_rect
from shapely.geometry import LineString

from .geography import Bounds
from .progress import checkpoint

MAX_PNG_BYTES = 1024 * 1024
MAX_PIXELS = 2_000_000
MAX_SIDE = 2560
MAX_FEATURES = 5000
MAX_POINTS = 40000
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
IEND = bytes.fromhex("0000000049454e44ae426082")
SNAPSHOT_ID = re.compile(r"[0-9a-f]{64}")


def _snapshot(value):
    if (not isinstance(value, dict) or set(value) - {"data", "bounds", "attribution", "projection"}
            or value.get("projection", "EPSG:4326") != "EPSG:4326"):
        raise ValueError("底图快照需要 EPSG:4326 经纬度投影。")
    bounds = value.get("bounds")
    if (not isinstance(bounds, (list, tuple)) or len(bounds) != 4
            or any(type(v) not in (float,int) or not -180<=v<=180 for v in bounds)):
        raise ValueError("底图范围须为有限的南、西、北、东坐标。")
    region = Bounds(*(float(v) for v in bounds))
    credit = value.get("attribution")
    if (not isinstance(credit,str) or not credit.strip() or len(credit)>300
            or any(ord(char)<32 or ord(char)==127 for char in credit)):
        raise ValueError("底图需要 1 至 300 个字符的地图来源署名。")
    encoded = value.get("data")
    if not isinstance(encoded,str) or not encoded or len(encoded)>4*((MAX_PNG_BYTES+2)//3):
        raise ValueError("底图快照的 PNG 文件最多为 1 MiB。")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error,ValueError) as exc:
        raise ValueError("底图快照需要有效的 PNG Base64 数据。") from exc
    if (len(raw)>MAX_PNG_BYTES or not raw.startswith(PNG_SIGNATURE+b"\x00\x00\x00\rIHDR")
            or not raw.endswith(IEND)):
        raise ValueError("底图快照需要完整的 PNG 图像。")
    width = int.from_bytes(raw[16:20],"big")
    height = int.from_bytes(raw[20:24],"big")
    if not (0<width<=MAX_SIDE and 0<height<=MAX_SIDE and width*height<=MAX_PIXELS):
        raise ValueError("底图每边最多 2560 像素，总面积最多 200 万像素。")
    try:
        with Image.open(BytesIO(raw), formats=("PNG",)) as check:
            if getattr(check,"n_frames",1)!=1:
                raise ValueError("请选择静态 PNG 作为底图。")
            check.verify()
        with Image.open(BytesIO(raw), formats=("PNG",)) as decoded:
            decoded.load()
            image = decoded.convert("RGB")
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        raise ValueError("底图 PNG 解码或校验失败。") from exc
    info = {"bounds":list(region.as_tuple()), "attribution":credit.strip(), "projection":"EPSG:4326"}
    return raw, info, image, region


def decode_snapshot(value):
    """Decode a Studio snapshot or an untrusted imported TWPROJ entry."""
    _,_,image,region = _snapshot(value)
    return image,region


def normalized_snapshot(value):
    raw,info,_,_ = _snapshot(value)
    return {**info,"data":base64.b64encode(raw).decode("ascii")}


class MapSnapshotStore:
    """Process-safe, atomically replaced, size-bounded local cache. Projects retain their own PNG."""
    MAX_ITEMS = 24
    MAX_BYTES = 12 * 1024 * 1024

    def __init__(self, cache_path):
        self.directory = Path(cache_path)/"map-snapshots"
        self.directory.mkdir(parents=True,exist_ok=True)
        self.database = self.directory/"snapshots.sqlite3"
        with closing(self._connect()) as db:
            db.execute("PRAGMA auto_vacuum=FULL")
            db.execute("CREATE TABLE IF NOT EXISTS snapshots(id TEXT PRIMARY KEY, "
                       "description BLOB NOT NULL, png BLOB NOT NULL, touched INTEGER NOT NULL)")

    def _connect(self):
        return sqlite3.connect(self.database,timeout=10)

    def save(self, value):
        raw,info,_,_ = _snapshot(value)
        header = json.dumps(info,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode("utf-8")
        ident = sha256(header+b"\0"+raw).hexdigest()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO snapshots VALUES(?,?,?,?) ON CONFLICT(id) "
                       "DO UPDATE SET touched=excluded.touched", (ident,header,raw,time_ns()))
            rows = db.execute("SELECT id,length(description)+length(png) FROM snapshots ORDER BY touched DESC,id")
            expired = []
            total = 0
            for number,(key,size) in enumerate(rows):
                total += size
                if number>=self.MAX_ITEMS or total>self.MAX_BYTES:
                    expired.append((key,))
            db.executemany("DELETE FROM snapshots WHERE id=?",expired)
        return ident

    def load(self, ident):
        if not isinstance(ident,str) or not SNAPSHOT_ID.fullmatch(ident):
            raise ValueError("底图快照编号无效。")
        with closing(self._connect()) as db, db:
            row = db.execute("SELECT description,png FROM snapshots WHERE id=? "
                             "AND length(png)<=? AND length(description)<4096", (ident,MAX_PNG_BYTES)).fetchone()
            if row is None:
                return None
            header,raw = row
            if sha256(header+b"\0"+raw).hexdigest()!=ident:
                return None
            db.execute("UPDATE snapshots SET touched=? WHERE id=?", (time_ns(),ident))
        return {**json.loads(header),"data":base64.b64encode(raw).decode("ascii")}


def _groups(way):
    highway = way.tags.get("highway","")
    if highway.startswith(("motorway", "trunk", "primary", "secondary", "tertiary")):
        return 0
    if highway in {"residential","unclassified","living_street","road","raceway"}:
        return 1
    return 2


def _runs(way, nodes):
    # Split at missing nodes and bound a single local OSM way's transient coordinates.
    line = []
    for node_id in way.nodes:
        node = nodes.get(node_id)
        if node is None:
            if len(line)>1:
                yield line
            line = []
            continue
        point = node.lon,node.lat
        if not line or point!=line[-1]:
            line.append(point)
        if len(line)==1024:
            yield line
            line=[line[-1]]
    if len(line)>1:
        yield line


def context_roads(network, bounds, progress=None):
    """Preserve real mapped ways around the envelope, irrespective of the driving mask."""
    context = {"type":"FeatureCollection","features":[]}
    if network is None:
        return context
    context.update(source=str(network.source)[:300], attribution="© OpenStreetMap contributors",
                   attribution_url="https://www.openstreetmap.org/copyright")
    frame = bounds.frame()
    east_m = (bounds.east-bounds.west)*frame.east_scale
    north_m = (bounds.north-bounds.south)*frame.north_scale
    padding = min(3500.,max(60.,.18*max(east_m,north_m)))
    west,south = max(-180.,bounds.west-padding/frame.east_scale),max(-85.,bounds.south-padding/frame.north_scale)
    east,north = min(180.,bounds.east+padding/frame.east_scale),min(85.,bounds.north+padding/frame.north_scale)
    tolerance = min(.00012,max(.0000008,max(east-west,north-south)/3000))
    features = context["features"]
    count = 0
    for priority in range(3):
        for i,way in enumerate(network.ways):
            if not i%256:
                checkpoint(progress)
            if _groups(way)!=priority:
                continue
            props = {"highway":str(way.tags.get("highway") or "road")[:40],
                     "name":str(way.tags.get("name") or "")[:160]}
            for coords in _runs(way,network.nodes):
                original = LineString(coords)
                x0,y0,x1,y1 = original.bounds
                if x1<west or x0>east or y1<south or y0>north:
                    continue
                geometry = (original if west<=x0 and x1<=east and south<=y0 and y1<=north else
                            clip_by_rect(original,west,south,east,north))
                for part in getattr(geometry,"geoms",(geometry,)):
                    if part.is_empty or part.geom_type!="LineString":
                        continue
                    points = []
                    for x,y in part.simplify(tolerance,preserve_topology=False).coords:
                        pt = [round(x,6),round(y,6)]
                        if not points or pt!=points[-1]:
                            points.append(pt)
                    if len(points)<2:
                        continue
                    if len(points)>MAX_POINTS-count or len(features)>=MAX_FEATURES:
                        return context
                    features.append({"type":"Feature","properties":props,
                                     "geometry":{"type":"LineString","coordinates":points}})
                    count += len(points)
    return context
