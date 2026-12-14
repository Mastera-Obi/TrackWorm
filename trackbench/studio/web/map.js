import {captureBasemap} from './map-snapshot.js';
import {contains} from './geometry.js';
import {icon} from './icons.js';
import {pointTypes} from './layout-points.js';

const el = id => document.getElementById(id);
const pathTypes = new Set(['path','footway','steps','cycleway','bridleway','pedestrian']);
const majorTypes = new Set(['motorway','trunk','primary','secondary','tertiary']);
const toBounds = b => L.latLngBounds([b[0],b[1]], [b[2],b[3]]);
const fromBounds = b => [b.getSouth(),b.getWest(),b.getNorth(),b.getEast()];
const osmCredit = '© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap contributors</a> · <a href="https://www.openstreetmap.org/fixthemap" target="_blank" rel="noopener">修订地图</a>';
const demCredit = 'DEM <a href="https://registry.opendata.aws/terrain-tiles/" target="_blank" rel="noopener">Mapzen Terrain Tiles</a>';

function roadStyle(feature) {
  const kind = feature.properties?.highway;
  if (kind==='cycleway') return {color:'#567fa7',weight:1.7,dashArray:'3 4',opacity:.95};
  if (pathTypes.has(kind)) return {color:'#a36951',weight:1.7,dashArray:'3 4',opacity:.9};
  if (majorTypes.has(kind)) {
    const color = kind==='tertiary'?'#fff0bb':kind==='secondary'?'#f8db93':'#efa37e';
    return {color,weight:kind==='tertiary'?4.2:5,opacity:1};
  }
  return {color:'#fffdf8',weight:3.3,opacity:1};
}
function labelList(data) {
  const result = [], names = new Set();
  function add(name,lat,lon,place) {
    if (!name || names.has(name) || /^[A-Za-z]?\s?\d+$/.test(name) || !Number.isFinite(lat) || !Number.isFinite(lon)) return;
    names.add(name);
    result.push({name,lat,lon,place});
  }
  for (const item of data.places || []) add(item.name,item.lat,item.lon,true);
  for (const feature of data.features || []) {
    const geometry = feature.geometry;
    const line = geometry?.type === 'LineString' ? geometry.coordinates : geometry?.coordinates?.[0];
    const point = line?.[Math.floor(line.length / 2)];
    if (point) add(feature.properties?.name,point[1],point[0],false);
  }
  return result;
}

export function createMap(config, events) {
  const map = L.map('map',{zoomControl:false,preferCanvas:true,zoomSnap:.25,zoomDelta:1,minZoom:2,maxZoom:20,boxZoom:false,attributionControl:true});
  const sample = toBounds(config.sample_bounds);
  let sourceConfig = config;
  let source = toBounds(config.source_bounds || config.sample_bounds);
  map.setView(config.center, config.zoom || 16);
  map.attributionControl.setPrefix(false);
  L.control.scale({imperial:false,maxWidth:105}).addTo(map);
  map.createPane('relief').style.zIndex = 205;
  map.createPane('roads').style.zIndex = 410;
  map.createPane('placeNames').style.zIndex = 435;
  map.getPane('placeNames').style.pointerEvents = 'none';
  map.createPane('selection').style.zIndex = 445;
  const roadRenderer = L.canvas({pane:'roads',padding:.3});
  const selectionRenderer = L.svg({pane:'selection',padding:.3});
  const relief = L.imageOverlay('/assets/wutong-relief.webp',sample,{pane:'relief',interactive:false,attribution:demCredit});
  const tiles = config.tile_url ? L.tileLayer(config.tile_url,{
    maxNativeZoom:19,maxZoom:20,updateWhenIdle:true,keepBuffer:2,crossOrigin:true,
    attribution:osmCredit
  }) : null;
  el('base-osm').disabled=!tiles;
  const roads = L.layerGroup().addTo(map);
  const labels = L.layerGroup().addTo(map);
  let labelCandidates = [], labelMarkers = new Map(), routeLine, rectangle, searchMarker, importSource = !source.equals(sample), overlayFeatures=[];
  let mode = 'route',tool = 'a',selectedBounds = null, drawing = null;
  let areaRing=[],areaHoles=[],areaOpen=false,areaLayer=null;
  const guideMarkers=[],viaMarkers=[],layoutPins=new Map();
  const alternateLines=L.layerGroup().addTo(map),partialLines=L.layerGroup().addTo(map);
  const points = {a:null,b:null}, handles = [];
  const selectedStyle = {renderer:selectionRenderer,className:'drawn-area',color:'#167d82',weight:2.2,fillColor:'#18bca9',fillOpacity:.09,dashArray:'7 4',interactive:false};
  map.attributionControl.addAttribution(osmCredit);
  function backdrop() {
    events.mapChanged();
    const standard = el('base-osm').checked;
    const atSample = sample.contains(map.getCenter());
    if (tiles && (standard || !sample.contains(map.getBounds()))) tiles.addTo(map);
    else tiles?.remove();
    if (!standard && sample.intersects(map.getBounds())) relief.addTo(map);
    else relief.remove();
    let sourceName = sourceConfig.source_label || '深圳 · 梧桐山';
    if (!source.contains(map.getCenter())) sourceName = tiles?'在线地图 · OpenStreetMap':'在线底图已关闭';
    else if (!importSource && atSample) sourceName = standard ? '深圳 · 梧桐山 / 在线底图' : '深圳 · 梧桐山 / 离线样区';
    el('source-name').textContent = sourceName;
    el('zoom-level').textContent = 'Z ' + Number(map.getZoom().toFixed(2));
  }
  function refreshLabels() {
    if (!el('layer-labels').checked) {labels.clearLayers();labelMarkers.clear();return;}
    const z = map.getZoom(), size = map.getSize(), used = [], visible = new Set();
    if (z >= 12) {
      for (const item of labelCandidates) {
        const p = map.latLngToContainerPoint([item.lat,item.lon]), w = Math.min(item.name.length,20)*11 + 16;
        const rect = [p.x-w/2,p.y-10,p.x+w/2,p.y+10];
        if (rect[2]<0 || rect[0]>size.x || rect[3]<0 || rect[1]>size.y) continue;
        if (used.some(r=>rect[0]<r[2]+13&&rect[2]+13>r[0]&&rect[1]<r[3]+9&&rect[3]+9>r[1])) continue;
        used.push(rect);visible.add(item);
        if (!labelMarkers.has(item)) {
          const name = document.createElement('span');
          name.textContent = (item.place ? '• ' : '') + item.name;
          const mark = L.tooltip({permanent:true,interactive:false,direction:'center',pane:'placeNames',className:'road-name',opacity:.95}).setLatLng([item.lat,item.lon]).setContent(name);
          labels.addLayer(mark);labelMarkers.set(item,mark);
        }
        if (used.length >= Math.min(70,Math.max(10,Math.round(size.x*size.y/9500)))) break;
      }
    }
    for (const [item,mark] of labelMarkers) if (!visible.has(item)) {labels.removeLayer(mark);labelMarkers.delete(item);}
  }
  function loadOverlay(data) {
    if (!Array.isArray(data?.features)) return;
    overlayFeatures=data.features;events.mapChanged();
    roads.clearLayers();
    const options = {renderer:roadRenderer,interactive:false,smoothFactor:1.1};
    const casing = L.geoJSON(data,{...options,filter:f=>!pathTypes.has(f.properties?.highway),style:f=>({color:majorTypes.has(f.properties?.highway)?'#b28d62':'#9b978a',weight:roadStyle(f).weight+1.7,opacity:.9})});
    const surfaces = L.geoJSON(data,{...options,style:roadStyle});
    roads.addLayer(casing);roads.addLayer(surfaces);
    labels.clearLayers();labelMarkers.clear();labelCandidates = labelList(data);refreshLabels();
  }
  tiles?.on('load',()=>events.mapChanged());relief.on('load',()=>events.mapChanged());
  function collectBasemap(){
    if(!el('map').clientWidth||!el('map').clientHeight)return null;
    const bounds=mode==='route'?routeLine?.getBounds():areaOpen?null:selectedBounds;
    return captureBasemap({map,bounds,tiles,relief,roads,source,sample,sourceLabel:sourceConfig.source_label||'导入地图',localSample:!importSource});
  }
  function clearHandles() {while(handles.length) handles.pop().remove();}
  function paintBounds(b) {
    if (!rectangle) rectangle = L.rectangle(b,selectedStyle).addTo(map);
    else rectangle.setBounds(b);
  }
  function setBounds(values,ring=[],open=false,holes=[]) {
    events.mapChanged();areaRing=ring;areaHoles=holes;areaOpen=open;areaLayer?.remove();areaLayer=null;
    selectedBounds = values ? toBounds(values) : null;
    clearHandles();
    if (mode!=='route' && (open || ring.length)) {
      rectangle?.remove();rectangle=null;
      const redraw=pts=>{
        const style={...selectedStyle,className:'drawn-area',fill:!open};
        const shape=!open&&holes.length?[pts,...holes]:pts;
        if(areaLayer)areaLayer.setLatLngs(shape);
        else if(pts.length>1)areaLayer=(open?L.polyline(shape,style):L.polygon(shape,style)).addTo(map);
      };
      redraw(ring);
      ring.forEach((p,i)=>{
        const marker=L.marker(p,{draggable:true,title:'边界顶点 '+(i+1),icon:L.divIcon({className:'corner-icon polygon-vertex',html:'<span></span>',iconSize:[14,14],iconAnchor:[7,7]}),zIndexOffset:410}).addTo(map);
        marker.on('drag',()=>{const latlng=marker.getLatLng();redraw(ring.map((v,j)=>i===j?[latlng.lat,latlng.lng]:v));});
        marker.on('dragend',()=>{const ll=marker.getLatLng();events.vertex(i,[ll.lat,ll.lng]);});
        if(open && i===0)marker.on('click',()=>events.finishPolygon());
        handles.push(marker);
      });return;
    }
    if (!selectedBounds || mode === 'route') {rectangle?.remove();rectangle = null;return;}
    paintBounds(selectedBounds);
    const corners = [selectedBounds.getNorthWest(),selectedBounds.getNorthEast(),selectedBounds.getSouthEast(),selectedBounds.getSouthWest()];
    corners.forEach((corner,i)=>{
      const opposite = corners[(i+2)%4];
      const marker = L.marker(corner,{draggable:true,keyboard:true,title:'拖动调整范围角点',icon:L.divIcon({className:'corner-icon',html:'<span></span>',iconSize:[14,14],iconAnchor:[7,7]}),zIndexOffset:400}).addTo(map);
      marker.on('drag',()=>paintBounds(L.latLngBounds(opposite,marker.getLatLng())));
      marker.on('dragend',()=>events.bounds(fromBounds(L.latLngBounds(opposite,marker.getLatLng()))));
      handles.push(marker);
    });
  }
  function endpoint(which,point) {
    points[which]?.remove();points[which] = null;
    if (!point || mode !== 'route') return;
    const letter = which.toUpperCase();
    points[which] = L.marker(point,{draggable:true,title:'拖动'+letter+'调整位置',
      icon:L.divIcon({className:'endpoint-icon '+(which==='a'?'start':'end'),html:'<span><b>'+letter+'</b></span>',iconSize:[28,28],iconAnchor:[7,27]}),zIndexOffset:500}).addTo(map);
    points[which].on('dragend',e=>{const p=e.target.getLatLng();events.point(which,[p.lat,p.lng],null,true);});
  }
  function manual(points,selected=-1) {
    while(guideMarkers.length)guideMarkers.pop().remove();
    points.forEach((point,i)=>{
      const label=i===0?'A':i===points.length-1?'B':String(i);
      const marker=L.marker(point,{draggable:true,title:'走线点 '+label,autoPan:true,zIndexOffset:selected===i?551:550,
        icon:L.divIcon({className:'manual-marker '+(i===0?'start':i===points.length-1?'end':'via')+(selected===i?' selected':''),html:'<span>'+label+'</span>',iconSize:[24,24],iconAnchor:[12,12]})}).addTo(map);
      marker.on('click',()=>events.selectManual(i));
      marker.on('dragend',()=>{const p=marker.getLatLng();events.moveManual(i,[p.lat,p.lng]);});
      guideMarkers.push(marker);
    });
  }
  function viaPins(vias){
    while(viaMarkers.length)viaMarkers.pop().remove();
    vias.forEach((point,i)=>{
      const marker=L.marker(point,{draggable:true,autoPan:true,title:'拖动途经点 '+(i+1),zIndexOffset:540,
        icon:L.divIcon({className:'manual-marker via navigation-via',html:'<span>'+(i+1)+'</span>',iconSize:[24,24],iconAnchor:[12,12]})}).addTo(map);
      marker.on('dragend',()=>{const p=marker.getLatLng();events.moveVia(i,[p.lat,p.lng]);});
      viaMarkers.push(marker);
    });
  }
  function layoutPin(key,pos){
    const old=layoutPins.get(key);
    if(!pos){old?.remove();layoutPins.delete(key);return;}
    if(old){const ll=old.getLatLng();if(ll.lat!==pos[0]||ll.lng!==pos[1])old.setLatLng(pos);return;}
    const {name,mark}=pointTypes[key];
    const marker=L.marker(pos,{draggable:true,autoPan:true,title:name,zIndexOffset:560,
      icon:L.divIcon({className:'layout-pin pin-'+key,html:'<span>'+mark+'</span>',iconSize:[24,24],iconAnchor:[12,12]})}).addTo(map);
    marker.on('dragend',()=>{const ll=marker.getLatLng();events.layoutPoint(key,[ll.lat,ll.lng]);});layoutPins.set(key,marker);
  }
  function alternatives(list=[],choice=0){
    alternateLines.clearLayers();
    for(const option of list){
      if(option.choice===choice||!Array.isArray(option.geometry)||option.geometry.length<2)continue;
      const line=L.polyline(option.geometry,{renderer:selectionRenderer,className:'alternative-route',color:'#697d99',opacity:.82,
        weight:4,lineJoin:'round',bubblingMouseEvents:false}).addTo(alternateLines);
      line.on('click',e=>{
        const pos=[e.latlng.lat,e.latlng.lng];
        if(tool==='zone')events.zone(point);
    else if(tool.startsWith('layout-'))events.layoutPoint(tool.slice(7),pos);
        else if(tool==='via')events.via(pos);else if(tool==='a'||tool==='b')events.point(tool,pos);else events.alternative(option.choice);
      });
    }
    routeLine?.bringToFront();
  }
  function partial(details,from,to){
    partialLines.clearLayers();
    for(const leg of details?.legs||[]){
      if(!leg.connected||!Array.isArray(leg.geometry)||leg.geometry.length<2)continue;
      L.polyline(leg.geometry,{renderer:selectionRenderer,className:'connected-route-leg',color:'#167e83',weight:4,interactive:false}).addTo(partialLines);
    }
    const failed=details?.failed_leg;
    if(!Number.isInteger(failed)||failed<1)return;
    for(const pos of [from,to]){
      if(pos)L.circleMarker(pos,{renderer:selectionRenderer,className:'failed-route-anchor',radius:15,color:'#bc572b',
        weight:2.5,fill:false,interactive:false}).addTo(partialLines);
    }
  }
  let corridor=null,corridorRadius=150;
  function corridorWidth(){
    if(!corridor)return;
    const mid=map.getSize().divideBy(2),latlng=map.containerPointToLatLng(mid);
    const metres=map.distance(latlng,map.containerPointToLatLng(mid.add([100,0])))/100;
    corridor.setStyle({weight:2*corridorRadius/Math.max(.01,metres)});
  }
  function coverage(data,radius){
    corridor?.remove();corridor=null;
    if(!data)return;
    corridorRadius=radius;
    corridor=L.geoJSON(data,{renderer:selectionRenderer,interactive:false,className:'route-corridor',style:{color:'#18bca9',opacity:.17,lineCap:'round',lineJoin:'round'}}).addTo(map);
    corridorWidth();corridor.bringToBack();
  }
  function route(data) {
    events.mapChanged();routeLine?.remove();routeLine = null;
    partialLines.clearLayers();
    if (!data) return;
    routeLine = L.geoJSON(data,{renderer:selectionRenderer,interactive:false,
      className:'resolved-route',style:f=>f.properties?.direction==='return'?{className:'resolved-route return-route',color:'#a95c3d',weight:3,dashArray:'7 7'}:{className:'resolved-route',color:'#18bca9',weight:5,opacity:1}}).addTo(map);
  }
  function configure(nextMode,nextTool) {
    mode=nextMode;tool=nextTool;
    const draw=tool==='draw',select=tool!=='pan';
    el('map').classList.toggle('draw-tool',draw);el('map').classList.toggle('pick-tool',select&&!draw);
    if (draw) {map.dragging.disable();map.touchZoom.disable();} else {map.dragging.enable();map.touchZoom.enable();}
    el('pan-tool').classList.toggle('active',!select);el('select-tool').classList.toggle('active',select);
    el('pan-tool').setAttribute('aria-pressed',String(!select));el('select-tool').setAttribute('aria-pressed',String(select));
    el('select-tool').replaceChildren(icon(mode==='route'?'pin':'area'));
    el('select-tool').title = mode==='route'?'在地图上选取路线点':'在地图上选取边界或走线点';
  }
  function resetSource(nextConfig) {
    sourceConfig = nextConfig;source=toBounds(nextConfig.source_bounds || nextConfig.sample_bounds || config.sample_bounds);
    importSource=!source.equals(sample);
    if (nextConfig.source_bounds) map.fitBounds(source,{padding:[35,35],maxZoom:17});
    backdrop();
  }
  function areaName(ring,holes){
    if(!selectedBounds)return '';
    const middle=selectedBounds.getCenter();
    const within=item=>selectedBounds.contains([item.lat,item.lon])&&(!ring.length||contains(ring,[item.lat,item.lon]))&&!holes.some(h=>contains(h,[item.lat,item.lon]));
    const nearby=labelCandidates.filter(within).sort((a,b)=>Number(b.place)-Number(a.place)||map.distance(middle,[a.lat,a.lon])-map.distance(middle,[b.lat,b.lon]));
    return nearby[0]?.name || (sample.contains(selectedBounds)?'梧桐山':middle.lat.toFixed(3)+'°, '+middle.lng.toFixed(3)+'°');
  }
  function fit(animate=true) {
    function room(padding) {
      if (!window.matchMedia('(max-width: 700px)').matches) return {padding:[padding,padding]};
      const height=map.getSize().y, frame=map.getContainer().getBoundingClientRect();
      const tools=document.querySelector('.map-toolbar')?.getBoundingClientRect();
      const top=Math.min(height*.35,Math.max(85,(tools?.bottom || frame.top)-frame.top+30));
      return {paddingTopLeft:[27,top],paddingBottomRight:[27,Math.min(height*.20,65)]};
    }
    const areaView=areaOpen&&areaRing.length?L.latLngBounds(areaRing):selectedBounds;
    if (mode !== 'route' && areaView) {map.fitBounds(areaView,{...room(56),maxZoom:18,animate:animate!==false});return;}
    const p = [...Object.values(points),...guideMarkers,...viaMarkers].filter(Boolean).map(v=>v.getLatLng());
    if (mode==='route' && p.length) {
      const b=L.latLngBounds(p);
      if (routeLine) b.extend(routeLine.getBounds());
      map.fitBounds(b,{...room(60),maxZoom:17,animate:animate!==false});return;
    }
    map.fitBounds(source,{...room(24),maxZoom:17,animate:animate!==false});
  }
  function focus(point,zoom) {map.setView(point, Math.max(map.getZoom(),zoom || 16));}
  function found(point) {
    searchMarker?.remove();
    searchMarker=L.marker(point,{keyboard:false,interactive:false,icon:L.divIcon({className:'search-pin',html:'<span></span>',iconSize:[16,16],iconAnchor:[8,8]})}).addTo(map);
    focus(point);
  }
  map.on('click',e=>{
    const point=[e.latlng.lat,e.latlng.lng];
    if(tool==='zone')events.zone(point);
    else if(tool.startsWith('layout-'))events.layoutPoint(tool.slice(7),point);
    else if(tool==='polygon')events.addVertex(point);
    else if(tool==='manual')events.addManual(point);
    else if(tool==='via')events.via(point);
    else if(mode==='route'&&(tool==='a'||tool==='b'))events.point(tool,point);
  });
  map.on('contextmenu',e=>{
    if(!events.canInsertVia())return;
    const pos=[e.latlng.lat,e.latlng.lng],button=document.createElement('button');
    button.type='button';button.className='map-via-action';button.textContent='途经这里';
    button.onclick=()=>{map.closePopup();events.insertVia(pos);};
    L.popup({closeButton:true}).setLatLng(e.latlng).setContent(button).openOn(map);
  });
  map.on('moveend zoomend',()=>{backdrop();refreshLabels();corridorWidth();});
  let cursorAt=0;
  map.on('mousemove',e=>{const now=performance.now();if (now-cursorAt<120) return;cursorAt=now;el('cursor-coords').textContent=e.latlng.lat.toFixed(5)+'°, '+e.latlng.lng.toFixed(5)+'°';});
  const container=el('map');
  container.addEventListener('click',e=>{
    if(!tool.startsWith('layout-'))return;
    const element=e.target.closest('.leaflet-marker-icon');if(!element)return;
    const candidates=[...Object.values(points),...guideMarkers,...viaMarkers,...handles,...layoutPins.values()];
    const existing=candidates.find(m=>m?.getElement()===element);
    const ll=existing?.getLatLng()||map.mouseEventToLatLng(e);
    e.preventDefault();e.stopImmediatePropagation();events.layoutPoint(tool.slice(7),[ll.lat,ll.lng]);
  },true);
  container.addEventListener('pointerdown',e=>{
    if (tool!=='draw'||e.button!==0||!e.isPrimary||e.target.closest('.leaflet-marker-icon,.leaflet-control')) return;
    e.preventDefault();e.stopPropagation();clearHandles();areaLayer?.remove();areaLayer=null;
    drawing={id:e.pointerId,origin:map.mouseEventToLatLng(e),x:e.clientX,y:e.clientY};
    container.setPointerCapture(e.pointerId);
  },true);
  container.addEventListener('pointermove',e=>{
    if (drawing?.id!==e.pointerId) return;
    paintBounds(L.latLngBounds(drawing.origin,map.mouseEventToLatLng(e)));
  });
  function cancelDrawing() {
    if (!drawing) return;
    const id=drawing.id;drawing=null;
    if (container.hasPointerCapture(id)) container.releasePointerCapture(id);
    setBounds(selectedBounds?fromBounds(selectedBounds):null,areaRing,areaOpen,areaHoles);
  }
  container.addEventListener('pointercancel',cancelDrawing);
  container.addEventListener('pointerup',e=>{
    if (drawing?.id!==e.pointerId) return;
    const drag=drawing;drawing=null;container.releasePointerCapture(e.pointerId);
    if (Math.abs(e.clientX-drag.x)<5||Math.abs(e.clientY-drag.y)<5) {setBounds(selectedBounds?fromBounds(selectedBounds):null,areaRing,areaOpen,areaHoles);return;}
    events.bounds(fromBounds(L.latLngBounds(drag.origin,map.mouseEventToLatLng(e))));
  });
  el('zoom-in').onclick=()=>map.zoomIn();el('zoom-out').onclick=()=>map.zoomOut();el('fit-view').onclick=fit;
  el('layer-roads').onchange=e=>{if (e.target.checked) roads.addTo(map);else roads.remove();events.mapChanged();};
  el('layer-labels').onchange=refreshLabels;
  el('base-relief').onchange=backdrop;el('base-osm').onchange=backdrop;
  const references=document.createElement('div');
  references.className='map-references';
  references.innerHTML='<strong>在外部地图核对中心点</strong><a target="_blank" rel="noopener noreferrer">高德地图 ↗</a><a target="_blank" rel="noopener noreferrer">Google Earth ↗</a><button class="text-btn" type="button">导出路线与选区 KML</button>';
  el('layer-panel').append(references);
  const [amap,earth]=references.querySelectorAll('a');
  function referenceLinks(){
    const {lat,lng}=map.getCenter().wrap();
    const longitude=lng.toFixed(7),latitude=lat.toFixed(7);
    amap.href='https://uri.amap.com/marker?position='+longitude+','+latitude+'&coordinate=wgs84&name=TrackWorm&src=TrackWorm';
    earth.href='https://earth.google.com/web/search/'+latitude+','+longitude;
  }
  map.on('moveend',referenceLinks);
  references.querySelector('button').onclick=()=>{
    const shapes=[];
    const format=points=>points.map(([lon,lat])=>Number(lon).toFixed(7)+','+Number(lat).toFixed(7)+',0').join(' ');
    for(const feature of routeLine?.toGeoJSON(false).features || []){
      if(feature.geometry.type!=='LineString')continue;
      shapes.push('<LineString><tessellate>1</tessellate><coordinates>'+format(feature.geometry.coordinates)+'</coordinates></LineString>');
    }
    if(mode!=='route' && selectedBounds && !areaOpen){
      const corners=[selectedBounds.getNorthWest(),selectedBounds.getNorthEast(),selectedBounds.getSouthEast(),selectedBounds.getSouthWest()];
      const outer=areaRing.length?areaRing:corners.map(p=>[p.lat,p.lng]);
      const ring=points=>'<LinearRing><coordinates>'+format([...points,points[0]].map(([lat,lon])=>[lon,lat]))+'</coordinates></LinearRing>';
      shapes.push('<Polygon><outerBoundaryIs>'+ring(outer)+'</outerBoundaryIs>'+areaHoles.map(h=>'<innerBoundaryIs>'+ring(h)+'</innerBoundaryIs>').join('')+'</Polygon>');
    }
    if(!shapes.length){
      const p=map.getCenter().wrap();
      shapes.push('<Point><coordinates>'+format([[p.lng,p.lat]])+'</coordinates></Point>');
    }
    const xml='<?xml version="1.0" encoding="UTF-8"?><kml xmlns="http://www.opengis.net/kml/2.2"><Placemark><name>TrackWorm</name><description>© OpenStreetMap contributors · https://www.openstreetmap.org/copyright</description><MultiGeometry>'+shapes.join('')+'</MultiGeometry></Placemark></kml>';
    const link=document.createElement('a');
    link.href=URL.createObjectURL(new Blob([xml],{type:'application/vnd.google-earth.kml+xml'}));
    link.download='TrackWorm.kml';
    link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),30000);
  };
  el('layers-toggle').onclick=()=>{const panel=el('layer-panel');panel.hidden=!panel.hidden;el('layers-toggle').setAttribute('aria-expanded',String(!panel.hidden));};
  if(!importSource){
    // Fill the initial map with measured terrain, including on wide desktop displays.
    const cover = map.getBoundsZoom(sample,true);
    map.setView(sample.getCenter(),Math.min(18,Math.max(cover,config.zoom || 16)),{animate:false});
  } else {map.fitBounds(source,{padding:[20,20],maxZoom:18});}
  backdrop();
  referenceLinks();
  const annotations=L.layerGroup().addTo(map);
  function zones(areas,draft){
    annotations.clearLayers();
    const colors={water:'#1687db',clear:'#475569',commercial:'#6657cf',industrial:'#73665b',residential:'#e48626',village:'#cc5867'};
    for(const area of [...areas,...(draft?[draft]:[])]){
      const pts=area.points, style={color:colors[area.kind],weight:2,fillOpacity:.19,interactive:false,pane:'selection'};
      if(pts.length>=2)(pts.length>2?L.polygon:L.polyline)(pts,{...style,dashArray:area===draft?'6 4':null}).addTo(annotations);
      if(area===draft)for(const p of pts)L.circleMarker(p,{...style,radius:4,fillOpacity:1}).addTo(annotations);
    }
  }
  return {zones,configure,loadOverlay,collectBasemap,areaName,endpoint,manual,viaPins,layoutPin,alternatives,partial,route,coverage,setBounds,fit,focus,found,cancelDrawing,resetSource,
    constructionSnapshot:()=>({roads:overlayFeatures,sampleBounds:config.sample_bounds,sourceBounds:fromBounds(source),source:sourceConfig.source_label}),
    resize:()=>map.invalidateSize({pan:false,animate:false}),sample,
    distance:(a,b)=>map.distance(a,b)};
}
