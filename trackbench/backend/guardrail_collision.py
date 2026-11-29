"""Derive continuous, closed AC collision barriers from the rendered beam and pavement."""
from math import hypot

import numpy as np
import shapely

from ..geometry import _finish_mesh
from .progress import checkpoint


# The visible 17–18 cm beam is centred 0.85 m outside ordinary pavement.
# Broaden chiefly away from traffic; keep the open ends of each real rail run.
ROAD_FACING_EXTENSION = .20
OUTER_EXTENSION = .40
TOP_LIFT = .56
BOTTOM_DROP = 1.18


class PavementIndex:
    """Nearby drivable triangles, with a height filter for crossings on separate levels."""
    def __init__(self, meshes):
        xyz = [np.asarray(mesh.positions,dtype=float)[np.asarray(mesh.triangles)]
               for mesh in meshes if mesh.triangles]
        if xyz:
            triangles = np.concatenate(xyz)
            self.polygons = shapely.polygons(triangles[:,:,(0,2)])
            self.heights = triangles[:,:,1].mean(axis=1)
        else:
            self.polygons = np.empty(0,dtype=object)
            self.heights = np.empty(0)
        self.tree = shapely.STRtree(self.polygons)

    def extensions(self, vertices, across, progress):
        result = np.full(len(vertices),(ROAD_FACING_EXTENSION+OUTER_EXTENSION)*.5)
        if not len(self.polygons):
            return result
        for start in range(0,len(vertices),4096):
            checkpoint(progress)
            stop = min(len(vertices),start+4096)
            xy = vertices[start:stop][:,(0,2)]
            batch = len(xy)
            unit = across[start:stop]
            own, near = self.tree.query(shapely.points(xy), predicate="dwithin", distance=3.0)
            same_level = abs(self.heights[near] - (vertices[start:stop,1][own]-.88))<=1.6
            own,near = own[same_level],near[same_level]
            if not len(own):
                continue
            poly = self.polygons[near]
            forward,back = np.full(batch,np.inf),np.full(batch,np.inf)
            np.minimum.at(forward,own,shapely.distance(shapely.points(xy+.7*unit)[own],poly))
            np.minimum.at(back,own,shapely.distance(shapely.points(xy-.7*unit)[own],poly))
            batch_result = result[start:stop]
            batch_result[forward+.035<back] = ROAD_FACING_EXTENSION
            batch_result[back+.035<forward] = OUTER_EXTENSION
        return result


def _transverse_pairs(first,second):
    # Each beam quad is exported as two adjacent triangles. Exclude the shared
    # diagonal, then identify the opposing cross-sections from their actual lengths.
    common = set(first).intersection(second)
    if len(common)!=2:
        return ()
    p,q = sorted(common)
    a, = set(first)-common
    b, = set(second)-common
    candidates = (((a,p),(b,q)), ((a,q),(b,p)))
    def score(pairs):
        return sum(abs(hypot(a[0]-b[0],a[2]-b[2])-.175)+abs(a[1]-b[1]) for a,b in pairs)
    return min(candidates,key=score)


def _ward(points):
    a,b,c = points
    return (b[2]-a[2])*(c[0]-a[0])-(b[0]-a[0])*(c[2]-a[2])


def guardrail_wall(mesh, progress=None, *, pavement=None):
    """Weld individual beam strips; retain all real entrances and underneath clearance."""
    heights = {}
    for x,y,z in mesh.positions:
        heights.setdefault((x,z),set()).add(y)
    def is_top(p):
        x,y,z = p
        levels = heights[x,z]
        # Preserve a lower deck when another elevated run passes the same x/z.
        return y>=max(levels)-.0001 or any(.359<y-v<.361 or .779<y-v<.781 for v in levels)

    top_points, top_faces, ids, boundary, mates = [], [], {}, {}, {}
    for i in range(0,len(mesh.triangles)-1,2):
        if not i%2048:
            checkpoint(progress)
        faces = [tuple(tuple(mesh.positions[j]) for j in f) for f in mesh.triangles[i:i+2]]
        if any(not is_top(v) for face in faces for v in face):
            continue
        signed = [_ward(face) for face in faces]
        if any(abs(n)<1.e-9 for n in signed):
            continue
        pairs = _transverse_pairs(*faces)
        if not pairs:
            continue
        for a,b in pairs:
            mates[a],mates[b] = b,a
        for face,normal in zip(faces,signed):
            tri = []
            for v in (face if normal>0 else reversed(face)):
                if v not in ids:
                    ids[v] = len(top_points)
                    top_points.append(v)
                tri.append(ids[v])
            top_faces.append(tuple(tri))
            for p,q in zip(tri,tri[1:]+tri[:1]):
                if (q,p) in boundary:
                    del boundary[q,p]
                else:
                    boundary[p,q]=None
    if not top_faces:
        return None

    original = np.asarray(top_points)
    mate = np.asarray([ids[mates[v]] for v in top_points])
    direction = (original-original[mate])[:,(0,2)]
    widths = np.linalg.norm(direction,axis=1)
    direction /= np.maximum(widths[:,None],1e-10)
    extension = ((pavement or PavementIndex(())).extensions(original,direction,progress))
    moved = original.copy()
    indices = np.asarray(top_faces)
    # Very tight inside mitres can leave less room than the nominal outward
    # extension. Reduce only affected stations until every top face keeps its winding.
    for _ in range(16):
        moved[:,(0,2)] = original[:,(0,2)]+direction*extension[:,None]
        a,b,c = (moved[indices[:,j]] for j in (0,1,2))
        area = (b[:,2]-a[:,2])*(c[:,0]-a[:,0])-(b[:,0]-a[:,0])*(c[:,2]-a[:,2])
        invalid = area<=1e-9
        if not invalid.any():
            break
        edges = indices[invalid].ravel()
        extension[np.union1d(edges,mate[edges])] *= .5
    top = moved.copy()
    top[:,1] += TOP_LIFT
    moved[:,1] -= BOTTOM_DROP
    positions = [tuple(v) for v in np.concatenate((top,moved)).tolist()]
    count = len(top)
    faces = top_faces+[(c+count,b+count,a+count) for a,b,c in top_faces]
    for a,b in boundary:
        faces.extend(((b,a,a+count),(b,a+count,b+count)))
    uvs = [(x*.25,z*.25) for x,_,z in positions]
    return _finish_mesh("guardrail_collision","rail",positions,faces,uvs,progress=progress)
