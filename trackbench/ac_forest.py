"""Local AC tree geometry and textures. Originals are read only when a user builds a project."""

from collections import OrderedDict, defaultdict
from dataclasses import replace
import math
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
    used=set()
    for i,(ids,c,h) in enumerate(cards):
        if i in used:continue
        nearby=[j for j,(_,other,height) in enumerate(cards) if j not in used and abs(height-h)<.31*h and
                abs(other[1]-c[1])<h*.18 and np.linalg.norm((other-c)[[0,2]])<max(.38,.095*h)]
        selection=sum((cards[j][0] for j in nearby),[])
        if len(selection)<4 or len(selection)>1500:continue
        subset=faces[selection]
        ix,reverse=np.unique(subset,return_inverse=True)
        if _shape(v[ix]) is not None:
            used.update(nearby)
            yield v[ix],reverse.reshape(-1,3)


def _candidates(doc,progress):
    groups=defaultdict(list)
    for m in doc.meshes:
        mat=doc.materials[m.material_id]
        label=m.name+" "+mat.name+" "+mat.shader
        if not (m.visible and m.renderable and m.active and _FOLIAGE.search(label) and not _EXCLUDE.search(label)
                and mat.textures.get("txDiffuse") and m.index_count>=9):continue
        root=_SUB.sub("",m.name)
        groups[(m.parent,root)].append(m)
    def order(group):
        nodes=group[1]
        return (not (len(nodes)>1 and any("bark" in doc.materials[m.material_id].name.lower()
                                            for m in nodes)),sum(m.index_count for m in nodes))
    detailed,low,batches=[],[],[]
    seen=set()
    for (_,name),nodes in sorted(groups.items(),key=order):
        checkpoint(progress)
        total=sum(m.index_count//3 for m in nodes)
        if total>2200:
            if len(nodes)==1:batches.append(nodes[0])
            continue
        if len(detailed)>=3 and len(low)>=2:break
        mats=tuple(m.material_id for m in nodes)
        sig=(total,mats)
        if sig in seen:continue
        parts=[(m,*doc.geometry(m)) for m in nodes]
        points=np.concatenate([v[:,:3] for _,v,_ in parts])
        bounds=_shape(points)
        if bounds is None:
            if len(nodes)==1:batches.append(nodes[0])
            continue
        if not any("tree" in doc.materials[m.material_id].shader.lower() or doc.materials[m.material_id].alpha_test or
                   re.search("leav|foliage|bush",doc.materials[m.material_id].name,re.I) for m in nodes):continue
        seen.add(sig)
        row=(name,parts)
        if total<=100:
            if len(low)<2:low.append(row)
        elif len(detailed)<3:detailed.append(row)
    if not low:
        for m in sorted(batches,key=lambda m:m.index_count)[:10]:
            checkpoint(progress)
            v,f=doc.geometry(m)
            for i,(vertices,faces) in enumerate(_component_trees(v,f)):
                if 4<=len(faces)<=100:
                    low.append((m.name+" #"+str(i+1),[(m,vertices,faces)]));break
            if low:break
    return detailed+low


def _files(ac_root,track):
    if track:yield from ac_kn5_files(ac_root,track);return
    visited=set()
    for pick in ("ks_brands_hatch","ks_vallelunga","ks_nordschleife",None):
        for p in ac_kn5_files(ac_root,pick):
            if p not in visited:
                visited.add(p);yield p


def _texture(doc,mat):
    name=mat.textures["txDiffuse"]
    diffuse=normalized_png(doc.texture_bytes(name))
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
    for name,parts in candidates:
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
        trees.append({"name":name,"cost":total,"radius_height":round(radius/height,4),"meshes":meshes})
    if not trees:raise ValueError("这个赛道没有可独立提取的立体树。")
    if all(t["cost"]>105 for t in trees):
        distant=_distant_copy(min(trees,key=lambda t:t["cost"]))
        if distant:trees.append(distant)
    from .ac_tree_preview import tree_thumbnail
    for tree in trees:
        checkpoint(progress)
        tree["thumbnail"]=tree_thumbnail(tree,materials)
    return {"forest":{"track":doc.path.parent.name,"file":doc.path.name,"templates":trees},"materials":materials}


def _read_bank(ac_root,track,progress=None):
    for path in _files(ac_root,track):
        checkpoint(progress)
        try:
            stat=path.stat()
            key=(str(path),stat.st_mtime_ns,stat.st_size)
            with _BANK_LOCK:
                bank=_BANK_CACHE.get(key)
            if bank is None:
                doc=read_kn5(path);rows=_candidates(doc,progress)
                bank=_bank(doc,rows,progress) if rows else {}
                with _BANK_LOCK:
                    _BANK_CACHE[key]=bank
                    if len(_BANK_CACHE)>24:_BANK_CACHE.popitem(last=False)
            if bank:return bank
        except (OSError,ValueError,IndexError,OverflowError):continue
    return {}


def list_tree_assets(ac_root,track=None):
    forest=_read_bank(ac_root,track).get("forest",{})
    return [{"track":forest["track"],"file":forest["file"],"name":t["name"],"triangles":t["cost"],
             "materials":len(t["meshes"])} for t in forest.get("templates",())]


def load_tree_asset(ac_root,selection):
    track=selection.get("track") if isinstance(selection,dict) else selection
    return _read_bank(ac_root,track)


def validate_forest(forest,materials):
    if not isinstance(forest,dict) or not isinstance(forest.get("templates"),list) or not 1<=len(forest["templates"])<=8:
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
    bank=_read_bank(ac_root,getattr(settings,"asset_track","") or None,progress)
    if not bank:
        summary["trees"]={"mode":"bundled","reason":"在所选范围未找到可独立识别的立体树网格和内嵌纹理。"}
        return model,summary
    model=attach_tree_assets(model,scene,bank)
    summary["mode"]="local"
    forest=bank["forest"]
    summary["trees"]={"mode":"local","track":forest["track"],"file":forest["file"],
                      "models":[{"name":t["name"],"triangles":t["cost"],"materials":len(t["meshes"])} for t in forest["templates"]]}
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
        tree=specimen_template(species[i],templates) if i in detailed and i<len(species) else choice[seed%len(choice)]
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
