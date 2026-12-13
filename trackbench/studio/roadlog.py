"""Local-only RoadLog 1.1 and named CSV/LOG reader. Never unpack ZIP paths."""
import csv
from io import BytesIO, TextIOWrapper
from math import isfinite, sqrt
from zipfile import ZipFile, BadZipFile
import numpy as np


def number(row,*names):
    for name in names:
        try:
            value = float(row[name])
            if isfinite(value):
                return value
        except (KeyError,ValueError,TypeError):
            continue
    return None


def read_log(data):
    if not data.startswith(b'PK'):
        return _process(lambda key: BytesIO(data) if key=='gnss' else None)
    try:
        with ZipFile(BytesIO(data)) as z:
            files = {}
            if len(z.infolist())>200:
                raise ValueError("请导入单次采集的 ZIP。")
            for info in z.infolist():
                name = info.filename.rsplit('/',1)[-1].lower()
                if name not in ('gnss.csv','pressure.csv','accel.csv'):
                    continue
                if name in files or info.file_size>96*1024**2 or info.flag_bits&1:
                    raise ValueError("每次导入一个无密码采集包，单通道上限 96 MiB。")
                files[name] = info
            return _process(lambda key: z.open(files[key+'.csv']) if key+'.csv' in files else None)
    except (BadZipFile,RuntimeError,NotImplementedError,csv.Error) as exc:
        raise ValueError("无法读取 RoadLog 采集包。") from exc


def _process(stream):
    def rows(channel):
        f = stream(channel)
        if f:
            with TextIOWrapper(f,encoding="utf-8-sig") as text:
                for i,row in enumerate(csv.DictReader(text)):
                    if i>1500000:
                        raise ValueError("日志过长，请按行程分段导出。")
                    yield row

    fixes = []
    for i,r in enumerate(rows('gnss')):
        lat = number(r,"lat_deg","lat","latitude")
        lon = number(r,"lon_deg","lon","longitude")
        acc = number(r,"h_accuracy_m","accuracy")
        if lat is None or lon is None or abs(lat)>90 or abs(lon)>180 or (acc is not None and acc>20):
            continue
        if str(r.get('is_mock')).lower() in ('true','1'):
            continue
        t = number(r,'t_ns')
        msl = number(r,"alt_msl_m","altitude","alt","height","ele")
        ell = number(r,"alt_ellipsoid_m")
        if (number(r,'v_accuracy_m') or 0)>30:
            ell = None
        if (number(r,'msl_accuracy_m') or 0)>30:
            msl = None
        fixes.append((i if t is None else t/1e9,lat,lon,msl,ell))
        if len(fixes)>150000:
            raise ValueError("请按行程拆分定位记录。")
    column = 3 if sum(p[3] is not None for p in fixes)>=max(4,.7*len(fixes)) else 4
    points = sorted((*p[:3],p[column]) for p in fixes
                    if p[column] is not None and -500<=p[column]<=9000)
    if len(points)<4:
        raise ValueError("缺少有效 GNSS 海拔。需要 RoadLog ZIP 或有 lat,lon,alt 三列的 CSV / LOG。")
    t,x,z,h = np.asarray(points).T
    # One-second motion bins are used for confidence, never double-integrated as altitude.
    motion = {}
    for row in rows("accel"):
        ns = number(row,"t_ns")
        xyz = [number(row,k+"_mps2") for k in "xyz"]
        if ns is not None and None not in xyz:
            v = abs(sqrt(sum(a*a for a in xyz))-9.80665)
            s = int(ns/1e9)
            total,n = motion.get(s,(0.,0))
            motion[s] = (total+min(v,12)**2,n+1)
    def confidence(time):
        total,n = motion.get(int(time),(0.,1))
        return 1/(1+total/n/4)
    weight = np.array([confidence(time) for time in t])
    # Barometer: use the short-period component only, retaining the GNSS datum.
    pressure = {}
    for row in rows("pressure"):
        ns,p = number(row,'t_ns'),number(row,'pressure_hpa')
        if ns is not None and p is not None and 300<p<1100:
            pressure.setdefault(int(ns/1e9),[]).append(p)
    fused = 0
    if pressure:
        pt = np.asarray(sorted(pressure))
        ph = 44330*(1-(np.array([np.median(pressure[i]) for i in pt])/1013.25)**.1903)
        idx = np.searchsorted(pt,t).clip(0,len(pt)-1)
        valid = np.minimum(abs(t-pt[idx]),abs(t-pt[np.maximum(idx-1,0)]))<=2
        relative = np.interp(t,pt,ph)
        diff = h-relative
        # Median drift correction on 30 s knots. Do not bridge missing channels.
        knots, drift = [],[]
        for k in np.unique(t[valid]//30):
            a,b = t.searchsorted([30*k-30,30*k+60])
            d = diff[a:b][valid[a:b]]
            if len(d)>=4:
                knots.append(30*k+15)
                drift.append(np.median(d))
        if knots:
            baro = relative+np.interp(t,knots,drift)
            valid &= abs(baro-h)<35
            h[valid] += .8*(baro[valid]-h[valid])
            fused = int(valid.sum())
    filtered = h.copy()
    for i in range(len(t)):
        a,b = max(0,i-3),min(len(t),i+4)
        dt = t[a:b]-t[i]
        w = weight[a:b]*np.exp(-.5*(dt/1.6)**2)
        med = np.median(h[a:b][abs(dt)<=4])
        w /= np.hypot(1,(h[a:b]-med)/2)**2
        filtered[i] = np.average(h[a:b],weights=w)
    ids = np.linspace(0,len(t)-1,min(len(t),5000)).astype(int)
    return {"points":[[round(x[i],7),round(z[i],7),round(filtered[i],3)] for i in ids],
            "barometer":fused,"imu_seconds":len(motion),"fixes":len(t),
            "datum":"MSL" if column==3 else "ellipsoid"}
