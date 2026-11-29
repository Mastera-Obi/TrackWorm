"""A small transparent elevation of a real KN5 specimen, using its triangles and UVs."""
import base64
from io import BytesIO

import numpy as np
from PIL import Image


def tree_thumbnail(tree, materials, size=150):
    pixels=np.zeros((size,size,4),dtype=np.uint8)
    zbuffer=np.full((size,size),-np.inf,dtype=np.float32)
    views=[];textures={}
    for m in tree["meshes"]:
        key=m["material"]
        if key not in textures:
            with Image.open(BytesIO(base64.b64decode(materials[key]["diffuse"]))) as img:
                textures[key]=np.asarray(img.convert("RGBA"))
        points=np.asarray(m["positions"])*[tree.get("radius_height",.45),1.,tree.get("radius_height",.45)]
        depth=points[:,0]*.49+points[:,2]*.87
        projected=np.column_stack((points[:,0]*.87-points[:,2]*.49,-points[:,1]+depth*.10))
        views.append((projected, depth+points[:,1]*.10,np.asarray(m["uvs"]),np.asarray(m["normals"]),m["triangles"],key))
    window=np.concatenate([item[0] for item in views])
    lo,hi=window.min(axis=0),window.max(axis=0)
    scale=(size-8)/max(.001,max(hi-lo))
    for xy,depth,uv,normals,triangles,key in views:
        xy=(xy-(lo+hi)*.5)*scale+size*.5
        tex=textures[key]
        for face in triangles:
            ix=np.asarray(face)
            a,b,c=xy[ix]
            d=(b[1]-c[1])*(a[0]-c[0])+(c[0]-b[0])*(a[1]-c[1])
            if abs(d)<.001:continue
            x0,y0=np.maximum(0,np.floor(xy[ix].min(axis=0))).astype(int)
            x1,y1=np.minimum(size-1,np.ceil(xy[ix].max(axis=0))).astype(int)
            if x0>x1 or y0>y1:continue
            yy,xx=np.mgrid[y0:y1+1,x0:x1+1]+.5
            wa=((b[1]-c[1])*(xx-c[0])+(c[0]-b[0])*(yy-c[1]))/d
            wb=((c[1]-a[1])*(xx-c[0])+(a[0]-c[0])*(yy-c[1]))/d
            wc=1-wa-wb;z=wa*depth[ix[0]]+wb*depth[ix[1]]+wc*depth[ix[2]]
            old=zbuffer[y0:y1+1,x0:x1+1]
            use=(wa>=0)&(wb>=0)&(wc>=0)&(z>old)
            if not use.any():continue
            coord=wa[:,:,None]*uv[ix[0]]+wb[:,:,None]*uv[ix[1]]+wc[:,:,None]*uv[ix[2]]
            sample=tex[(np.mod(-coord[:,:,1],1)*tex.shape[0]).astype(int),(np.mod(coord[:,:,0],1)*tex.shape[1]).astype(int)]
            if materials[key].get("alpha_test"):use&=sample[:,:,3]>=109
            if not use.any():continue
            shaded=sample[use].copy()
            illumination=.80+.30*max(0.,float(normals[ix].mean(axis=0)@np.array([-.4,.8,.35])))
            shaded[:,:3]=np.clip(shaded[:,:3]*illumination,0,255).astype(np.uint8)
            shaded[:,3]=255
            pixels[y0:y1+1,x0:x1+1][use]=shaded;old[use]=z[use]
    stream=BytesIO();Image.fromarray(pixels).save(stream,format="WEBP",quality=84)
    return "data:image/webp;base64,"+base64.b64encode(stream.getvalue()).decode("ascii")
