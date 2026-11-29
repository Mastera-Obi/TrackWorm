// Captures the geographically registered basemap only. Selection SVG, labels, marker
// panes and controls are never composited. PNG scanlines are evenly spaced in latitude.
export function captureBasemap({map,bounds,tiles,relief,roads,source,sample,sourceLabel,localSample}) {
  const container=map.getContainer(),viewport=container.getBoundingClientRect();
  if(!bounds?.isValid()||viewport.width<24||viewport.height<24||!map.getBounds().contains(bounds))return null;
  const zoom=map.getZoom(),project=p=>map.project(p,zoom),origin=project(map.getBounds().getNorthWest());
  const absoluteNW=project(bounds.getNorthWest()),absoluteSE=project(bounds.getSouthEast());
  const a=absoluteNW.subtract(origin),b=absoluteSE.subtract(origin);
  if(Math.max(b.x-a.x,b.y-a.y)<10)return null;
  const pad=Math.max(12,Math.max(b.x-a.x,b.y-a.y)*.12);
  let minX=0,minY=0,maxX=viewport.width,maxY=viewport.height;
  const reliefImage=map.hasLayer(relief)?relief.getElement():null;
  if(reliefImage&&sample.contains(bounds)){
    const r=reliefImage.getBoundingClientRect();
    minX=Math.max(minX,r.left-viewport.left);minY=Math.max(minY,r.top-viewport.top);
    maxX=Math.min(maxX,r.right-viewport.left);maxY=Math.min(maxY,r.bottom-viewport.top);
  }
  let left=Math.max(minX,Math.floor(a.x-pad)),top=Math.max(minY,Math.floor(a.y-pad));
  let right=Math.min(maxX,Math.ceil(b.x+pad)),bottom=Math.min(maxY,Math.ceil(b.y+pad));
  if(right-left<8||bottom-top<8)return null;
  // Keep all visible selected pixels. Expand the short axis into available imagery
  // to fill the cover's map panel, shifting the crop inward near a viewport edge.
  const panelRatio=755/413;
  function expand(lo,hi,wanted,limitLo,limitHi){
    const span=Math.min(wanted,limitHi-limitLo);
    const start=Math.max(limitLo,Math.min(limitHi-span,(lo+hi-span)/2));
    return [start,start+span];
  }
  if((right-left)/(bottom-top)<panelRatio)
    [left,right]=expand(left,right,(bottom-top)*panelRatio,minX,maxX);
  else
    [top,bottom]=expand(top,bottom,(right-left)/panelRatio,minY,maxY);
  const shrink=Math.min(1,800/Math.max(right-left,bottom-top));
  const width=Math.max(8,Math.round((right-left)*shrink)),height=Math.max(8,Math.round((bottom-top)*shrink));
  const make=()=>Object.assign(document.createElement('canvas'),{width,height});
  const raw=make(),ctx=raw.getContext('2d',{willReadFrequently:true});
  const sx=width/(right-left),sy=height/(bottom-top);
  function draw(node){
    if(!node||(!node.width)||node.tagName==='IMG'&&(!node.complete||!node.naturalWidth))return false;
    const r=node.getBoundingClientRect(),x=r.left-viewport.left-left,y=r.top-viewport.top-top;
    if(r.width===0||r.height===0||x+r.width<=0||y+r.height<=0||x>=right-left||y>=bottom-top)return false;
    ctx.drawImage(node,x*sx,y*sy,r.width*sx,r.height*sy);return true;
  }
  ctx.filter='grayscale(1)';
  let tileCount=0;
  const reliefRect=reliefImage?.getBoundingClientRect();
  const reliefCovers=reliefImage?.complete&&reliefImage.naturalWidth>0&&reliefRect.left<=viewport.left+left+.5&&reliefRect.right>=viewport.left+right-.5&&reliefRect.top<=viewport.top+top+.5&&reliefRect.bottom>=viewport.top+bottom-.5;
  if(tiles&&map.hasLayer(tiles)&&!reliefCovers){
    const levels=[...tiles.getContainer().querySelectorAll('.leaflet-tile-container')].sort((a,b)=>Number(a.style.zIndex)-Number(b.style.zIndex));
    for(const level of levels)for(const image of level.querySelectorAll('img.leaflet-tile-loaded'))if(draw(image))tileCount++;
  }
  const hasRelief=draw(reliefImage);
  const nw=map.unproject(origin.add([left,top]),zoom),se=map.unproject(origin.add([right,bottom]),zoom);
  const area=L.latLngBounds(nw,se);
  const roadCanvas=map.hasLayer(roads)&&source.intersects(area)?map.getPane('roads').querySelector('canvas'):null;
  if(!tileCount&&!roadCanvas)return null;
  if(tileCount||hasRelief){
    const pixels=ctx.getImageData(0,0,width,height).data;
    let missing=0;for(let i=3;i<pixels.length;i+=4)if(pixels[i]<248)missing++;
    if(missing>Math.max(width,height)*2)return null;
  }else{
    if(!source.contains(area))return null;
    ctx.fillStyle='#f4f4f4';ctx.fillRect(0,0,width,height);
  }
  if(roadCanvas)draw(roadCanvas);
  // Relief-only imagery would lack any OSM context. Check that a rendered road
  // actually contributes pixels inside the selected crop when there are no OSM tiles.
  if(!tileCount){
    const base=make(),mask=base.getContext('2d',{willReadFrequently:true});
    const r=roadCanvas.getBoundingClientRect();
    mask.drawImage(roadCanvas,(r.left-viewport.left-left)*sx,(r.top-viewport.top-top)*sy,r.width*sx,r.height*sy);
    const rgba=mask.getImageData(0,0,width,height).data;
    let present=false;for(let i=3;i<rgba.length;i+=4)if(rgba[i]>96){present=true;break;}
    if(!present)return null;
  }
  const output=make(),dst=output.getContext('2d');
  const north=nw.lat,south=se.lat,span=project([south,nw.lng]).y-project([north,nw.lng]).y;
  if(span<=0||se.lng<=nw.lng)return null;
  const y0=project([north,nw.lng]).y;
  let start=0;
  for(let row=0;row<height;row++){
    const lat=north+(south-north)*(row+1)/height,end=(project([lat,nw.lng]).y-y0)/span*height;
    dst.drawImage(raw,0,start,width,end-start,0,row,width,1);start=end;
  }
  const credits=[];
  if(tileCount)credits.push('© OpenStreetMap contributors · ODbL（当前显示的地图瓦片）');
  if(roadCanvas)credits.push(localSample?'© OpenStreetMap contributors · ODbL（梧桐山离线路网）':'本地路网 · '+sourceLabel.replace(/[\x00-\x1f\x7f]/g,' ').slice(0,150));
  if(hasRelief)credits.push('地形 · Mapzen Terrain Tiles');
  let raster=output,data=raster.toDataURL('image/png').split(',')[1];
  while(data.length>4*Math.ceil(1048576/3)){
    const smaller=document.createElement('canvas');
    smaller.width=Math.max(1,Math.round(raster.width*.75));smaller.height=Math.max(1,Math.round(raster.height*.75));
    smaller.getContext('2d').drawImage(raster,0,0,smaller.width,smaller.height);
    raster=smaller;data=raster.toDataURL('image/png').split(',')[1];
  }
  return {bounds:[south,nw.lng,north,se.lng],projection:'EPSG:4326',attribution:credits.join(' / '),data};
}

export function snapshotCache({capture,post,report}){
  let serial=0,timer=null,id=null,pending=null;
  function invalidate(){
    serial++;id=null;pending=null;clearTimeout(timer);
    timer=setTimeout(()=>collect(),180);
  }
  function collect(){
    clearTimeout(timer);if(pending||id)return;
    const version=serial;
    pending=(async()=>{
      try{
        const image=capture();
        if(!image){report('底图未完整显示时，封面使用 OSM 道路数据。');return;}
        report('正在记录封面底图…');
        const saved=await post('/api/map-snapshots',image);
        if(serial!==version)return;
        id=saved.id||null;report(id?'已记录当前范围的真实地图底图。':'封面使用 OSM 道路数据。');
      }catch{if(serial===version)report('封面将使用 OSM 道路数据。');}
    })().finally(()=>{if(serial===version)pending=null;});
  }
  async function attach(recipe){
    const version=serial;
    if(!pending&&!id)collect();
    if(pending&&!id){
      let timeout;
      // Local storage only. A slow capture cannot hold up an accepted build.
      try{await Promise.race([pending,new Promise(done=>{timeout=setTimeout(done,420);})]);}
      finally{clearTimeout(timeout);}
    }
    if(version===serial&&id)recipe.map_snapshot_id=id;
  }
  return {invalidate,attach};
}
