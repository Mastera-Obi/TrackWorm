"""Metric, robust longitudinal fit. All heights and stations in metres."""
from collections import defaultdict
import numpy as np
from shapely.geometry import Point
from .progress import checkpoint


def _solve(y, weight, bend):
    """Solve (W + D2.T B D2)x = Wy by banded LDL, linear storage/time."""
    diagonal = weight.copy()
    diagonal[:-2] += bend
    diagonal[1:-1] += 4*bend
    diagonal[2:] += bend
    off = np.zeros(len(y)-1)
    off[:-1] -= 2*bend
    off[1:] -= 2*bend
    a, b, c, d = diagonal.tolist(), off.tolist(), bend.tolist(), (weight*y).tolist()
    for i in range(len(c)):
        p, q = b[i]/a[i], c[i]/a[i]
        a[i+1] -= p*b[i]
        a[i+2] -= q*c[i]
        b[i+1] -= p*c[i]
        d[i+1] -= p*d[i]
        d[i+2] -= q*d[i]
    p = b[-1]/a[-2]
    d[-1] = (d[-1]-p*d[-2])/(a[-1]-p*b[-1])
    d[-2] = (d[-2]-b[-1]*d[-1])/a[-2]
    for i in range(len(c)-1,-1,-1):
        d[i] = (d[i]-b[i]*d[i+1]-c[i]*d[i+2])/a[i]
    return np.asarray(d)


def align_observations(traces, lookup, samples, progress):
    """Project to one arm, align vertical datum globally and reject isolated GNSS errors."""
    bins = defaultdict(list)
    for i,(x,z,h) in enumerate(samples):
        if i%128 == 0:
            checkpoint(progress)
        point = Point(x,z)
        j,s = lookup.project(point)
        coords, step, heights, _ = traces[j]
        k = min(len(coords)-1,round(s/step))
        if np.linalg.norm(coords[k]-(x,z)) <= 10:
            bins[j,k].append(h)
    if len(bins) < 4:
        raise ValueError("与地面道路匹配的实测位置不足 4 个，请检查 WGS84 坐标、路线和日志。")
    delta = {(j,k): np.median(obs)-traces[j][2][k] for (j,k),obs in bins.items()}
    bias = np.median(list(delta.values()))
    by_arm = defaultdict(list)
    for (j,k),d in delta.items():
        by_arm[j].append((k,d-bias))
    used = 0
    for j, rows in by_arm.items():
        _, step, h, _ = traces[j]
        if len(rows)<3:
            continue
        k, residual = np.asarray(sorted(rows)).T
        median = np.median(np.lib.stride_tricks.sliding_window_view(np.pad(residual,2,mode='edge'),5),axis=1)
        ok = (np.abs(residual-median)<5) & (np.abs(residual)<40)
        if ok.sum()<3:
            continue
        k = k[ok]
        fraction = .8*np.clip(residual[ok],median[ok]-1.5,median[ok]+1.5)
        stations = np.arange(len(h))
        nearest = np.searchsorted(k,stations)
        dist = np.minimum(abs(stations-k[np.maximum(0,nearest-1)]),
                          abs(stations-k[np.minimum(len(k)-1,nearest)]))*step
        t = np.clip((dist-10)/30,0,1)
        h += np.interp(stations,k,fraction)*(1-t*t*(3-2*t))
        used += len(k)
    if used < 4:
        raise ValueError("有效高程不足，请提供同一条道路上连续、带海拔的采样。")
    return {"matched_stations":used, "datum_shift_m":round(float(bias),3)}


def fair_profile(coords, step, heights, closed, mountain, progress):
    """IRLS with pseudo-Huber observation loss and horizontal curvature-aware vertical fairness."""
    if len(heights)<5 or step<.2:
        return heights,0,0.
    pad = min(len(heights)-1, int(80/step)+1) if closed else 0
    y = np.pad(heights[:-1],pad,mode='wrap') if closed else heights
    xy = np.pad(coords[:-1],((pad,pad),(0,0)),mode='wrap') if closed else coords
    lateral = np.linalg.norm(np.diff(xy,2,axis=0),axis=1)/step**2
    # Penalize short crests more strongly on bends. Long constant slopes have zero cost.
    # Detect a change of grade across physical distances. A steady climb
    # costs nothing. Use a shorter smoothing length on soft rolling hills,
    # increasing it only at a sharp crest, dip or horizontal bend.
    span = min(max(1,round(9./step)), (len(y)-1)//2)
    change = np.abs(y[2*span:]-2*y[span:-span]+y[:-2*span])/(span*step)
    change = np.pad(change,span-1,mode="edge")
    severity = np.square(change/.115)
    # Spread the correction across both approaches. A point penalty alone
    # displaces the kink to the first sample outside a dip or a crest.
    extra = (7. if mountain else 1.5)*severity/(1.+severity) + 4.*np.tanh(26*lateral)
    radius = min(len(extra),max(1,round((19. if mountain else 12.)/step)))
    envelope = np.lib.stride_tricks.sliding_window_view(np.pad(extra,radius,mode="edge"),2*radius+1)
    decay = 1. - .5*(np.arange(-radius,radius+1)/radius)**2
    length = (8. if mountain else 5.) + np.max(envelope*decay,axis=1)
    bend = (length/step)**4
    x = y.copy()
    for i in range(24):
        checkpoint(progress)
        w = 1/np.hypot(1,(x-y)/1.8)
        if not closed:
            w[[0,-1]] = 1.e8
        fitted = _solve(y,w,bend)
        delta = float(np.max(np.abs(fitted-x)))
        x = fitted
        if delta < .001:
            break
    if closed:
        x = x[pad:-pad]
        x = np.r_[x,x[0]]
    else:
        x[0],x[-1] = y[0],y[-1]
    return x,i+1,delta
