import {areaKm2,boundaryError,boundsOf,contains,corners} from './geometry.js';
import {nearestInterval} from './navigation.js';

const el=id=>document.getElementById(id);
const pressed=(id,on)=>el(id).setAttribute('aria-pressed',String(on));
const namedPoint=(i,n)=>i===0?'A':i===n-1?'B':String(i);
const freshPath=()=>({points:[],history:[],selected:-1,insertAt:null});

export function drawingEditor({state,map,setTool,refreshMode,planRoute,feedback,notify,navigation}) {
  let polygon=null,holes=[],unfinished=null,replacing=false,routeManual=false,areaManual=false;
  let paths={route:freshPath(),area:freshPath()},copiedRoute=null;
  const manual=()=>state.mode==='route'?routeManual:state.mode==='area'&&areaManual;
  const path=()=>paths[state.mode==='area'?'area':'route'];
  const polygonActive=()=>state.mode!=='route'&&unfinished!==null;
  const activeRing=()=>polygon || (state.bounds?corners(state.bounds):[]);
  const includes=p=>contains(activeRing(),p)&&!holes.some(h=>contains(h,p));
  const showError=message=>{feedback('build-message',message,true);notify(message);};
  function paintBounds(){
    map()?.setBounds(state.bounds,unfinished ?? polygon ?? [],unfinished!==null,holes);
    const active=polygonActive(),ring=active?unfinished:polygon;
    const bbox=active?boundsOf(unfinished):state.bounds;
    ['s','w','n','e'].forEach((k,i)=>el('bound-'+k).value=bbox?bbox[i].toFixed(6):'');
    const text=active?'绘制中 · '+unfinished.length+' 个顶点':ring?'多边形 · '+ring.length+' 个顶点':bbox?'矩形':'尚未选定范围';
    const area=active?0:areaKm2(activeRing())-holes.reduce((n,h)=>n+areaKm2(h),0);
    el('bounds-summary').textContent=text+(area?' · 约 '+(area<.01?Math.round(area*1000000)+' m²':area.toFixed(2)+' km²'):'');
    el('draw-polygon').querySelector('span').textContent=active?(state.tool==='polygon'?'正在绘制':'继续绘制'):polygon?'重画多边形':'绘制多边形';
    el('polygon-actions').hidden=!active&&!polygon;
    el('undo-polygon').disabled=!(unfinished ?? polygon)?.length;
    el('close-polygon').hidden=!active;
    el('close-polygon').disabled=(unfinished?.length||0)<3;
    el('cancel-polygon').hidden=!active;
    pressed('draw-polygon',active&&state.tool==='polygon');
  }
  function syncHud(){
    const drawing=state.tool==='polygon'&&polygonActive(),driving=state.tool==='manual'&&manual();
    el('drawing-hud').hidden=!drawing&&!driving;
    el('map-instruction').hidden=drawing||driving;
    if(!drawing&&!driving)return;
    const n=drawing?unfinished.length:path().points.length;
    el('hud-count').textContent=drawing?'边界 · '+n+' 点':path().insertAt!==null?'插入走线点':'走线 · '+n+' 点';
    el('hud-undo').disabled=drawing?!n:!path().history.length;
    el('hud-finish').disabled=n<(drawing?3:2);
  }
  function paintPath(){
    const current=path(),points=current.points,selected=current.selected;
    el('manual-fields').hidden=!manual();
    map()?.manual(manual()?points:[],selected);
    const list=el('manual-list');list.replaceChildren();
    for(const [i,point] of points.entries()){
      const row=document.createElement('li'),button=document.createElement('button'),label=document.createElement('b'),coords=document.createElement('span');
      label.textContent=namedPoint(i,points.length);coords.textContent=point.map(v=>v.toFixed(5)).join(', ');
      button.title='选择第 '+(i+1)+' 个走线点';button.setAttribute('aria-pressed',String(i===selected));
      button.append(label,coords);button.onclick=()=>selectManual(i);row.append(button);list.append(row);
    }
    el('manual-edit').hidden=selected<0;
    el('raise-manual').disabled=selected<1;
    el('lower-manual').disabled=selected<0||selected>=points.length-1;
    el('finish-manual').disabled=points.length<2||state.tool!=='manual';
    el('undo-manual').disabled=!current.history.length;el('clear-manual').disabled=!points.length;
    syncHud();
  }
  function paint(){
    el('navigation-fields').hidden=routeManual;el('sample-route').hidden=routeManual;
    el('area-drive').hidden=state.mode!=='area';el('free-hint').hidden=areaManual;
    el('preview-info').hidden=state.mode!=='route'&&!manual();
    pressed('route-navigate',!routeManual);pressed('route-manual',routeManual);
    pressed('area-free',!areaManual);pressed('area-manual',areaManual);
    navigation.paint(state.mode==='route'&&!routeManual);
    paintBounds();paintPath();
  }
  function setBounds(values,fit=false){
    if(!values||values.some(n=>!Number.isFinite(n))||values[0]>=values[2]||values[1]>=values[3])throw Error('南界应小于北界，西界应小于东界。');
    polygon=null;holes=[];unfinished=null;state.bounds=values.slice();setTool('pan');paintBounds();syncHud();
    if(fit)map()?.fit();feedback('build-message','');planRoute();
  }
  function startPolygon(){
    if(unfinished===null){unfinished=[];replacing=true;}
    setTool('polygon');paintBounds();syncHud();feedback('build-message','');if(manual())planRoute();
  }
  function addVertex(p){
    if(unfinished===null)return;
    if(unfinished.length>=1024){showError('最多支持 1024 个边界顶点。');return;}
    unfinished=[...unfinished,p];paintBounds();syncHud();
  }
  function undoVertex(){
    if(unfinished===null){unfinished=polygon?.slice()||[];replacing=false;}
    unfinished=unfinished.slice(0,-1);setTool('polygon');paintBounds();syncHud();
  }
  function cancelPolygon(){
    unfinished=null;setTool('pan');paintBounds();syncHud();feedback('build-message','');if(manual())planRoute();
  }
  function finishPolygon(){
    if(!unfinished)return;
    const error=boundaryError(unfinished);if(error){showError(error);return;}
    if(replacing)holes=[];polygon=unfinished;unfinished=null;state.bounds=boundsOf(polygon);setTool('pan');paintBounds();syncHud();feedback('build-message','');planRoute();
  }
  function moveVertex(i,p){
    const next=(unfinished ?? polygon).map((v,j)=>i===j?p:v);
    if(unfinished!==null)unfinished=next;
    else{
      const error=boundaryError(next);if(error){showError(error);paintBounds();return;}
      polygon=next;state.bounds=boundsOf(next);
    }
    paintBounds();if(unfinished===null)planRoute();
  }
  function allowed(p){
    if(state.mode!=='area')return true;
    if(!state.bounds||unfinished!==null){showError('请先完成区域边界，再选驾驶走线。');return false;}
    if(!includes(p)){showError('请在区域边界内选择走线点。');return false;}
    return true;
  }
  function checkpoint(){
    const item=path();item.history.push({points:item.points,selected:item.selected});
    if(item.history.length>100)item.history.shift();
  }
  function replacePoints(points,index){
    const item=path();checkpoint();item.points=points;item.selected=index;item.insertAt=null;
    feedback('build-message','');paintPath();planRoute();
  }
  function selectManual(i){
    const item=path();item.selected=i;item.insertAt=null;setTool('pan');paintPath();
  }
  function addManual(p){
    if(!allowed(p))return;
    const item=path(),insert=item.insertAt;
    if(item.points.length>=66){showError('最多支持 64 个途经点。');return;}
    const i=insert ?? item.points.length;
    if(insert!==null)setTool('pan');
    replacePoints(item.points.toSpliced(i,0,p),i);
  }
  function moveManual(i,p){
    if(!allowed(p)){paintPath();return;}
    replacePoints(path().points.map((v,j)=>i===j?p:v),i);
  }
  function insertVia(p){
    const item=path();
    if(item.points.length<2){addManual(p);return;}
    item.insertAt=nearestInterval(item.points,p)+1;addManual(p);
  }
  function reorder(offset){
    const item=path(),i=item.selected,j=i+offset;
    if(i<0||j<0||j>=item.points.length)return;
    const next=item.points.slice();[next[i],next[j]]=[next[j],next[i]];setTool('pan');replacePoints(next,j);
  }
  function undoManual(){
    const item=path(),previous=item.history.pop();if(!previous)return;
    Object.assign(item,previous,{insertAt:null});feedback('build-message','');paintPath();planRoute();
  }
  function chooseManualTool(insert=false){
    if(state.mode==='area'&&(!state.bounds||unfinished!==null)){showError('请先完成区域边界。');startPolygon();return;}
    path().insertAt=insert?path().selected+1:null;setTool('manual');paintPath();
  }
  function setManual(on){
    if(on===manual())return;
    if(state.mode==='route'){
      if(on){
        const item=paths.route,points=navigation.points();
        item.points=points.map(p=>[...p]);copiedRoute=item.points;item.selected=-1;item.history=[];item.insertAt=null;
      }else if(paths.route.points!==copiedRoute)navigation.fromManual(paths.route.points);
    }
    if(state.mode==='area')areaManual=on;else routeManual=on;
    refreshMode(state.mode);
    if(on&&path().points.length<2&&(state.mode==='route'||state.bounds))chooseManualTool();
  }
  function capture(value,draft,saveEditing=false){
    if(state.mode!=='route'){
      if(unfinished!==null){
        if(saveEditing)value.editing_polygon={points:unfinished.map(p=>[...p]),replacing};
        else if(!draft||unfinished.length)throw Error('请先完成当前多边形边界，或取消本次绘制。');
      }
      if(!draft&&!state.bounds){startPolygon();throw Error('请逐点绘制边界，或使用矩形框选。');}
      if(state.bounds)value.bounds=[...state.bounds];
      if(polygon)value.polygon=structuredClone(holes.length?[polygon,...holes]:polygon);
    }
    if(!manual())return;
    const points=path().points;
    if(!draft&&points.length<2){chooseManualTool();throw Error('自定义走线至少需要起点 A 和终点 B。');}
    if(state.mode==='area'&&points.some(p=>!includes(p)))throw Error('部分走线点在当前边界外，请将它们移入选区。');
    value.route_mode='manual';
    if(points.length)value.start=[...points[0]];
    if(points.length>=2)value.end=[...points.at(-1)];
    value.waypoints=points.slice(1,-1).map(p=>[...p]);
  }
  function restore(r){
    const raw=r.polygon;
    const rings=raw?.type==='Polygon'?raw.coordinates.map(ring=>ring.map(([lon,lat])=>[lat,lon])):
      !Array.isArray(raw)||!raw.length?[]:typeof raw[0]?.[0]==='number'?[raw]:raw;
    const normalized=rings.map(ring=>{
      const p=ring.map(v=>[...v]);
      if(p.length>1&&p[0][0]===p.at(-1)[0]&&p[0][1]===p.at(-1)[1])p.pop();
      return p;
    });
    polygon=normalized[0]||null;holes=normalized.slice(1);
    unfinished=Array.isArray(r.editing_polygon?.points)?structuredClone(r.editing_polygon.points):null;
    replacing=!!r.editing_polygon?.replacing;
    state.bounds=polygon?boundsOf(polygon):r.bounds?.slice() || null;
    paths={route:freshPath(),area:freshPath()};copiedRoute=null;
    routeManual=r.mode==='route'&&r.route_mode==='manual';areaManual=r.mode==='area'&&(r.route_mode==='manual'||!!(r.start&&r.end));
    if(routeManual||areaManual){
      const item=paths[r.mode];item.points=[r.start,...(r.waypoints || []),r.end].filter(p=>Array.isArray(p));item.selected=item.points.length-1;
    }
  }
  el('route-navigate').onclick=()=>setManual(false);el('route-manual').onclick=()=>setManual(true);
  el('area-free').onclick=()=>setManual(false);el('area-manual').onclick=()=>setManual(true);
  el('draw-polygon').onclick=startPolygon;el('undo-polygon').onclick=undoVertex;el('close-polygon').onclick=finishPolygon;el('cancel-polygon').onclick=cancelPolygon;
  el('append-manual').onclick=()=>chooseManualTool();el('finish-manual').onclick=()=>{setTool('pan');paintPath();};
  el('insert-manual').onclick=()=>chooseManualTool(true);
  el('delete-manual').onclick=()=>{const item=path(),i=item.selected;if(i<0)return;setTool('pan');replacePoints(item.points.toSpliced(i,1),Math.min(i,item.points.length-2));};
  el('clear-manual').onclick=()=>{setTool('manual');replacePoints([],-1);};
  el('undo-manual').onclick=undoManual;el('raise-manual').onclick=()=>reorder(-1);el('lower-manual').onclick=()=>reorder(1);
  el('hud-undo').onclick=()=>state.tool==='polygon'?undoVertex():undoManual();
  el('hud-finish').onclick=()=>state.tool==='polygon'?finishPolygon():el('finish-manual').click();
  return {manual,paint,paintPath,syncHud,setBounds,addVertex,moveVertex,finishPolygon,addManual,insertVia,moveManual,selectManual,capture,restore,
    areaName:()=>map()?.areaName(activeRing(),holes),choosingPolygon:polygonActive,
    pick:()=>manual()&&(state.mode==='route'||state.bounds)&&!polygonActive()?chooseManualTool():startPolygon(),
    pathPoints:()=>path().points};
}
