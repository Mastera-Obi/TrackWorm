"""Optional metre-scale Z-up greybox for BeamNG level authoring."""
from datetime import datetime,timezone
from .progress import checkpoint, update
from ..materials import MATERIALS

def export_dae(model,path,progress=None):
    meshes=[m for m in model.meshes if len(m.triangles) and m.material not in ("leaf_cards","bark","vegetation")
            and not m.material.startswith("ac_tree_")]
    if not meshes:
        raise ValueError("没有可用于 DAE 的静态网格。")
    materials=sorted({m.material for m in meshes})
    with path.open("w",encoding="utf8",newline="\n") as file:
        put=file.write
        put('<?xml version="1.0" encoding="utf-8"?>\n<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" version="1.4.1">')
        stamp=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        put('<asset><contributor><authoring_tool>TrackWorm</authoring_tool></contributor>'
            f'<created>{stamp}</created><modified>{stamp}</modified>'
            '<unit name="meter" meter="1"/><up_axis>Z_UP</up_axis></asset>')
        put('<library_effects>')
        for key in materials:
            color=" ".join(f"{c/255:.5f}" for c in MATERIALS[key][1])
            put(f'<effect id="{key}-fx"><profile_COMMON><technique sid="common"><lambert>'
                f'<diffuse><color>{color} 1</color></diffuse></lambert></technique></profile_COMMON></effect>')
        put('</library_effects><library_materials>')
        for key in materials:
            put(f'<material id="mat-{key}" name="tw_{key}"><instance_effect url="#{key}-fx"/></material>')
        put('</library_materials><library_geometries>')
        for i,m in enumerate(meshes):
            update(progress,100*i/len(meshes),"正在写入 DAE 模型")
            ident=f"tw_{m.material}_{i}"
            put(f'<geometry id="{ident}" name="{ident}"><mesh>')
            for label,data,axes in (("pos",m.positions,"XYZ"),("nrm",m.normals,"XYZ"),("tex",m.uvs,"ST")):
                name=ident+"-"+label
                put(f'<source id="{name}"><float_array id="{name}-a" count="{len(data)*len(axes)}">')
                for j in range(0,len(data),2048):
                    checkpoint(progress)
                    chunk=data[j:j+2048]
                    if label=='tex':
                        put(" ".join(f"{u:.8g} {1-v:.8g}" for u,v in chunk)+" ")
                    else:
                        put(" ".join(f"{x:.9g} {-z:.9g} {y:.9g}" for x,y,z in chunk)+" ")
                put(f'</float_array><technique_common><accessor source="#{name}-a" count="{len(data)}" stride="{len(axes)}">')
                for a in axes:
                    put(f'<param name="{a}" type="float"/>')
                put('</accessor></technique_common></source>')
            put(f'<vertices id="{ident}-v"><input semantic="POSITION" source="#{ident}-pos"/></vertices>'
                f'<triangles count="{len(m.triangles)}" material="slot"><input semantic="VERTEX" source="#{ident}-v" offset="0"/>'
                f'<input semantic="NORMAL" source="#{ident}-nrm" offset="0"/>'
                f'<input semantic="TEXCOORD" source="#{ident}-tex" offset="0" set="0"/><p>')
            for j in range(0,len(m.triangles),4096):
                checkpoint(progress)
                put(" ".join(f"{a} {b} {c}" for a,b,c in m.triangles[j:j+4096])+" ")
            put('</p></triangles></mesh></geometry>\n')
        put('</library_geometries><library_visual_scenes><visual_scene id="Scene" name="Scene">')
        for i,m in enumerate(meshes):
            ident=f"tw_{m.material}_{i}"
            put(f'<node id="node{i}" name="{ident}"><instance_geometry url="#{ident}"><bind_material>'
                f'<technique_common><instance_material symbol="slot" target="#mat-{m.material}"/></technique_common>'
                '</bind_material></instance_geometry></node>')
        put('</visual_scene></library_visual_scenes><scene><instance_visual_scene url="#Scene"/></scene></COLLADA>')
    return {"format":"dae","meshes":len(meshes),"triangles":sum(len(m.triangles) for m in meshes)}
