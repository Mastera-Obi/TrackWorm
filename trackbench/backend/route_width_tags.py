"""Bind navigation geometry to its real OSM carriageway using adjacent node IDs."""
from collections import defaultdict
from dataclasses import replace
from hashlib import sha256
import json
from math import ceil
from pathlib import Path
import re
from urllib.parse import urlencode, urlsplit

from ..route import distance
from .osm import (ASIA_OVERPASS, DEFAULT_OVERPASS, MOTOR_CLASSES, ProviderFailure, _cache_file, _load_cache,
                  _parse_overpass, _put_cache, provider_download)
from .progress import checkpoint

LIMIT=6*1024*1024


def _cached_tiles(cache, routes, progress):
    """Read only bounded, indexed coverage intersecting the trip, including prior area builds."""
    points=[p for r in routes for p in r.points[::max(1,len(r.points)//256)]]
    root=Path(cache)/"osm"
    files=set()
    for index in sorted((root/"coverage").glob("*.json"))[:256]:
        checkpoint(progress)
        record=_load_cache(index,8192,json.loads)
        if not isinstance(record,dict):
            continue
        for part in record.get("pieces",[]):
            if not isinstance(part,dict) or not re.fullmatch(r"[a-f0-9]{64}\.json",str(part.get("file",""))):
                continue
            bounds=part.get("bounds")
            if not isinstance(bounds,list) or len(bounds)!=4 or not all(type(v) in (int,float) for v in bounds):
                continue
            south,west,north,east=bounds
            if any(south<=p.lat<=north and west<=p.lon<=east for p in points):
                files.add(root/"roads"/part["file"])
    for path in sorted(files)[:8]:
        result=_load_cache(path,LIMIT,lambda raw:_parse_overpass(raw,"OSM cached area",allow_empty=True,progress=progress),progress)
        if result:
            yield result


def _route_network(cache, routes, progress):
    positive=[n for r in routes for n in r.osm_node_ids if n>0]
    if not positive:
        return
    stride=max(4,ceil(len(positive)/220))
    ids=sorted({*positive[::stride],positive[-1]})
    legacy="[out:json][timeout:6];node(id:"+",".join(map(str,ids))+");way(bn)[highway];out geom;"
    # Reuse the existing request and limit optional context to the sampled route.
    extra='way(around.pts:110)[natural=water];way(around.pts:110)[waterway~"^(river|stream|riverbank|canal)$"];'
    if max(r.length_m for r in routes)<12000:
        extra+='way(around.pts:90)[landuse~"^(residential|commercial|industrial|reservoir|basin|retail)$"];'
    if max(r.length_m for r in routes)<3500:
        extra+='way(around.pts:65)[building];'
    query="[out:json][timeout:6];node(id:"+",".join(map(str,ids))+")->.pts;(way(bn.pts)[highway];"+extra+");out geom;"
    first=routes[0].points[0]
    providers=(ASIA_OVERPASS,DEFAULT_OVERPASS) if 0<first.lat<60 and 70<first.lon<151 else (DEFAULT_OVERPASS,)
    def parse(raw):
        return _parse_overpass(raw,"OSM route tags",allow_empty=True,progress=progress),sha256(raw).hexdigest()
    path=_cache_file(cache,"route-attributes",query)
    source=_load_cache(path,LIMIT,parse,progress) or _load_cache(_cache_file(cache,"route-attributes",legacy),LIMIT,parse,progress)
    if source:
        matching,digest=source
        yield matching,digest,"cached"
        return
    for provider in providers:
        checkpoint(progress)
        try:
            raw=provider_download(provider+"?"+urlencode({"data":query}),"沿路 OSM 属性",LIMIT,4,cache,progress=progress)
            matching,digest=parse(raw)
        except (ProviderFailure, ValueError):
            continue
        if matching.ways:
            _put_cache(path,raw)
            yield matching,digest,urlsplit(provider).hostname
            return


def enrich_route(network, routes, cache, progress=None):
    if not any(r.osm_node_ids for r in routes):
        return network,routes
    nodes={}
    ways={}
    sources=[]
    features={w.id:w for w in network.scenery}
    for part in _cached_tiles(cache,routes,progress):
        nodes.update(part.nodes);ways.update((w.id,w) for w in part.ways)
        features.update((w.id,w) for w in part.scenery)
    for part,digest,_ in _route_network(cache,routes,progress):
        nodes.update(part.nodes);ways.update((w.id,w) for w in part.ways)
        features.update((w.id,w) for w in part.scenery)
        sources.append({"provider":"OpenStreetMap via Overpass","response_sha256":digest})
    lookup=defaultdict(set)
    wanted={tuple(sorted((str(a),str(b)))) for r in routes for a,b in zip(r.osm_node_ids,r.osm_node_ids[1:]) if a and b and a!=b}
    for i,way in enumerate(ways.values()):
        if i%64==0:checkpoint(progress)
        if way.tags.get("highway") in MOTOR_CLASSES:
            for a,b in zip(way.nodes,way.nodes[1:]):
                key=tuple(sorted((a,b)))
                if key in wanted:
                    lookup[key].add(way.id)
    matched=0
    enriched=[]
    for r in routes:
        assigned=list(r.way_ids)
        for i,(a,b) in enumerate(zip(r.osm_node_ids,r.osm_node_ids[1:])):
            if i%256==0:checkpoint(progress)
            a,b=str(a),str(b)
            choice=lookup.get(tuple(sorted((a,b))),())
            if len(choice)==1 and a in nodes and b in nodes:
                # An outdated/simplified response can align two IDs with different geometry.
                if distance(nodes[a],r.points[i])<=15 and distance(nodes[b],r.points[i+1])<=15:
                    assigned[i]=next(iter(choice))
                    matched+=1
        enriched.append(replace(r,way_ids=tuple(assigned)))
    info={"matched_edges":matched,"total_edges":sum(len(r.way_ids) for r in routes),"responses":sources}
    provenance={**(network.provenance or {}),"osm_carriageway_match":info}
    return replace(network,nodes={**network.nodes,**nodes},ways=(*network.ways,*ways.values()),scenery=tuple(features.values()),provenance=provenance),enriched
