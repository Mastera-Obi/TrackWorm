import {icon} from './icons.js';

const el = id => document.getElementById(id);
const pathTypes = new Set(['path','footway','steps','cycleway','bridleway','pedestrian']);
const majorTypes = new Set(['motorway','trunk','primary','secondary','tertiary']);
const toBounds = b => L.latLngBounds([b[0],b[1]], [b[2],b[3]]);
const fromBounds = b => [b.getSouth(),b.getWest(),b.getNorth(),b.getEast()];
const osmCredit = '© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap contributors</a> · <a href="https://www.openstreetmap.org/fixthemap" target="_blank" rel="noopener">修订地图</a>';
const demCredit = 'DEM <a href="https://registry.opendata.aws/terrain-tiles/" target="_blank" rel="noopener">Mapzen Terrain Tiles</a>';

function roadStyle(feature) {
  const kind = feature.properties?.highway;
  if (pathTypes.has(kind)) return {color:'#9a7750',weight:1.6,dashArray:'3 4',opacity:.85};
  if (majorTypes.has(kind)) return {color:'#dfa856',weight:4.5,opacity:1};
  return {color:'#fff9e6',weight:3.3,opacity:1};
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
  const points = {a:null,b:null}, handles = [];
  const selectedStyle = {renderer:selectionRenderer,color:'#32684d',weight:2.2,fillColor:'#90b567',fillOpacity:.18,dashArray:'7 4',interactive:false};
  map.attributionControl.addAttribution(osmCredit);
  function backdrop() {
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
    overlayFeatures=data.features;
    roads.clearLayers();
    const options = {renderer:roadRenderer,interactive:false,smoothFactor:1.1};
    const casing = L.geoJSON(data,{...options,filter:f=>!pathTypes.has(f.properties?.highway),style:f=>({color:majorTypes.has(f.properties?.highway)?'#a58a62':'#87978a',weight:roadStyle(f).weight+1.7,opacity:.9})});
    const surfaces = L.geoJSON(data,{...options,style:roadStyle});
    roads.addLayer(casing);roads.addLayer(surfaces);
    labels.clearLayers();labelMarkers.clear();labelCandidates = labelList(data);refreshLabels();
  }
  function clearHandles() {while(handles.length) handles.pop().remove();}
  function paintBounds(b) {
    if (!rectangle) rectangle = L.rectangle(b,selectedStyle).addTo(map);
    else rectangle.setBounds(b);
  }
  function setBounds(values) {
    selectedBounds = values ? toBounds(values) : null;
    clearHandles();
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
  function route(data) {
    routeLine?.remove();routeLine = null;
    if (!data || mode !== 'route') return;
    routeLine = L.geoJSON(data,{renderer:selectionRenderer,interactive:false,
      style:f=>f.properties?.direction==='return'?{color:'#a4562a',weight:3,dashArray:'7 7'}:{color:'#167052',weight:5,opacity:.95}}).addTo(map);
  }
  function configure(nextMode,nextTool) {
    mode=nextMode;tool=nextTool;
    const draw=tool==='draw',select=tool!=='pan';
    el('map').classList.toggle('draw-tool',draw);el('map').classList.toggle('pick-tool',select&&!draw);
    if (draw) {map.dragging.disable();map.touchZoom.disable();} else {map.dragging.enable();map.touchZoom.enable();}
    el('pan-tool').classList.toggle('active',!select);el('select-tool').classList.toggle('active',select);
    el('pan-tool').setAttribute('aria-pressed',String(!select));el('select-tool').setAttribute('aria-pressed',String(select));
    el('select-tool').replaceChildren(icon(mode==='route'?'pin':'area'));
    el('select-tool').title = mode==='route'?'在地图上选取端点':'在地图上框选范围';
  }
  function resetSource(nextConfig) {
    sourceConfig = nextConfig;source=toBounds(nextConfig.source_bounds || nextConfig.sample_bounds || config.sample_bounds);
    importSource=!source.equals(sample);
    if (nextConfig.source_bounds) map.fitBounds(source,{padding:[35,35],maxZoom:17});
    backdrop();
  }
  function fit() {
    if (mode !== 'route' && selectedBounds) {map.fitBounds(selectedBounds,{padding:[56,56],maxZoom:18});return;}
    const p = Object.values(points).filter(Boolean).map(v=>v.getLatLng());
    if (mode==='route' && p.length) {
      const b=L.latLngBounds(p);
      if (routeLine) b.extend(routeLine.getBounds());
      map.fitBounds(b,{padding:[60,60],maxZoom:17});return;
    }
    map.fitBounds(source,{padding:[24,24],maxZoom:17});
  }
  function focus(point,zoom) {map.setView(point, Math.max(map.getZoom(),zoom || 16));}
  function found(point) {
    searchMarker?.remove();
    searchMarker=L.marker(point,{keyboard:false,interactive:false,icon:L.divIcon({className:'search-pin',html:'<span></span>',iconSize:[16,16],iconAnchor:[8,8]})}).addTo(map);
    focus(point);
  }
  map.on('click',e=>{if (mode==='route' && (tool==='a'||tool==='b')) events.point(tool,[e.latlng.lat,e.latlng.lng]);});
  map.on('moveend zoomend',()=>{backdrop();refreshLabels();});
  let cursorAt=0;
  map.on('mousemove',e=>{const now=performance.now();if (now-cursorAt<120) return;cursorAt=now;el('cursor-coords').textContent=e.latlng.lat.toFixed(5)+'°, '+e.latlng.lng.toFixed(5)+'°';});
  const container=el('map');
  container.addEventListener('pointerdown',e=>{
    if (tool!=='draw'||e.button!==0||!e.isPrimary||e.target.closest('.leaflet-marker-icon,.leaflet-control')) return;
    e.preventDefault();e.stopPropagation();clearHandles();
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
    setBounds(selectedBounds?fromBounds(selectedBounds):null);
  }
  container.addEventListener('pointercancel',cancelDrawing);
  container.addEventListener('pointerup',e=>{
    if (drawing?.id!==e.pointerId) return;
    const drag=drawing;drawing=null;container.releasePointerCapture(e.pointerId);
    if (Math.abs(e.clientX-drag.x)<5||Math.abs(e.clientY-drag.y)<5) {setBounds(selectedBounds?fromBounds(selectedBounds):null);return;}
    events.bounds(fromBounds(L.latLngBounds(drag.origin,map.mouseEventToLatLng(e))));
  });
  el('zoom-in').onclick=()=>map.zoomIn();el('zoom-out').onclick=()=>map.zoomOut();el('fit-view').onclick=fit;
  el('layer-roads').onchange=e=>{if (e.target.checked) roads.addTo(map);else roads.remove();};
  el('layer-labels').onchange=refreshLabels;
  el('base-relief').onchange=backdrop;el('base-osm').onchange=backdrop;
  el('layers-toggle').onclick=()=>{const panel=el('layer-panel');panel.hidden=!panel.hidden;el('layers-toggle').setAttribute('aria-expanded',String(!panel.hidden));};
  if(!importSource){
    // Fill the initial map with measured terrain, including on wide desktop displays.
    const cover = map.getBoundsZoom(sample,true);
    map.setView(sample.getCenter(),Math.min(18,Math.max(cover,config.zoom || 16)),{animate:false});
  } else {map.fitBounds(source,{padding:[20,20],maxZoom:18});}
  backdrop();
  return {configure,loadOverlay,endpoint,route,setBounds,fit,focus,found,cancelDrawing,resetSource,
    constructionSnapshot:()=>({roads:overlayFeatures,sampleBounds:config.sample_bounds,sourceBounds:fromBounds(source),source:sourceConfig.source_label}),
    resize:()=>map.invalidateSize({pan:false,animate:false}),sample,
    distance:(a,b)=>map.distance(a,b)};
}
