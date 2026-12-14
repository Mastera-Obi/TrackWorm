"""Local AC tree geometry and textures. Originals are read only when a user builds a project."""

from collections import OrderedDict, defaultdict
from dataclasses import replace
import math
import hashlib
from pathlib import Path
import re
from threading import Lock

import numpy as np
from shapely.geometry import Point
from shapely.strtree import STRtree

from .ac_assets import ac_kn5_files, read_kn5
from .backend.progress import checkpoint, section, update
from .backend.scenery import AUTO_MESHES, LEAF_FAMILIES, PHOTO_CROWN_BLOCK
from .geometry import Mesh
from .local_materials import normalized_png
from .materials import LOCAL_TREE_MATERIALS, is_road


_FOLIAGE=re.compile(r"tree|bark|trunk|leav|branch|pine|birch|bush|arbust|alber|cedar|crown|foliage|shrub",re.I)
_EXCLUDE=re.compile(r"shadow|treeline|treesline|skybox|backdrop|horizon|collision|terrain|ground",re.I)
_POT=re.compile(r"vase|flower.?pot|planter|potted|bonsai|vaso|fioriera|盆栽|花盆|(?:^|[_. -])pot(?:$|[_. -])",re.I)
_SUB=re.compile(r"[_.$-]sub[._-]?\d+$",re.I)
_MANUAL=(("TW_PLANT_CROWNS","TW_PLANT_STEMS"),("TW_PLANT_PHOTO_CROWNS","TW_PLANT_PHOTO_STEMS"))
_BANK_CACHE=OrderedDict()
_BANK_LOCK=Lock()


def _shape(points):
    lo=points[:,:3].min(axis=0);hi=points[:,:3].max(axis=0);span=hi-lo
    if not (.45<=span[1]<=38 and .42<=min(span[0],span[2]) and max(span[0],span[2])<=28
            and .13<=max(span[0],span[2])/span[1]<=3.9):return None
    # A single diagonal card has an X/Z box but only one horizontal spatial eigenvalue.
    spread=np.linalg.eigvalsh(np.cov(points[:,[0,2]].T))
    if spread[0]<.035*max(.01,spread[1]):return None
    return (lo,hi)


def _component_trees(v,faces):
    """Some stock KN5s batch dozens of multi-plane trees in one mesh."""
    _,weld=np.unique(np.round(v[:,:3]*8).astype(np.int32),axis=0,return_inverse=True)
    merged=list(range(int(weld.max())+1))
    def root(i):
        while i!=merged[i]:
            merged[i]=merged[merged[i]];i=merged[i]
        return i
    for a,b,c in weld[faces]:
        anchor=root(a);merged[root(b)]=anchor;merged[root(c)]=anchor
    groups=defaultdict(list)
    for i,face in enumerate(faces): groups[root(weld[face[0]])].append(i)
    cards=[]
    for ids in groups.values():
        if not 2<=len(ids)<=1500:continue
        points=v[np.unique(faces[ids]),:3]
        lo,hi=points.min(axis=0),points.max(axis=0)
        if .5<hi[1]-lo[1]<35 and max((hi-lo)[[0,2]])<24:
            cards.append((ids,(lo+hi)*.5,hi[1]-lo[1]))
    # Neighbouring crossed cards share a centre. Avoid a quadratic scan of
    # road-sized forest batches; tall cards may be up to 3.33 m apart.
    bins=defaultdict(list)
    for j,(_,c,h) in enumerate(cards):bins[math.floor(c[0]/4),math.floor(c[2]/4)].append(j)
    used=set()
    for i,(ids,c,h) in enumerate(cards):
        if i in used:continue
        bx,bz=math.floor(c[0]/4),math.floor(c[2]/4)
        local=(j for dx in (-1,0,1) for dz in (-1,0,1) for j in bins.get((bx+dx,bz+dz),()))
        nearby=[j for j in local for _,other,height in (cards[j],) if j not in used and abs(height-h)<.31*h and
                abs(other[1]-c[1])<h*.18 and np.linalg.norm((other-c)[[0,2]])<max(.38,.095*h)]
        selection=sum((cards[j][0] for j in nearby),[])
        if len(selection)<4 or len(selection)>1500:continue
        subset=faces[selection]
        ix,reverse=np.unique(subset,return_inverse=True)
        if _shape(v[ix]) is not None:
            used.update(nearby)
            yield v[ix],reverse.reshape(-1,3)


def _candidates(doc,progress,excluded=None):
    """Sample each material family before filling remaining slots by merit."""
    groups=defaultdict(list)
    for m in doc.meshes:
        mat=doc.materials[m.material_id]
        label=" ".join([m.name,mat.name,mat.shader,mat.textures.get("txDiffuse","")])
        if not (m.visible and m.renderable and m.active and _FOLIAGE.search(label)
                and mat.textures.get("txDiffuse") and m.index_count>=9):continue
        if _POT.search(label) or _EXCLUDE.search(label):
            if excluded is not None:
                excluded[mat.name]="盆器或装饰植物" if _POT.search(label) else "背景、阴影或整片树林"
            continue
        groups[(m.parent,_SUB.sub("",m.name))].append(m)
    buckets=defaultdict(dict)
    batches=defaultdict(list)
    def consider(name,parts):
        points=np.concatenate([v[:,:3] for _,v,_ in parts])
        bounds=_shape(points)
        if bounds is None:return False
        dims=bounds[1]-bounds[0]
        h=float(dims[1]);ratio=float(max(dims[0],dims[2])/h)
        if h<2.8 or ratio>1.85 or ratio<.18:return False
        # UV islands distinguish trees in one atlas. Offset by whole repeats
        # is irrelevant; use tile centre and extent, never world position.
        key=[]
        for m,v,_ in parts:
            uv=v[:,6:8].astype(float)
            if not np.isfinite(uv).all():return False
            key.append((m.material_id,*np.rint(((uv.max(0)+uv.min(0))*.5%1)*64).astype(int)%64,
                        *np.rint(np.ptp(uv,axis=0)*64).astype(int)))
        cost=sum(len(f) for _,_,f in parts)
        if cost>100:key.append(cost)
        score=round(42+14*(len(parts)>1)+13*(cost>=8)+15*(h>=4.2)+10*(.3<=ratio<=1.45)
                    +10*any(re.search("tree|pine|alber|cedar|palm",doc.materials[m.material_id].name,re.I) for m,_,_ in parts))
        family=buckets[tuple(m.material_id for m,_,_ in parts)]
        old=family.get(tuple(key))
        if not old or score>old[0]:family[tuple(key)]=(score,name,parts,tuple(key))
        return True
    for i,((_,name),nodes) in enumerate(groups.items()):
        if i%64==0:checkpoint(progress)
        if not any("tree" in doc.materials[m.material_id].shader.lower() or doc.materials[m.material_id].alpha_test or
                   re.search("leav|foliage|bush",doc.materials[m.material_id].name,re.I) for m in nodes):continue
        if sum(m.index_count for m in nodes)<=6600 and consider(name,[(m,*doc.geometry(m)) for m in nodes]):continue
        if len(nodes)==1:batches[nodes[0].material_id].append(nodes[0])
    for mid,group in batches.items():
        # Bound work on very large race tracks; sample across the whole file.
        group.sort(key=lambda m:m.index_count)
        for j in np.linspace(0,len(group)-1,min(8,len(group)),dtype=int):
            checkpoint(progress)
            m=group[j]
            v,f=doc.geometry(m)
            for i,(vertices,faces) in enumerate(_component_trees(v,f)):
                if i%32==0:checkpoint(progress)
                if len(faces)<=180:consider(m.name+" #"+str(i+1),[(m,vertices,faces)])
                if i>=95:break
            if len(buckets[(mid,)])>=16:break
    rows=[sorted(v.values(),key=lambda a:-a[0]) for v in buckets.values()]
    rows.sort(key=lambda x:-(x[0][0] if x else 0))
    return [bucket[i] for i in range(12) for bucket in rows if i<len(bucket)][:12]


def _files(ac_root,track):
    if track:yield from ac_kn5_files(ac_root,track);return
    visited=set()
    for pick in ("ks_brands_hatch","ks_vallelunga","ks_nordschleife",None):
        for p in ac_kn5_files(ac_root,pick):
            if p not in visited:
                visited.add(p);yield p


def _texture(doc,mat):
    name=mat.textures["txDiffuse"]
    diffuse=normalized_png(doc.texture_bytes(name),limit=1024)
    source=f"{doc.path.parent.name}/{doc.path.name} · {mat.name} · {name}"
    record={"source":source,"diffuse":diffuse,
            "alpha_test":bool(mat.alpha_test or mat.blend or re.search(r"ksTree|ksGrass|PerPixelAT",mat.shader,re.I)),
            "shader_properties":{k:float(v) for k,v in mat.properties.items() if k in ("ksAmbient","ksDiffuse","ksSpecular","ksSpecularEXP","ksAlphaRef") and math.isfinite(v)}}
    normal=mat.textures.get("txNormal")
    if normal:
        try:record["normal_gl"]=normalized_png(doc.texture_bytes(normal),normal=True,flip_green=True)
        except (ValueError,OSError):pass
    return record


def _distant_copy(tree):
    """Cluster a copy using only source vertices/UV islands when a track has no separate LOD."""
    best=None
    for density in (5,4,3,2):
        models=[]
        for m in tree["meshes"]:
            p,n,uv,f=(np.asarray(m[k]) for k in ("positions","normals","uvs","triangles"))
            cells=np.round(p*np.array([density,2*density,density])).astype(int)
            # Keep distinct texture islands apart while retaining an original sample's UV.
            keys=np.column_stack((cells,np.floor(uv*2).astype(int)))
            _,indices,inverse=np.unique(keys,axis=0,return_index=True,return_inverse=True)
            faces=inverse[f]
            faces=faces[(faces[:,0]!=faces[:,1])&(faces[:,0]!=faces[:,2])&(faces[:,1]!=faces[:,2])]
            if not len(faces):continue
            _,unique=np.unique(np.sort(faces,axis=1),axis=0,return_index=True)
            faces=faces[np.sort(unique)]
            use,remap=np.unique(faces,return_inverse=True);survivors=indices[use]
            models.append({**m,"positions":p[survivors].tolist(),"normals":n[survivors].tolist(),
                           "uvs":uv[survivors].tolist(),"triangles":remap.reshape(-1,3).tolist()})
        total=sum(len(m["triangles"]) for m in models)
        if 8<=total<tree["cost"] and (best is None or total<best["cost"]):
            best={**tree,"name":tree["name"]+" · LOD","cost":total,"meshes":models}
        if best and best["cost"]<=100:break
    return best


def _bank(doc,candidates,progress):
    slots={};materials={};trees=[]
    for score,name,parts,key in candidates:
        checkpoint(progress)
        points=np.concatenate([v[:,:3] for _,v,_ in parts])
        bounds=_shape(points)
        if bounds is None:continue
        lo,hi=bounds
        root=(lo+hi)*.5
        # Centre a complete native tree on the actual base of its trunk when available.
        trunk=next((v for m,v,_ in parts if re.search("bark|trunk",doc.materials[m.material_id].name,re.I)),None)
        if trunk is not None:
            floor=trunk[trunk[:,1]<=trunk[:,1].min()+.18]
            if len(floor):root[[0,2]]=floor[:,[0,2]].mean(axis=0)
        root[1]=lo[1];height=float(hi[1]-lo[1])
        radius=max(.1,float(np.linalg.norm((points-root)[:,[0,2]],axis=1).max()))
        meshes=[]
        for mesh,vertices,faces in parts:
            valid=(faces[:,0]!=faces[:,1])&(faces[:,0]!=faces[:,2])&(faces[:,1]!=faces[:,2])
            faces=faces[valid]
            if not len(faces):continue
            mid=mesh.material_id
            if mid not in slots:
                if len(slots)>=len(LOCAL_TREE_MATERIALS):break
                slot=LOCAL_TREE_MATERIALS[len(slots)]
                material=_texture(doc,doc.materials[mid])
                slots[mid]=slot;materials[slot]=material
            positions=(vertices[:,:3]-root)/np.array([radius,height,radius])
            uv=vertices[:,6:8].copy();uv[:,1]*=-1.
            meshes.append({"name":mesh.name,"material":slots[mid],"positions":np.round(positions,6).tolist(),
                           "normals":np.round(vertices[:,3:6].astype(float),5).tolist(),"uvs":np.round(uv.astype(float),6).tolist(),
                           "triangles":faces.tolist()})
        if len(meshes)!=len(parts):continue
        total=sum(len(x["triangles"]) for x in meshes)
        signature=hashlib.sha256(repr((doc.path.name,name,key)).encode()).hexdigest()[:16]
        kind="立体乔木" if len(parts)>1 or total>100 else "交叉树片"
        trees.append({"name":name,"cost":total,"height_m":round(height,2),"kind":kind,"score":min(score,100),
                      "file":doc.path.name,"id":signature,"family":doc.materials[parts[-1][0].material_id].name,"radius_height":round(radius/height,4),"meshes":meshes})
    if not trees:raise ValueError("这个赛道没有可独立提取的立体树。")
    if len(trees)<12 and all(t["cost"]>105 for t in trees):
        distant=_distant_copy(min(trees,key=lambda t:t["cost"]))
        if distant:trees.append(distant)
    from .ac_tree_preview import tree_thumbnail
    for tree in trees:
        checkpoint(progress)
        tree["thumbnail"]=tree_thumbnail(tree,materials)
    return {"forest":{"track":doc.path.parent.name,"file":doc.path.name,"templates":trees},"materials":materials}


def _read_bank(ac_root,track,progress=None,*,level="balanced",skip=()):
    excluded={};banks=[];visited=0
    for path in _files(ac_root,track):
        checkpoint(progress)
        if visited>=48:break
        visited+=1
        try:
            stat=path.stat()
            key=(str(path),stat.st_mtime_ns,stat.st_size)
            with _BANK_LOCK:
                item=_BANK_CACHE.get(key)
            if item is None:
                reasons={}
                doc=read_kn5(path);rows=_candidates(doc,progress,reasons)
                item=(_bank(doc,rows,progress) if rows else {},reasons)
                with _BANK_LOCK:
                    _BANK_CACHE[key]=item
                    if len(_BANK_CACHE)>16:_BANK_CACHE.popitem(last=False)
            bank,reasons=item
            excluded.update(reasons)
            if bank:
                banks.append(bank)
                if not track or len(banks)>=5:break
        except (OSError,ValueError,IndexError,OverflowError):continue
    if not banks:return {}
    selected=[];slots={};materials={};seen=set()
    threshold={"strict":90,"balanced":78,"explore":60}[level]
    for i in range(12):
        for idx,bank in enumerate(banks):
            forest=bank["forest"]
            if len(forest["templates"])<=i or len(selected)>=12:continue
            t=forest["templates"][i]
            if t["score"]<threshold:continue
            keys=[(idx,m["material"]) for m in t["meshes"]]
            if len(set(keys)|set(slots))>len(LOCAL_TREE_MATERIALS):continue
            # Repeated source atlases can be split across several KN5s.
            sig=tuple((hashlib.sha256(bank["materials"][m["material"]]["diffuse"].encode()).digest()[:10],
                       tuple(np.rint(np.ptp(m["uvs"],axis=0)*64)),tuple(np.rint(np.mean([np.max(m["uvs"],axis=0),np.min(m["uvs"],axis=0)],axis=0)*64)%64))
                      for m in t["meshes"])+(t["cost"] if t["cost"]>100 or t["name"].endswith(" · LOD") else 0,)
            if sig in seen:continue
            seen.add(sig)
            for key in keys:
                if key not in slots:
                    slot=LOCAL_TREE_MATERIALS[len(slots)]
                    slots[key]=slot;materials[slot]=bank["materials"][key[1]]
            selected.append({**t,"meshes":[{**m,"material":slots[k]} for m,k in zip(t["meshes"],keys)]})
    selected=[t for t in selected if t["id"] not in skip]
    if not selected:return {}
    used={m["material"] for t in selected for m in t["meshes"]}
    materials={k:v for k,v in materials.items() if k in used}
    return {"forest":{"templates":selected,"track":banks[0]["forest"]["track"],
            "file":selected[0]["file"],"excluded":dict(list(excluded.items())[:15]),"scanned":visited},"materials":materials}


def tree_catalog(root,track,level):
    forest=_read_bank(root,track,level=level).get("forest",{})
    return {"trees":[{k:v for k,v in t.items() if k!="meshes"} for t in forest.get("templates",[]) if not t["name"].endswith(" · LOD")],
            "excluded":forest.get("excluded",{}),"scanned":forest.get("scanned",0)}


def list_tree_assets(ac_root,track=None):
    forest=_read_bank(ac_root,track).get("forest",{})
    return [{"track":forest["track"],"file":t["file"],"name":t["name"],"triangles":t["cost"],
             "materials":len(t["meshes"])} for t in forest.get("templates",())]


def load_tree_asset(ac_root,selection):
    track=selection.get("track") if isinstance(selection,dict) else selection
    return _read_bank(ac_root,track)


def validate_forest(forest,materials):
    if not isinstance(forest,dict) or not isinstance(forest.get("templates"),list) or not 1<=len(forest["templates"])<=12:
        raise ValueError("工程中的本地树模型无效。")
    species=forest.get("species",[])
    if not isinstance(species,list) or len(species)>30_000 or any(s not in LEAF_FAMILIES for s in species):
        raise ValueError("本地树的物种信息无效。")
    for tree in forest["templates"]:
        if (not isinstance(tree,dict) or not isinstance(tree.get("name"),str) or not isinstance(tree.get("meshes"),list)
                or not 1<=len(tree["meshes"])<=12):
            raise ValueError("本地树缺少网格。")
        faces=0
        for m in tree["meshes"]:
            if not isinstance(m,dict) or m.get("material") not in materials:raise ValueError("本地树缺少材质。")
            p,n,uv,f=(np.asarray(m[k]) for k in ("positions","normals","uvs","triangles"))
            if (p.ndim!=2 or p.shape[1]!=3 or not 3<=len(p)<=12000 or n.shape!=p.shape or uv.shape!=(len(p),2)
                    or f.ndim!=2 or f.shape[1]!=3 or not 1<=len(f)<=4000 or f.dtype.kind not in "ui" or f.min()<0 or f.max()>=len(p)
                    or not all(a.dtype.kind in "fiu" and np.isfinite(a).all() for a in (p,n,uv))):
                raise ValueError("本地树网格坐标或面编号无效。")
            faces+=len(f)
        if tree.get("cost")!=faces or faces>4200:raise ValueError("本地树的面数无效。")


def attach_tree_assets(model,scene,bank):
    forest={**bank["forest"],"species":[p.get("species","broadleaf") for p in scene.get("plant_instances",[]) if isinstance(p,dict)]}
    assets={**model.local_assets,"forest":forest,"materials":{**model.local_assets.get("materials",{}),**bank["materials"]}}
    return replace(model,local_assets=assets)


def specimen_template(species,templates):
    near=sorted((t for t in templates if t["cost"]>105 and not t["name"].endswith(" · LOD")),key=lambda t:t["cost"]) or list(templates)
    return near[list(LEAF_FAMILIES).index(species)%len(near)] if species in LEAF_FAMILIES else near[0]


def apply_local_scenery(model,scene,ac_root,settings,progress=None):
    if getattr(settings,"scenery_assets","auto")=="bundled" or not ac_root:
        return model,{"mode":"bundled","reason":"使用内置素材" if ac_root else "未找到本机 AC 目录"}
    from .ac_road_material import apply_local_road
    model,road=apply_local_road(model,scene,ac_root,settings,progress=section(progress,0,45))
    summary={"mode":"local" if road.get("mode")=="local_ac" else "bundled","road":road}
    if not settings.vegetation or not scene.get("vegetation_count"):return model,summary
    update(progress,48,"正在读取本机赛道树模型")
    bank=_read_bank(ac_root,getattr(settings,"asset_track","") or None,progress,level=settings.tree_filter,skip=settings.tree_skip)
    if not bank:
        summary["trees"]={"mode":"bundled","reason":"在所选范围未找到可独立识别的立体树网格和内嵌纹理。"}
        return model,summary
    model=attach_tree_assets(model,scene,bank)
    summary["mode"]="local"
    forest=bank["forest"]
    summary["trees"]={"mode":"local","track":forest["track"],"file":forest["file"],
                      "models":[{"name":t["name"],"triangles":t["cost"],"materials":len(t["meshes"]),"file":t["file"],"kind":t["kind"],"height_m":t["height_m"]} for t in forest["templates"]]}
    update(progress,100,"本机树模型与材质已嵌入工程")
    return model,summary


def render_meshes(model,progress=None):
    bank=getattr(model,"local_assets",{}).get("forest")
    if not bank:return model.meshes
    cached=model.__dict__.get("_resolved_forest")
    if cached is not None:return cached
    by_name={m.name:m for m in model.meshes};plants=[];replaced=set()
    for crown_name,stem_name in (AUTO_MESHES,*_MANUAL):
        crown,stem=by_name.get(crown_name),by_name.get(stem_name)
        if not crown or not stem:continue
        stride=PHOTO_CROWN_BLOCK[0] if crown.material=="leaf_cards" else 22
        if len(crown.positions)//stride!=len(stem.positions)//8:continue
        replaced.update((crown_name,stem_name))
        canopy=np.asarray(crown.positions).reshape(-1,stride,3);base=np.asarray(stem.positions).reshape(-1,8,3)
        roots=base[:,:4,:].mean(axis=1);roots[:,1]+=.16 if crown_name==AUTO_MESHES[0] else .06
        h=canopy[:,:,1].max(axis=1)-roots[:,1]
        r=np.linalg.norm((canopy-roots[:,None,:])[:,:,[0,2]],axis=2).max(axis=1)
        for v,height,radius in zip(roots,h,r):
            plants.append((v,float(height),float(radius),crown_name!=AUTO_MESHES[0]))
    if not plants:return model.meshes
    templates=sorted(bank["templates"],key=lambda t:t["cost"])
    low=[t for t in templates if t["cost"]<=105 or t["name"].endswith(" · LOD")] or templates[:1]
    near=[t for t in templates if t not in low] or low
    roads=[m for m in model.meshes if is_road(m.material)]
    samples=[Point(p[0],p[2]) for m in roads for p in m.positions[::max(1,len(m.positions)//3000)]]
    road=STRtree(samples) if samples else None
    ranking=[]
    for i,(root,h,r,hand) in enumerate(plants):
        point=Point(root[0],root[2]);dist=point.distance(samples[int(road.nearest(point))]) if road is not None else 0.
        ranking.append((not hand,dist+(i*.618%1)*18,i))
    # Preserve full stock branching at hand-placed/nearby sites. Large forests
    # use genuine volumetric stock low-detail trees, keeping geometry bounded.
    maximum=max(t["cost"] for t in near)
    high_count=max(12,min(len(plants),130_000//max(1,maximum)))
    detailed={row[2] for row in sorted(ranking)[:high_count]}
    buffers=defaultdict(lambda:[[],[],[],[],0])
    prepared={id(t):[(m["material"],np.asarray(m["positions"]),np.asarray(m["normals"]),np.asarray(m["uvs"]),np.asarray(m["triangles"],dtype=int))
                    for m in t["meshes"]] for t in templates}
    for i,(root,height,radius,hand) in enumerate(plants):
        if i%32==0:checkpoint(progress)
        choice=near if i in detailed else low
        if not choice:continue
        seed=abs(round(root[0]*19)+round(root[2]*37)*167)
        species=bank.get("species",())
        # Rotate comparable specimens by position; avoid stretching a broad
        # low shrub into a narrow, mature roadside tree.
        preferred=[t for t in choice if .42<=(t["radius_height"]*height/max(.1,radius))<=2.4]
        pool=preferred or choice
        tree=specimen_template(species[i],templates) if hand and i<len(species) else pool[seed%len(pool)]
        theta=seed*2.39996323
        c,s=math.cos(theta),math.sin(theta);rotation=np.array(((c,0,s),(0,1,0),(-s,0,c)))
        scale=np.array([max(.1,radius),max(.2,height),max(.1,radius)])
        for mat,p,n,uv,tri in prepared[id(tree)]:
            pos=(p*scale)@rotation+root
            normal=(n/scale)@rotation
            normal/=np.maximum(1.e-8,np.linalg.norm(normal,axis=1,keepdims=True))
            a,b,d,e,start=buffers[mat];a.append(pos);b.append(normal);d.append(uv);e.append(tri+start)
            buffers[mat][4]+=len(p)
    meshes=[m for m in model.meshes if m.name not in replaced]
    for mat,(positions,normals,uv,indices,count) in buffers.items():
        # Keep arrays here; persisted editable geometry and templates use the native project schema.
        meshes.append(Mesh("TW_IMPORTED_"+mat,mat,np.concatenate(positions),np.concatenate(indices),np.concatenate(normals),np.concatenate(uv)))
    result=tuple(meshes)
    model.__dict__["_resolved_forest"]=result
    return result
