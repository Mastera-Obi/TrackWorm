// All public coordinates use the recipe's [latitude, longitude] order.
export function boundsOf(points) {
  if(!points.length)return null;
  const lat=points.map(p=>p[0]),lon=points.map(p=>p[1]);
  return [Math.min(...lat),Math.min(...lon),Math.max(...lat),Math.max(...lon)];
}
export function corners([s,w,n,e]) {return [[s,w],[s,e],[n,e],[n,w]];}
const cross=(a,b,c)=>(b[1]-a[1])*(c[0]-a[0])-(b[0]-a[0])*(c[1]-a[1]);
function onSegment(a,b,p){
  const d=1e-10;
  return Math.abs(cross(a,b,p))<=d*Math.max(Math.abs(a[0]-b[0]),Math.abs(a[1]-b[1]),d)
    && p[0]>=Math.min(a[0],b[0])-d&&p[0]<=Math.max(a[0],b[0])+d
    && p[1]>=Math.min(a[1],b[1])-d&&p[1]<=Math.max(a[1],b[1])+d;
}
export function contains(ring,p) {
  let inside=false;
  for(let i=0,j=ring.length-1;i<ring.length;j=i++){
    const a=ring[j],b=ring[i];if(onSegment(a,b,p))return true;
    if((a[0]>p[0])!==(b[0]>p[0]) && p[1]<(b[1]-a[1])*(p[0]-a[0])/(b[0]-a[0])+a[1])inside=!inside;
  }
  return inside;
}
export function areaKm2(ring){
  if(ring.length<3)return 0;
  const origin=ring[0],factor=111.195**2*Math.cos(origin[0]*Math.PI/180);
  return Math.abs(ring.slice(1,-1).reduce((total,p,i)=>total+cross(origin,p,ring[i+2]),0))*factor/2;
}
export function boundaryError(ring){
  if(ring.length<3)return '至少点选三个边界顶点。';
  for(let i=0;i<ring.length;i++){
    const a=ring[i],b=ring[(i+1)%ring.length];
    if(Math.hypot(a[0]-b[0],a[1]-b[1])<1e-9)return '相邻顶点过于接近，请移动或撤回顶点。';
    for(let j=i+2;j<ring.length;j++){
      if(!i&&j===ring.length-1)continue;
      const c=ring[j],d=ring[(j+1)%ring.length];
      if(onSegment(a,b,c)||onSegment(a,b,d)||onSegment(c,d,a)||onSegment(c,d,b)||
         (Math.sign(cross(a,b,c))!==Math.sign(cross(a,b,d))&&Math.sign(cross(c,d,a))!==Math.sign(cross(c,d,b))))
        return '边界互相交叉，请沿区域边缘依次点选。';
    }
  }
  return areaKm2(ring)<1e-8?'边界面积太小，请拉开顶点距离。':'';
}
