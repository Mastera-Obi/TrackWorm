const el=id=>document.getElementById(id);
const clamp=(v,a,b)=>Math.max(a,Math.min(b,v));
const lineTypes=new Set(['path','footway','steps','cycleway','bridleway','pedestrian']);
const modes={route:'A/B 路线',roundtrip:'往返路线',area:'区域路网',terrain:'纯地形'};
const phases=[
  ['选区与数据','选区|查询|下载|请求|网络|等待|获取|读取|数据源|地图'],
  ['路网与高程','高程|海拔|规划|地形|DEM|采样|路网'],
  ['场景网格','设施|网格|护栏|植被|建模|三角|道路场景|路面'],
  ['文件与预览','写入|保存|工程文件|导出|预览|打包|FBX|OBJ|KN5|索引|登记']
];
function polylines(features){
  return (features || []).flatMap(f=>{
    const g=f.geometry;
    if(g?.type==='LineString')return [g.coordinates];
    if(g?.type==='MultiLineString')return g.coordinates;
    return [];
  });
}
function extent(points) {
  let s=Infinity,w=Infinity,n=-Infinity,e=-Infinity;
  for(const p of points){if(!p||!Number.isFinite(p[0])||!Number.isFinite(p[1]))continue;
    s=Math.min(s,p[1]);w=Math.min(w,p[0]);n=Math.max(n,p[1]);e=Math.max(e,p[0]);}
  return s===Infinity?null:[s,w,n,e];
}
function intersects(a,b){return a&&b&&a[0]<=b[2]&&a[2]>=b[0]&&a[1]<=b[3]&&a[3]>=b[1];}
function clipLine(line,[south,west,north,east]){
  const output=[];let piece=null;
  for(let i=1;i<line.length;i++){
    const a=line[i-1],b=line[i],dx=b[0]-a[0],dy=b[1]-a[1];let low=0,high=1;
    for(const [p,q] of [[-dx,a[0]-west],[dx,east-a[0]],[-dy,a[1]-south],[dy,north-a[1]]]){
      if(p===0){if(q<0){low=1;high=0;break;}}else if(p<0)low=Math.max(low,q/p);else high=Math.min(high,q/p);
    }
    if(low>high){piece=null;continue;}
    const start=[a[0]+low*dx,a[1]+low*dy],end=[a[0]+high*dx,a[1]+high*dy];
    if(!piece||low>0){piece=[start];output.push(piece);}piece.push(end);if(high<1)piece=null;
  }
  return output;
}
function refineGrid(grid){
  if(grid.width>=70||grid.height>=70)return grid;
  const w=(grid.width-1)*2+1,h=(grid.height-1)*2+1,samples=new Array(w*h);
  for(let j=0;j<h;j++)for(let i=0;i<w;i++){
    const x=i/2,y=j/2,c=Math.min(grid.width-2,Math.floor(x)),r=Math.min(grid.height-2,Math.floor(y)),a=x-c,b=y-r,k=r*grid.width+c;
    const points=[grid.samples[k],grid.samples[k+1],grid.samples[k+grid.width],grid.samples[k+grid.width+1]];
    samples[j*w+i]=points.every(Number.isFinite)?(points[0]*(1-a)+points[1]*a)*(1-b)+(points[2]*(1-a)+points[3]*a)*b:null;
  }
  return {...grid,width:w,height:h,samples};
}
function surfaceMaterial(surface) {
  if(!surface || !Array.isArray(surface.bounds) || !Array.isArray(surface.samples) || surface.width<2 || surface.height<2)return null;
  surface=refineGrid(surface);
  const w=surface.width,h=surface.height,values=surface.samples;
  if(values.length!==w*h)return null;
  let min=Infinity,max=-Infinity;for(const v of values)if(Number.isFinite(v)){min=Math.min(min,v);max=Math.max(max,v);}
  if(!Number.isFinite(min))return null;
  const texture=document.createElement('canvas');texture.width=w;texture.height=h;
  const ctx=texture.getContext('2d'),pixels=ctx.createImageData(w,h),range=Math.max(1,max-min);
  const [south,west,north,east]=surface.bounds,metresX=(east-west)*111320*Math.cos((north+south)*Math.PI/360)/(w-1),metresY=(north-south)*110574/(h-1);
  const interval=range>160?20:range>65?10:5;
  for(let y=0;y<h;y++)for(let x=0;x<w;x++) {
    const i=y*w+x,v=values[i];if(!Number.isFinite(v))continue;
    const a=values[y*w+Math.max(0,x-1)],b=values[Math.max(0,y-1)*w+x];
    const grade=(v-(a??v))/Math.max(1,metresX)*.82+(v-(b??v))/Math.max(1,metresY)*.61;
    const shadow=clamp(grade*88,-35,48),level=(v-min)/range;
    const contour=(a!=null&&Math.floor(a/interval)!==Math.floor(v/interval))||(b!=null&&Math.floor(b/interval)!==Math.floor(v/interval));
    const c=contour?8:0,j=i*4;
    pixels.data[j]=150+level*71+shadow-c;
    pixels.data[j+1]=176+level*30+shadow-c;
    pixels.data[j+2]=140+level*42+shadow-c;
    pixels.data[j+3]=255;
  }
  ctx.putImageData(pixels,0,0);return {texture,pixels:pixels.data,min,max,interval,surface};
}
const materials=new WeakMap();
function materialFor(surface){
  if(!surface||typeof surface!=='object')return null;
  if(!materials.has(surface))materials.set(surface,surfaceMaterial(surface));
  return materials.get(surface);
}
// Bake the sampled height field in the map plane. The deck can then move as a single
// raster while road and plant vertices use the identical bilinear height function.
function mountainLayer(material,rect,metresPerUnit) {
  const [left,top,width,height]=rect,grid=material.surface,{samples}=grid,w=grid.width,h=grid.height;
  const lift=Math.min(1/Math.max(.01,metresPerUnit),135/Math.max(1,material.max-material.min));
  function raised(x,y,value){
    const v=(value-material.min)*lift;
    return [x+.42*v,y-1.8*v];
  }
  function above([x,y]){
    const u=(x-left)/width*(w-1),v=(y-top)/height*(h-1);
    if(u<0||u>w-1||v<0||v>h-1)return [x,y];
    const i=Math.min(w-2,Math.floor(u)),j=Math.min(h-2,Math.floor(v)),a=u-i,b=v-j;
    const heights=[samples[j*w+i],samples[j*w+i+1],samples[(j+1)*w+i],samples[(j+1)*w+i+1]];
    if(heights.some(t=>!Number.isFinite(t)))return [x,y];
    return raised(x,y,(heights[0]*(1-a)+heights[1]*a)*(1-b)+(heights[2]*(1-a)+heights[3]*a)*b);
  }
  const offset=250,canvas=document.createElement('canvas'),resolution=Math.min(1,1100/Math.max(width,height,1));
  canvas.width=Math.ceil((width+offset)*resolution);canvas.height=Math.ceil((height+offset)*resolution);
  const ctx=canvas.getContext('2d');ctx.scale(resolution,resolution);ctx.translate(-left,-top+offset);
  const nodes=samples.map((v,i)=>Number.isFinite(v)?raised(left+(i%w)*width/(w-1),top+Math.floor(i/w)*height/(h-1),v):null);
  for(let j=0;j<h-1;j++)for(let i=0;i<w-1;i++){
    const k=j*w+i,a=nodes[k],b=nodes[k+1],c=nodes[k+w+1],d=nodes[k+w];if(!a||!b||!c||!d)continue;
    const rgb=material.pixels.subarray(k*4,k*4+3),color='rgb('+rgb[0]+','+rgb[1]+','+rgb[2]+')';
    ctx.fillStyle=color;ctx.strokeStyle=color;ctx.lineWidth=.8/resolution;ctx.beginPath();ctx.moveTo(...a);ctx.lineTo(...b);ctx.lineTo(...c);ctx.lineTo(...d);ctx.closePath();ctx.fill();ctx.stroke();
  }
  return {above,image:canvas,rect:[left,top-offset,canvas.width/resolution,canvas.height/resolution]};
}
function footprintRings(live,r){
  const geometry=live.coverage?.geometry || live.footprint || (live.coverage?.type?live.coverage:null);
  if(geometry?.type==='Polygon')return geometry.coordinates;
  if(geometry?.type==='MultiPolygon')return geometry.coordinates.flat();
  const p=r.polygon || live.polygon;
  if(p?.type==='Polygon')return p.coordinates;
  if(Array.isArray(p)&&p.length){
    const rings=typeof p[0][0]==='number'?[p]:p;
    return rings.map(ring=>ring.map(([lat,lon])=>[lon,lat]));
  }
  const bounds=r.bounds || live.bounds;
  if(bounds&&(r.mode==='area'||r.mode==='terrain')){
    const [s,w,n,e]=bounds;return [[[w,n],[e,n],[e,s],[w,s]]];
  }
  return [];
}
function polygonPath(rings,project){
  if(!rings.length)return null;
  const path=new Path2D();
  for(const ring of rings){
    if(ring.length<3)continue;
    path.moveTo(...project(ring[0]));for(let i=1;i<ring.length;i++)path.lineTo(...project(ring[i]));
    path.closePath();
  }
  return path;
}
function prepared(input) {
  const r=input?.request || {},live=input?.live || {},selected=r.bounds,ab=[r.start,...(r.waypoints||[]),r.end].filter(p=>Array.isArray(p)).map(p=>[p[1],p[0]]);
  const rings=footprintRings(live,r);
  const routes=polylines(live.route?.features || input?.route?.features),bounds=live.bounds || selected || extent([...ab,...routes.flat()]);
  if(!bounds)return {request:r,empty:true};
  const [s,w,n,e]=bounds,lat=(s+n)/2,lon=(w+e)/2,cos=Math.max(.12,Math.cos(lat*Math.PI/180));
  const dx=Math.max(.0004,(e-w)*cos),dy=Math.max(.0004,n-s),span=Math.max(dx,dy)*1.18;
  const width=1000*Math.max(dx/span+.10,.42),height=1000*Math.max(dy/span+.10,.40);
  const project=([x,y])=>[(x-lon)*cos/span*1000+width/2,(lat-y)/span*1000+height/2];
  const toRect=([S,W,N,E])=>{const a=project([W,N]),b=project([E,S]);return [a[0],a[1],b[0]-a[0],b[1]-a[1]];};
  const viewport=[lat-height/2*span/1000,lon-width/2*span/1000/cos,lat+height/2*span/1000,lon+width/2*span/1000/cos];
  const source=input.map || {},roads=[],sourceVisible=intersects(source.sourceBounds,viewport),surface=rings.length?materialFor(live.surface):null;
  if((sourceVisible||live.roads) && r.mode==='area'){
    let vertices=0;
    for(const f of live.roads?.features || source.roads || []){
      if(r.mode==='area' && r.road_scope==='motor' && lineTypes.has(f.properties?.highway))continue;
      for(const line of polylines([f])){
        if(!intersects(extent(line),viewport))continue;
        for(const clipped of clipLine(line,selected || viewport)){
          const stride=Math.max(1,Math.ceil(clipped.length/700));const pts=clipped.filter((_,i)=>i%stride===0||i===clipped.length-1).map(project);
          roads.push(pts);vertices+=pts.length;
        }
        if(vertices>9000)break;
      }
      if(vertices>9000)break;
    }
  }
  const surfaceRect=surface?toRect(surface.surface.bounds):null;
  const mountain=surface?mountainLayer(surface,surfaceRect,span*111320/1000):null;
  const above=point=>mountain?mountain.above(point):point,raiseGeo=p=>above(project(p));
  const paths=routes.map(line=>line.map(raiseGeo)),plants=(live.plants || []).map(raiseGeo),rails=(live.rails || []).map(line=>line.map(raiseGeo));
  const sourceName=live.source || (sourceVisible?source.source:null);
  const flatArea=polygonPath(rings,project),raisedArea=polygonPath(rings,raiseGeo);
  return {request:r,width,height,flatArea,raisedArea,provisionalBand:2*(r.settings?.corridor_radius_m||150)/(span*111320/1000),roads:mountain?roads.map(line=>line.map(above)):roads,paths,pins:ab.map(raiseGeo),rect:selected?toRect(selected):null,mountain,
    relief:intersects(source.sampleBounds,viewport)?toRect(source.sampleBounds):null,surface,surfaceRect,
    plants,rails,sourceName:typeof sourceName==='string'?sourceName.replace(/https?:\/\/\S+/g,'').trim():null};
}
function trace(ctx,lines,fraction) {
  let count=0;for(const line of lines)count+=Math.max(0,line.length-1);
  let remaining=count*clamp(fraction,0,1);
  ctx.beginPath();
  for(const line of lines){
    if(!line.length||remaining<=0)break;
    ctx.moveTo(...line[0]);for(let i=1;i<line.length&&remaining>0;i++){
      if(remaining>=1)ctx.lineTo(...line[i]);
      else ctx.lineTo(line[i-1][0]+(line[i][0]-line[i-1][0])*remaining,line[i-1][1]+(line[i][1]-line[i-1][1])*remaining);
      remaining--;
    }
  }
  ctx.stroke();
}
export function constructionDisplay() {
  const canvas=el('construction-canvas'),ctx=canvas.getContext('2d'),reduce=matchMedia('(prefers-reduced-motion: reduce)');
  const relief=new Image();relief.src='/assets/wutong-relief.webp';
  let job=null,model=null,active=false,motion=true,raf=0,phase=0,progress=0,pointer=[0,0],last=0,inputRef=null;
  const chips=phases.map(([title],i)=>{const item=document.createElement('span'),dot=document.createElement('b');dot.textContent=String(i+1);item.append(dot,title);el('construction-rail').append(item);return item;});
  function stop(){if(raf)cancelAnimationFrame(raf);raf=0;}
  function draw(time){
    if(!active||document.hidden||!ctx)return;
    const W=canvas.clientWidth,H=canvas.clientHeight;if(!W||!H)return;
    const dpr=Math.min(devicePixelRatio || 1,1.5),rw=Math.floor(W*dpr),rh=Math.floor(H*dpr);
    if(canvas.width!==rw||canvas.height!==rh){canvas.width=rw;canvas.height=rh;}
    ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,W,H);
    if(!model || model.empty)return;
    const t=reduce.matches||!motion?0:time/1000,angle=-.23+pointer[0]*.052+Math.sin(t*.20)*.016;
    const tilt=.54+pointer[1]*.045, sx=Math.cos(angle),sy=Math.sin(angle);
    const sw=Math.abs(sx)*model.width+Math.abs(sy)*model.height,sh=(Math.abs(sy)*model.width+Math.abs(sx)*model.height)*tilt;
    const scale=Math.min(W*.76/sw,Math.max(120,H-205)/sh);
    const cx=W*.54,cy=H*.51+6;
    const [vx,vy]=pointer;
    function plane(lift){
      ctx.setTransform(dpr*scale*sx,dpr*scale*sy*tilt,-dpr*scale*sy,dpr*scale*sx*tilt,dpr*(cx+vx*lift*.12),dpr*(cy-lift+vy*lift*.08));
      ctx.translate(-model.width/2,-model.height/2);
    }
    const dim=[0,0,model.width,model.height];
    const dark=document.documentElement.dataset.theme==='dark';
    const footprint=model.flatArea;
    ctx.lineCap='round';ctx.lineJoin='round';
    const cutEdge=dark?'#46504f':'#918779';
    plane(-8);ctx.fillStyle=cutEdge;
    if(footprint)ctx.fill(footprint,'evenodd');
    else if(model.paths.length){ctx.strokeStyle=cutEdge;ctx.lineWidth=Math.max(8/scale,model.provisionalBand);trace(ctx,model.paths,1);}
    plane(0);
    if(footprint){
      ctx.save();ctx.clip(footprint,'evenodd');ctx.fillStyle='#cac5ac';ctx.fillRect(...dim);
      if(model.surface)ctx.drawImage(model.surface.texture,...model.surfaceRect);
      else if(model.relief&&relief.complete&&relief.naturalWidth){ctx.drawImage(relief,...model.relief);}
      ctx.strokeStyle='rgba(228,228,228,.20)';ctx.lineWidth=.7/scale;ctx.beginPath();
      for(let x=0;x<model.width;x+=70){ctx.moveTo(x,0);ctx.lineTo(x,model.height);}
      for(let y=0;y<model.height;y+=70){ctx.moveTo(0,y);ctx.lineTo(model.width,y);}ctx.stroke();ctx.restore();
    }else if(model.paths.length){
      ctx.strokeStyle='#bebda3';ctx.lineWidth=Math.max(7/scale,model.provisionalBand);trace(ctx,model.paths,1);
    }
    if(model.mountain){ctx.save();ctx.clip(model.raisedArea,'evenodd');ctx.drawImage(model.mountain.image,...model.mountain.rect);ctx.restore();}
    plane(3+Math.max(0,7*Math.sin(Math.PI*clamp(progress/100,0,1))));ctx.save();
    if(model.raisedArea)ctx.clip(model.raisedArea,'evenodd');
    const drawn=clamp(progress/84,0,1);
    ctx.lineJoin='round';ctx.lineCap='round';ctx.strokeStyle='#86745c';ctx.lineWidth=1.15/scale;trace(ctx,model.roads,1);
    const emphasis=model.paths.length?model.paths:model.request.mode==='area'?model.roads:[];
    ctx.strokeStyle='#254e55';ctx.lineWidth=(model.paths.length?6:3.7)/scale;trace(ctx,emphasis,drawn);
    ctx.strokeStyle='#18bca9';ctx.lineWidth=(model.paths.length?3.4:1.8)/scale;trace(ctx,emphasis,drawn);
    if(model.paths.length){ctx.strokeStyle='rgba(250,250,250,.75)';ctx.setLineDash([4/scale,6/scale]);ctx.lineWidth=1/scale;trace(ctx,model.paths,1);ctx.setLineDash([]);}
    if(model.rails.length){ctx.strokeStyle='#859aa4';ctx.lineWidth=1.5/scale;trace(ctx,model.rails,1);}
    if(model.plants.length){ctx.fillStyle='#61755f';ctx.beginPath();const radius=1.35/scale;for(const [x,y] of model.plants){ctx.moveTo(x+radius,y);ctx.arc(x,y,radius,0,2*Math.PI);}ctx.fill();}
    ctx.restore();
    if(model.raisedArea){ctx.strokeStyle=dark?'#bde2df':'#30666e';ctx.lineWidth=2/scale;ctx.setLineDash([9/scale,5/scale]);ctx.stroke(model.raisedArea);ctx.setLineDash([]);}
    model.pins.forEach(([x,y],i)=>{
      const pos=ctx.getTransform().transformPoint({x,y});ctx.save();ctx.setTransform(dpr,0,0,dpr,0,0);
      const px=pos.x/dpr,py=pos.y/dpr;
      ctx.strokeStyle='#edf9f7';ctx.lineWidth=1.5;ctx.beginPath();ctx.moveTo(px,py);ctx.lineTo(px,py-19);ctx.stroke();
      ctx.fillStyle=i===0?'#167e76':i===model.pins.length-1?'#aa5d34':'#4c6e9d';ctx.beginPath();ctx.arc(px,py-22,10,0,2*Math.PI);ctx.fill();
      ctx.fillStyle='#ffffff';ctx.font='bold 11px Segoe UI';ctx.textAlign='center';ctx.fillText(i===0?'A':i===model.pins.length-1?'B':String(i),px,py-18);ctx.restore();
    });
  }
  function frame(now){
    raf=0;if(!active||document.hidden||reduce.matches||!motion)return;
    if(now-last>48){draw(now);last=now;}
    raf=requestAnimationFrame(frame);
  }
  function refresh(){stop();if(!active||document.hidden)return;draw(performance.now());if(!reduce.matches&&motion&&model&&!model.empty)raf=requestAnimationFrame(frame);}
  function update(next){
    const input=next.visual||next.request;
    const changed=job?.id!==next.id||input!==inputRef;
    if(changed){model=prepared(next.visual||{request:next.request});inputRef=input;}
    const previousProgress=progress,previousMotion=motion;
    job=next;progress=Number.isFinite(next.progress)?clamp(next.progress,0,100):0;
    const stage=String(next.stage || '等待任务开始');
    phase=phases.findLastIndex(([,pattern])=>new RegExp(pattern,'i').test(stage));
    if(phase<0)phase=progress>=85?3:progress>=35?2:progress>=12?1:0;
    const isWait=/等待|网络|重试|下载|请求|读取在线|在线数据/.test(stage);
    motion=!next.sendingCancel&&next.status==='running';
    el('construction-mode').textContent=next.request?.mode==='area'?(next.request.route_mode==='manual'?'全路网 · 指定走线':'全路网 · 自由漫游'):modes[next.request?.mode] || '工程构建';
    el('construction-name').textContent=next.name;el('construction-stage').textContent=stage;
    el('construction-percent').textContent=Number.isFinite(next.progress)?Math.round(progress)+'%':'—';
    el('construction-state').textContent=next.status==='queued'?'已排队':/cancel/.test(next.status)?'正在取消':isWait?'正在等待数据':'正在构建';
    const elevation=model.surface?' · 高程 '+Math.round(model.surface.min)+'–'+Math.round(model.surface.max)+' m':'';
    el('construction-source').textContent=(model.empty?'等待工程几何数据':model.paths.length?(model.request?.mode==='area'?'选区路网与走线 · ':model.request?.route_mode==='manual'?'自定义道路走线 · ':'导航路线 · ')+(model.sourceName || 'OpenStreetMap'):model.request.mode==='area'&&model.roads.length?'选区内道路 · '+(model.sourceName || 'OpenStreetMap'):model.surface?'本次构建的高程采样':model.relief?'真实样区高程 · Mapzen Terrain Tiles':'选定范围 · WGS 84')+elevation;
    el('construction-context').textContent=model.empty?'读取成功后显示工程预览。':model.paths.length?(model.request?.mode==='area'?'选区内道路和分支均保留，亮线表示指定驾驶路线。':model.flatArea?'显示本次构建的道路与地形覆盖范围。':'沿实际道路显示待建范围，正在读取地形数据。'):model.request.mode==='route'||model.request.mode==='roundtrip'?'当前显示所选端点，等待道路数据。':model.roads.length?'显示实际选区边界和区域道路，可自由选择行驶方向。':'当前显示选区边界。完成后可查看实际三维模型。';
    chips.forEach((item,i)=>{item.className=i===phase?'current':i<phase?'done':'';});
    const badges=el('construction-facilities'),flags=next.request?.settings || {},names=[];
    if(flags.vegetation)names.push('植被');if(flags.guardrails)names.push('护栏');
    const signature=names.map(n=>n+':'+(n==='植被'&&model.plants?.length?'已显示':n==='护栏'&&model.rails?.length?'已显示':stage.includes(n)?'正在布置':phase===3?'已处理':'待处理')).join('|');
    if(badges.dataset.signature!==signature){badges.replaceChildren();badges.dataset.signature=signature;
      for(const item of signature?signature.split('|'):[]){const [name,status]=item.split(':'),tag=document.createElement('span'),mark=document.createElement('b');
        mark.textContent=name==='植被'?'♧':'╫';tag.append(mark,name+' · '+status);tag.classList.toggle('live',status==='正在布置');badges.append(tag);}}
    badges.hidden=!names.length;
    const redraw=!active||changed||previousProgress!==progress||previousMotion!==motion;
    active=true;if(redraw)refresh();
  }
  const obs=new ResizeObserver(()=>{if(active)refresh();});obs.observe(canvas);
  canvas.addEventListener('pointermove',e=>{if(reduce.matches)return;const b=canvas.getBoundingClientRect();pointer=[clamp(2*(e.clientX-b.left)/b.width-1,-1,1),clamp(2*(e.clientY-b.top)/b.height-1,-1,1)];});
  canvas.addEventListener('pointerleave',()=>{pointer=[0,0];});
  relief.onload=refresh;document.addEventListener('visibilitychange',refresh);reduce.addEventListener('change',refresh);
  return {update,hide(){active=false;stop();}};
}
