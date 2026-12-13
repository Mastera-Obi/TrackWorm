import {icon,renderIcons} from './icons.js';
import {setupSliders} from './sliders.js';
import {studioPreferences} from './workspace.js';
import {mapSettings} from './settings.js';
import {drawElevation} from './elevation.js';
import {snapshotCache} from './map-snapshot.js';
import {drawingEditor} from './drawing.js';
import {districtUI} from './districts.js';
import {createMap} from './map.js';
import {projectLibrary} from './projects.js';
import {constructionDisplay} from './construction.js';
import {buildQueue} from './jobs-ui.js';
import {navigationEditor} from './navigation.js';
import {layoutPointEditor,pointTypes} from './layout-points.js';
import {roadSectionEditor} from './road-section.js';
import {setupStudio} from './studio.js';
import {setupInspector} from './editor.js';

const el = id => document.getElementById(id);
const modeNames = {route:'A/B 路线',roundtrip:'往返路线',area:'区域路网',terrain:'纯地形'};
const pointName = {a:'起点 A',b:'终点 B'};
const state = {mode:'route',tool:'a',activePoint:'a',points:{a:null,b:null},bounds:null,preview:null,
  jobs:new Map(),job:null,project:null,draft:null,view:'map',config:null,map:null,terrain:true};
let district,controls,drawing,snapshots,preferences,editProject=null,editToken=null,lastMapBuild=null,queue,navigation,layoutPoints,roadSection;
const previewClient=crypto.randomUUID();
let routeKey=null,routeChoice=0,restoredChoice=null,routeOptions=[],routeProblem=null,issuedPreview=null;
let previewCounter=0,routeController,searchCounter=0,viewer,viewerKey=null,viewerVersion=0,viewerAbort=null,outputJob=null,toastTimer,library,construction,openSequence=0,routeTimer;
const activeStatuses=new Set(['queued','running','cancelling','canceling','cancel_requested']);
const statusNames={queued:'已排队',running:'生成中',cancelling:'取消中',canceling:'取消中',cancel_requested:'取消中',cancelled:'已取消',canceled:'已取消',ready:'已完成',error:'生成失败'};
const current=()=>state.project || state.jobs.get(state.job);
const active=job=>job && activeStatuses.has(job.status);
const map = () => state.map;
const coord = p => p.map(n=>Number(n).toFixed(6)).join(', ');
const dist = n => n >= 1000 ? (n/1000).toFixed(2)+' km' : Math.round(n)+' m';
const bytes = n => n>=1048576?(n/1048576).toFixed(1)+' MB':n>=1024?Math.round(n/1024)+' KB':n+' B';
function notify(message) {
  clearTimeout(toastTimer);el('toast').textContent=message;el('toast').hidden=false;
  toastTimer=setTimeout(()=>el('toast').hidden=true,3700);
}
function feedback(id,text,bad=false) {
  const node=el(id);node.textContent=text || '';node.hidden=!text;node.classList.toggle('error',bad);
}
async function request(url,options={}) {
  let res;
  try {res=await fetch(url,options);} catch (error) {
    if(error.name==='AbortError') throw error;
    throw new Error('与本机服务的连接中断，请检查工作台是否仍在运行。');
  }
  const data=await res.json().catch(()=>({}));
  if(!res.ok) {const error=new Error(data.error || data.message || '请求失败（HTTP '+res.status+'）');error.status=res.status;error.details=data.details;throw error;}
  return data;
}
const post = (url,body,signal)=>request(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal});
const checked = id=>el(id).checked;
function parseCoord(text) {
  const parts=text.trim().replace(/[，；;]/g,',').split(/\s*,\s*|\s+/);
  if(parts.length!==2||parts.some(x=>!/^[-+]?(?:\d+\.?\d*|\.\d+)$/.test(x))) return null;
  const [lat,lon]=parts.map(Number);
  if(Math.abs(lat)>85||Math.abs(lon)>180) throw new Error('请输入有效的纬度、经度，例如 22.568296, 114.177356。');
  return [lat,lon];
}
function setTool(tool) {
  if(tool!=='zone')district?.leave();
  state.tool=tool;
  if(tool.startsWith('layout-'))el('stage-map')?.click();
  if(tool==='a'||tool==='b') state.activePoint=tool;
  map()?.configure(state.mode,tool);
  for(const k of ['a','b']) {
    el('pick-'+k).classList.toggle('armed',tool===k);
    el('pick-'+k).setAttribute('aria-pressed',String(tool===k));
  }
  const message=tool==='polygon'?'依次点选边界顶点，最后点击完成':tool==='manual'?'依次点选起点、途经点和终点':tool==='pan' ? (state.mode==='route'?'拖动平移地图 · 拖动 A/B 标记可调整位置':state.bounds?'拖动顶点调整范围 · 可在左侧重画':'拖动平移地图 · 点击左侧绘制边界')
    : tool==='draw'?'按住并拖动鼠标，框选生成范围':'单击地图设置'+pointName[tool]+' · 拖动地图可平移';
  el('instruction-text').textContent=tool.startsWith('layout-')?'单击地图设置'+pointTypes[tool.slice(7)].name:tool==='via'?'单击地图添加途经点':message;
  el('add-via').setAttribute('aria-pressed',String(tool==='via'));drawing?.syncHud();
  if(tool==='zone')el('instruction-text').textContent='依次点选分区边界，至少三点后按完成';
  layoutPoints?.paint();
}
function clearResults() {
  searchCounter++;
  for(const id of ['point-search','map-search-results']) {el(id).hidden=true;el(id).replaceChildren();}
}
function pointValue(k,data) {
  state.points[k]=data;
  const input=el('input-'+k);
  input.value=data?.name || (data?coord(data.pos):'');input.title=data?coord(data.pos):'';
  map()?.endpoint(k,data?.pos);
}
function setPoint(k,pos,name=null,dragged=false) {
  clearResults();pointValue(k,{pos,name});
  if(!dragged) {
    const other=k==='a'?'b':'a';
    setTool(state.points[other]?'pan':other);
  }
  feedback('build-message','');planRoute();
}
function chooseRoute(choice){if(choice!==routeChoice||!state.preview)planRoute(choice);}
function paintAlternatives(options,choice){
  routeOptions=options;map()?.alternatives(options,choice);
  const box=el('route-alternatives');box.replaceChildren();box.hidden=options.length<2;
  if(box.hidden)return;
  for(const option of options){
    const button=document.createElement('button');button.type='button';
    button.dataset.choice=String(option.choice);button.setAttribute('aria-pressed',String(option.choice===choice));
    const title=option.label||'路线 '+(option.choice+1);
    button.textContent=title+(Number.isFinite(option.length_m)?' · '+dist(option.length_m):'');
    button.onclick=()=>chooseRoute(option.choice);box.append(button);
  }
}
const pinLabel=(i,count)=>i===0?'A':i===count-1?'B':'途经点 '+i;
function disconnected(error,pins){
  const detail=error.details,failed=detail?.failed_leg,leg=detail?.legs?.[failed-1];
  const from=leg?.from??failed-1,to=leg?.to??failed;
  map()?.partial(detail,pins[from],pins[to]);
  if(!Number.isInteger(failed)||failed<1||!pins[from]||!pins[to])return error.message;
  const prefix=(detail.direction||leg?.direction)==='return'?'返程':'';
  return prefix+'第 '+failed+' 段（'+pinLabel(from,pins.length)+' → '+pinLabel(to,pins.length)+'）未连通。'+error.message+' 可拖动或删除该段的控制点后重新计算。';
}
function routeDelay(ms,signal){
  return new Promise((done,fail)=>{
    signal.throwIfAborted();
    const abort=()=>{clearTimeout(timer);fail(signal.reason);};
    const timer=setTimeout(()=>{signal.removeEventListener('abort',abort);done();},ms);
    signal.addEventListener('abort',abort,{once:true});
  });
}
async function routeRequest(payload,signal){
  for(let attempt=0;;attempt++){
    issuedPreview=payload.preview_revision;
    try{
      const result=await post('/api/route',payload,signal);
      if(issuedPreview===payload.preview_revision)issuedPreview=null;
      return result;
    }catch(e){
      if(!signal.aborted&&issuedPreview===payload.preview_revision)issuedPreview=null;
      if(e.status!==429||attempt>=3||signal.aborted)throw e;
      await routeDelay(350*(attempt+1),signal);
    }
  }
}
function cancelIssuedPreview(){
  const revision=issuedPreview;if(revision===null)return;
  issuedPreview=null;
  post('/api/route/cancel',{preview_client:previewClient,preview_revision:revision},AbortSignal.timeout(4000)).catch(()=>{});
}
async function planRoute(choice){
  const version=++previewCounter;routeController?.abort();routeController=new AbortController();
  const signal=routeController.signal,manual=drawing.manual(),pins=manual?drawing.pathPoints():navigation.points();
  clearInterval(routeTimer);state.preview=null;routeProblem=null;map()?.route(null);paintCoverage();
  el('retry-route').hidden=true;el('stop-route').hidden=true;
  const payload={mode:state.mode,route_mode:manual?'manual':'navigation'};
  if(manual){
    if(pins.length<2){cancelIssuedPreview();routeKey=null;paintAlternatives([],0);feedback('route-feedback',pins.length?'已选 A，继续点选途经点和 B。':'');return;}
    try{drawing.capture(payload,false);}catch(e){cancelIssuedPreview();paintAlternatives([],0);feedback('route-feedback',e.message,true);return;}
  }else{
    const {a,b}=state.points;
    if(state.mode!=='route'||!a||!b){cancelIssuedPreview();routeKey=null;paintAlternatives([],0);feedback('route-feedback','');return;}
    Object.assign(payload,{start:a.pos,end:b.pos,waypoints:navigation.waypoints(),roundtrip:checked('roundtrip')});
  }
  const key=JSON.stringify(payload);
  if(routeKey!==key){routeKey=key;routeChoice=restoredChoice??0;restoredChoice=null;paintAlternatives([],routeChoice);}
  if(Number.isInteger(choice)&&!manual){routeChoice=choice;paintAlternatives(routeOptions,choice);}
  if(!manual)payload.route_choice=routeChoice;
  payload.preview_client=previewClient;payload.preview_revision=version;
  const started=performance.now(),amount=pins.length-1;
  const pending=()=>{const s=Math.floor((performance.now()-started)/1000);
    const step=manual?'正在沿机动车道路连接 '+amount+' 段走线':payload.roundtrip?'正在查询去程和返程道路':'正在查询去程道路';
    feedback('route-feedback',step+' · '+s+' 秒'+(s>=8?'。可继续编辑地图或先保存草稿。':''));};
  pending();el('stop-route').hidden=false;routeTimer=setInterval(pending,1000);
  try{
    await routeDelay(180,signal);
    const data=await routeRequest(payload,signal);if(version!==previewCounter)return;
    state.preview=data;map()?.route(data.map);paintCoverage();
    if(!manual)paintAlternatives(data.alternatives||[],routeChoice);
    const lengths=data.lengths_m||[];
    const raw=data.provider||data.map?.features?.[0]?.properties?.route_source;
    const provider=typeof raw==='string'?raw:raw?.provider||raw?.name||raw?.host;
    const text=manual?'道路走线 · '+pins.length+' 个控制点'+(lengths.length?' · '+dist(lengths[0]):''):
      lengths.map((n,i)=>(i?'返程 ':'去程 ')+dist(n)).join(' · ')||'道路路线已就绪';
    feedback('route-feedback',text+(provider?' · '+provider:''));
  }catch(error){
    if(version!==previewCounter||signal.aborted)return;
    const message=disconnected(error,pins);
    if(Number.isInteger(error.details?.failed_leg))routeProblem=message;
    el('retry-route').hidden=false;feedback('route-feedback',message,true);
  }finally{if(version===previewCounter){clearInterval(routeTimer);el('stop-route').hidden=true;}}
}
function updateBounds(values,fit=false){drawing.setBounds(values,fit);}
function paintCoverage(){
  const use=state.mode==='route'&&checked('include-terrain');
  const type=el('terrain-coverage').value,min=el('corridor-threshold').valueAsNumber||10,radius=el('corridor-radius').valueAsNumber||150;
  const length=Math.max(0,...(state.preview?.lengths_m || []));
  const active=use&&(type==='corridor'||(type==='auto'&&length>=min*1000));
  map()?.coverage(active?state.preview?.map:null,radius);
  el('coverage-row').hidden=!use;el('corridor-fields').hidden=type==='full';
  el('threshold-row').hidden=type!=='auto';el('coverage-status').textContent=type==='full'?'生成路线外接范围内的地形。':length?active?'沿道路两侧各 '+radius+' 米生成地形和植被。':'当前路线生成完整地形。':'按实际道路长度选择地形范围。';
}
function navigatedRoundtrip(){return state.mode==='route'&&!drawing.manual()&&checked('roundtrip');}
function switchMode(value) {
  state.mode=value;clearResults();map()?.cancelDrawing();
  for(const btn of document.querySelectorAll('button[data-mode]')) {
    const active=btn.dataset.mode===value;btn.classList.toggle('active',active);btn.setAttribute('aria-pressed',String(active));
  }
  const route=value==='route',terrain=value==='terrain';
  el('route-fields').hidden=!route;el('area-fields').hidden=route;el('paths-row').hidden=value!=='area';
  el('include-terrain').disabled=terrain;el('include-terrain').checked=terrain||state.terrain;
  el('guardrails-row').hidden=terrain;el('guardrails').disabled=terrain;
  for(const node of document.querySelectorAll('.road-param'))node.hidden=terrain;
  el('map-mode').textContent=route?(drawing.manual()?'A/B 自定义走线':modeNames[navigatedRoundtrip()?'roundtrip':'route']):value==='area'?(drawing.manual()?'区域 · 指定走线':'区域 · 自由漫游'):modeNames[value];
  el('zip-included').hidden=terrain;
  el('format-hint').textContent=terrain?'TWPROJ 项目':'TWPROJ 项目 · AC ZIP';
  controls.updateVisibility();editControls();
  roadSection?.paint();
  const picking=route&&drawing.manual()?(drawing.pathPoints().length?'pan':'manual'):route?(state.points.a?(state.points.b?'pan':'b'):'a'):(state.bounds&&!drawing.choosingPolygon()?'pan':'polygon');
  setTool(picking);
  for(const k of ['a','b'])map()?.endpoint(k,route&&!drawing.manual()?state.points[k]?.pos:null);
  drawing.paint();if(picking==='polygon'&&!drawing.choosingPolygon())drawing.pick();
  planRoute();feedback('build-message','');
}
function note(container,text) {
  const p=document.createElement('p');p.className='search-note';p.textContent=text;
  container.replaceChildren(p);container.hidden=false;
}
function resultRow(item,action) {
  const button=document.createElement('button');button.type='button';button.className='search-row';
  const title=document.createElement('strong'),meta=document.createElement('small');
  title.textContent=item.name || '坐标位置';meta.textContent=coord([item.lat,item.lon])+(item.source?'  ·  '+item.source:'');
  button.append(title,meta);button.onclick=()=>action(item);return button;
}
function choosePlace(target,item) {
  const pos=[item.lat,item.lon];
  if(target!=='map') {setPoint(target,pos,item.name);if(state.points.a&&state.points.b)map().fit();else map().focus(pos);return;}
  map().found(pos);
  const container=el('map-search-results');note(container,(item.name || '已定位')+'  ·  '+coord(pos));
  const actions=document.createElement('div');actions.className='search-assign';
  if(state.mode==='route'&&!drawing.manual())for(const k of ['a','b']) {
    const btn=document.createElement('button');btn.textContent='设为'+pointName[k];btn.onclick=()=>setPoint(k,pos,item.name);actions.append(btn);
  }
  if(state.mode==='route'||drawing.manual()){
    const via=document.createElement('button');via.textContent='途经这里';via.onclick=()=>{clearResults();insertVia(pos,item.name);};actions.append(via);
  }
  const done=document.createElement('button');done.textContent='完成';done.onclick=clearResults;actions.append(done);container.append(actions);
}
async function search(target) {
  const input=el(target==='map'?'map-query':'input-'+target),query=input.value.trim();
  const container=el(target==='map'?'map-search-results':'point-search');
  clearResults();const seq=searchCounter;
  if(!query) {note(container,'输入地名或纬度、经度后按回车。');input.focus();return;}
  try {
    const pos=parseCoord(query);
    if(pos) {choosePlace(target,{name:null,lat:pos[0],lon:pos[1]});return;}
    note(container,'正在查询「'+query+'」…');
    const data=await post('/api/search',{query,limit:7});
    if(seq!==searchCounter)return;
    const places=(data.places || []).filter(p=>Number.isFinite(p.lat)&&Number.isFinite(p.lon));
    if(!places.length){note(container,'没有找到该地点，可尝试附近地名或输入经纬度。');return;}
    container.replaceChildren(...places.map(p=>resultRow(p,item=>choosePlace(target,item))));container.hidden=false;
  }catch(error){if(seq===searchCounter)note(container,error.message);}
}
function settings() {
  const values={...district.read(),...controls.read(),...layoutPoints.read(),...(state.mode==='terrain'?{}:roadSection.read()),scenery_assets:el('scenery-assets').value,vegetation:checked('vegetation'),guardrails:state.mode!=='terrain' && checked('guardrails')};
  if(values.scenery_assets==='auto'&&el('asset-track').value)values.asset_track=el('asset-track').value;
  if(state.mode!=='terrain'&&el('way-widths').value.trim()){
    const rows=el('way-widths').value.trim().split(/\r?\n/).filter(v=>v.trim()).map(v=>v.trim().split(/[，,\s]+/));
    if(rows.some(row=>row.length!==2||!(Number(row[1])>=1.4&&Number(row[1])<=60)))throw Error('分路段校准请每行填道路 ID 和 1.4–60 米的宽度。');
    values.width_overrides=Object.fromEntries(rows.map(([id,value])=>[id,Number(value)]));
  }
  values.bridge_assets=checked('bridge-assets');
  values.roadside_kit=state.mode!=='terrain' && checked('roadside-kit');
  if(state.mode==='terrain')delete values.survey;
  else if(values.survey && values.road_profile==='terrain' && checked('fit-survey'))values.fit_survey=true;
  if(values.road_profile==='terrain')values.terrain_grade=el('terrain-grade').valueAsNumber/100;
  for(const [input,key] of [['road-width','road_width'],['road-spacing','road_spacing'],['terrain-spacing','terrain_spacing']]) {
    if(state.mode==='terrain'&&input.startsWith('road'))continue;
    if(!checked('include-terrain')&&input==='terrain-spacing')continue;
    const field=el(input);
    if(!field.validity.valid){el('advanced').open=true;field.reportValidity();throw new Error('请检查生成设置。');}
    if(field.value!=='')values[key]=Number(field.value);
  }
  if(state.mode!=='terrain'){
    values.road_environment=el('road-environment').value;
    values.road_markings=el('road-markings').value;
    if(values.road_environment==='mountain'&&!values.road_width&&!el('width-compensation').value)
      values.mountain_bias=Number(el('mountain-bias').value);
    const factor=el('width-compensation');
    if(factor.value!==''){
      if(!factor.validity.valid || !Number.isFinite(factor.valueAsNumber)){el('advanced').open=true;factor.reportValidity();throw Error('路宽补偿系数须为 1.00–1.60。');}
      values.width_compensation=factor.valueAsNumber;
    }
    const width=el('drive-width-min');
    if(width.value!==''){
      if(!width.validity.valid||!Number.isFinite(width.valueAsNumber)){width.reportValidity();throw Error('请检查机动车道最小通行宽度。');}
      values.drive_width_min=width.valueAsNumber;
    }
  }
  if(state.mode==='route'&&checked('include-terrain')){
    values.terrain_coverage=el('terrain-coverage').value;
    for(const [id,key] of [['corridor-threshold','corridor_threshold_km'],['corridor-radius','corridor_radius_m']]){
      const field=el(id);
      if(!field.validity.valid||!Number.isFinite(field.valueAsNumber)){el('coverage-options').open=true;field.reportValidity();throw Error('请检查沿线地形的距离。');}
      values[key]=field.valueAsNumber;
    }
  }
  return values;
}
function jobTitle() {
  const named=el('project-name').value.trim();if(named)return named;
  if(state.mode==='route'&&!drawing.manual()){
    const names=[state.points.a?.name,state.points.b?.name].filter(Boolean);
    if(names.length)return names.join(' 至 ')+(names.length===1?'路线':'');
  }
  if(state.mode==='area'&&state.bounds)return '全路网 · '+drawing.areaName();
  return modeNames[navigatedRoundtrip()?'roundtrip':state.mode]+'模型';
}
async function mapRequest(draft=false,saveEditing=false) {
    if(!map())throw new Error('地图服务尚未就绪。');
    const target=!draft&&!checked('build-copy')?editProject:null,token=editToken;
    const formats=state.mode==='terrain'?['project']:['project','ac'];
    if(checked('export-obj'))formats.push('obj');
    if(checked('export-dae'))formats.push('dae');
    if(checked('export-fbx'))formats.push('fbx');
    const value={mode:state.mode,name:jobTitle(),terrain:checked('include-terrain'),road_scope:state.mode==='area'&&checked('include-paths')?'all':'motor',settings:settings(),formats};
    for(const key of ['max_grade','smoothing','side_blend','scene_padding','network_padding']){
      const input=el(key.replace('_','-'));if(input.disabled||input.value==='')continue;
      if(!input.validity.valid){el('advanced').open=true;input.reportValidity();throw new Error('请检查高级参数的取值。');}
      (key.endsWith('padding')?value:value.settings)[key]=key==='max_grade'?input.valueAsNumber/100:input.valueAsNumber;
    }
    if(!draft&&routeProblem&&(state.mode==='route'||drawing.manual()))throw Error(routeProblem);
    drawing.capture(value,draft,saveEditing);
    if(state.mode==='route'&&!drawing.manual()) {
      value.route_mode='navigation';
      value.waypoints=navigation.waypoints();value.route_choice=routeChoice;
      for(const k of ['a','b']) {
        const point=state.points[k],text=el('input-'+k).value.trim();
        if(!point || text!==(point.name || coord(point.pos))) {
          const coordinates=parseCoord(text);
          if(coordinates)pointValue(k,{pos:coordinates,name:null});
          else {
            if(draft){if(text)value[k==='a'?'start':'end']=text;continue;}
            setTool(k);
            if(text) {await search(k);throw new Error('请从搜索结果中选择'+pointName[k]+'。');}
            throw new Error('请在地图上选取'+pointName[k]+'，也可输入地名或坐标。');
          }
        }
      }
      if(state.points.a)value.start=state.points.a.pos;if(state.points.b)value.end=state.points.b.pos;
      if(checked('roundtrip'))value.mode='roundtrip';
    }
    await snapshots.attach(value);
    if(target){value.project_id=target;if(token)value.revision_token=token;}
    return value;
}
async function build() {
  const button=el('build-btn');if(button.disabled)return;
  if(!el('project-name').value.trim()){newProject(true);return;}
  if(editProject&&!checked('build-copy')&&[...state.jobs.values()].some(j=>active(j)&&j.project_id===editProject)){
    notify('这个项目正在生成，可在「生成任务」中查看进度或取消。');el('results-tab').click();return;
  }
  const navVersion=openSequence,recipeVersion=previewCounter,changeStamp=edits;
  const source=map()?.constructionSnapshot(),route=state.preview?.map;
  button.disabled=true;feedback('build-message','正在加入生成队列…');
  try{
    const value=await mapRequest();
    if(state.draft&&value.project_id===state.draft){
      const {project_id,revision_token,...recipe}=value;
      if(JSON.stringify(recipe).length<31000)await post('/api/projects/drafts',{id:project_id,name:value.name,request:recipe},AbortSignal.timeout(5000));
      else notify('轨迹较大，生成完成后再保存完整项目。');
    }
    const visual={request:value,route,map:source};
    const data=await post('/api/jobs',value);
    if(!data.id)throw new Error('本机服务未返回任务编号。');
    const open=navVersion===openSequence&&recipeVersion===previewCounter;
    if(open){lastMapBuild=data.id;if(state.draft&&JSON.stringify(value).length<31000&&changeStamp===edits)dirty=false;data.changeStamp=changeStamp;}
    feedback('build-message','');addJob({...data,request:value,visual},value.name,open);
  }catch(error){feedback('build-message',error.message,true);}finally{button.disabled=false;}
}
function identifyProject(name){
  el('project-name').value=name;
  el('working-title').textContent=name||'未命名项目';
  el('working-title').title=name;
}
let nameOnly=false,dirty=false,session=0,edits=0;
function touch(){dirty=true;edits++;}
function newProject(keep=false){
  nameOnly=keep;
  el('new-hint').textContent=keep?'保留当前地图和参数，保存为新项目。':dirty?'将切换到新项目。当前未保存的改动会丢失，可先取消并保存草稿。':'创建后会保存在「我的项目」中。';
  el('new-error').textContent='';el('new-name').value='';
  el('new-dialog').showModal();el('new-name').focus();
}
async function createProject(event){
  event.preventDefault();
  const name=el('new-name').value.trim();
  if(!name){el('new-error').textContent='请先给项目起个名字。';return;}
  el('new-confirm').disabled=true;
  try{
    const recipe=nameOnly?await mapRequest(true,true):{mode:'route',terrain:true,settings:{vegetation:true,terrain_grade:.16}};
    const data=await post('/api/projects/drafts',{name,request:{...recipe,name}});
    el('new-dialog').close();
    reuseProject(data,true);
    el('project-search').value='';
  }catch(error){el('new-error').textContent=error.message;}
  finally{el('new-confirm').disabled=false;}
}
function editControls(){
  el('copy-row').hidden=true;el('build-btn').querySelector('span').textContent=editProject&&!state.draft&&!checked('build-copy')?'更新项目':state.mode==='terrain'?'生成地形':'生成赛道';
  syncAgentLink();
}
function syncAgentLink(){
  const j=current(),id=state.view==='map'?editProject:state.view==='results'&&j?.status==='ready'?(j.project_id||j.id):null;
  el('agent-page').href=id?'/agent.html?project='+encodeURIComponent(id):'/agent.html';
}
function draftControls(){el('save-draft').textContent=state.draft?'保存草稿':editProject?'另存草稿':'保存草稿';el('save-draft-as').hidden=!state.draft;}
async function saveDraft(copy=false) {
  if(!el('project-name').value.trim()||copy||(!state.draft&&editProject)){newProject(true);return;}
  const saving=session;
  el('save-draft').disabled=true;el('save-draft-as').disabled=true;
  try {
    const value=await mapRequest(true,true),payload={name:value.name,request:value};if(state.draft&&!copy)payload.id=state.draft;
    const data=await post('/api/projects/drafts',payload);if(saving!==session)return;dirty=false;state.draft=data.id || data.project?.id || state.draft;
    editProject=state.draft;editToken=data.revision_token || state.draft;el('build-copy').checked=false;editControls();draftControls();feedback('build-message','草稿已保存，可从「我的项目」继续编辑。');
  }catch(error){feedback('build-message',error.message,true);}finally{el('save-draft').disabled=false;el('save-draft-as').disabled=false;}
}
function reuseProject(project,created=false){
  if(!created&&dirty&&!confirm('切换项目会丢失未保存的编辑。继续打开吗？'))return;
  ++session;dirty=false;
  state.project=null;
  ++searchCounter;clearResults();
  el('map-query').value='';
  const r=project.request;if(!r||!['route','roundtrip','area','terrain'].includes(r.mode))return;
  if(el('controls-panel').classList.contains('folded'))el('fold-panel').click();
  el('stage-map').click();
  const draft=project.status==='draft';lastMapBuild=null;state.draft=draft?project.id:null;editProject=draft?project.id:(project.project_id || project.id);editToken=project.revision_token || (project.status==='ready'?project.id:null);el('build-copy').checked=false;draftControls();
  showView('map');identifyProject(project.name || r.name || '');
  el('roundtrip').checked=r.mode==='roundtrip';state.terrain=r.terrain!==false;
  el('include-paths').checked=r.road_scope==='all';
  el('vegetation').checked=!!r.settings?.vegetation;el('guardrails').checked=!!r.settings?.guardrails;
  el('bridge-assets').checked=r.settings?.bridge_assets!==false;
  el('way-widths').value=Object.entries(r.settings?.width_overrides||{}).map(r=>r.join(', ')).join('\n');
  el('roadside-kit').checked=!!r.settings?.roadside_kit;
  el('fit-survey').checked=!!r.settings?.fit_survey;
  el('terrain-grade').value=Math.round((r.settings?.terrain_grade??.26)*100);
  el('terrain-grade').dispatchEvent(new Event('input'));
  el('road-width').value=r.settings?.road_width ?? '';controls.restore(r.settings);layoutPoints.restore(r.settings);
  for(const key of ['smoothing','side_blend','scene_padding','network_padding'])el(key.replace('_','-')).value=(key.endsWith('padding')?r:r.settings)?.[key] ?? '';
  el('max-grade').value=Number.isFinite(r.settings?.max_grade)?Number((r.settings.max_grade*100).toFixed(6)):'';
  el('road-environment').value=r.settings?.road_environment || 'auto';
  el('road-markings').value=r.settings?.road_markings || 'auto';
  el('scenery-assets').value=r.settings?.scenery_assets==='bundled'?'bundled':'auto';
  selectAssetTrack(r.settings?.asset_track || '');
  district.restore(r.settings||{});
  el('width-compensation').value=r.settings?.width_compensation ?? '';
  el('mountain-bias').value=r.settings?.mountain_bias??0;
  roadSection.restore(r.settings);
  const formats=r.formats || project.files?.map(f=>f.format) || [];
  el('export-dae').checked=formats.includes('dae');
  el('export-obj').checked=formats.includes('obj');el('export-fbx').checked=formats.includes('fbx');
  pointValue('a',r.route_mode!=='manual'&&Array.isArray(r.start)?{pos:r.start}:null);pointValue('b',r.route_mode!=='manual'&&Array.isArray(r.end)?{pos:r.end}:null);
  if(typeof r.start==='string')el('input-a').value=r.start;if(typeof r.end==='string')el('input-b').value=r.end;
  navigation.restore(r.route_mode==='manual'?[]:r.waypoints);routeKey=null;restoredChoice=Number.isInteger(r.route_choice)?r.route_choice:0;
  document.querySelector('[data-pane=route-pane]').click();
  drawing.restore(r);switchMode(r.mode==='roundtrip'?'route':r.mode);map()?.fit(false);
  el('road-profile').dispatchEvent(new Event('change',{bubbles:true}));
  document.dispatchEvent(new Event('sync-sliders'));
  feedback('build-message',created?'':draft?'正在编辑草稿「'+project.name+'」。':'已载入项目的地图范围和生成设置。');
}
function showView(view) {
  ++openSequence;state.view=view;
  syncAgentLink();
  const highlight=view==='construction'?'results':view==='results'&&state.project?'projects':view;
  for(const id of ['map','results','projects','construction'])el(id+'-view').hidden=id!==view;
  document.querySelector('.inspector').hidden=view!=='map';
  el('fold-panel').hidden=view!=='map';
  for(const id of ['map','results','projects']) {
    const tab=el(id+'-tab');tab.classList.toggle('active',id===highlight);
    if(id===highlight)tab.setAttribute('aria-current','page');else tab.removeAttribute('aria-current');
  }
  if(view!=='construction')construction?.hide();
  if(view!=='results'){stopViewer();outputJob=null;}
  if(view==='results')library.checkOnOpen();
  queue?.paint();
  if(view==='map')requestAnimationFrame(()=>map()?.resize());
  if(view==='projects')library.refresh();
  if(view==='results'&&!state.project)queue?.refresh();
}
async function openProject(id,edit=false){
  const seq=++openSequence,data=await request('/api/projects/'+encodeURIComponent(id));if(seq!==openSequence)return;
  if(data.status==='draft'||(edit&&['route','area','terrain','roundtrip'].includes(data.request?.mode))){reuseProject(data);return;}
  state.project=data;showView('results');
}
function addJob(data,name,open=true){queue.add(data,name,open);}
function rememberReady(job){
  if(editProject===(job.project_id||job.id))editToken=job.id;
  if(lastMapBuild===job.id||state.draft===job.project_id&&job.status==='ready'){
    editProject=job.project_id||job.id;editToken=job.id;lastMapBuild=null;
    if(job.changeStamp===edits)dirty=false;
    if(state.draft===editProject){state.draft=null;draftControls();}
    el('build-copy').checked=false;editControls();
  }
  if(state.view==='projects')library.refresh();
}
function stopViewer() {
  if(viewerKey===null)return;
  ++viewerVersion;viewerAbort?.abort();viewerAbort=null;viewer?.dispose();viewer=null;viewerKey=null;el('reset-view').hidden=true;
}
async function loadViewer(job) {
  const key=job.preview_url || job.id;
  if(viewerKey===key)return;
  stopViewer();viewerKey=key;const version=++viewerVersion;
  const abort=new AbortController();viewerAbort=abort;
  const old=el('preview-canvas'),canvas=old.cloneNode(false);old.replaceWith(canvas);
  el('viewer-message').textContent='正在载入三维网格…';
  try{
    const {showPreview}=await import('./viewer.js');
    if(version!==viewerVersion)return;
    const next=await showPreview(canvas,job.preview_url || '/api/jobs/'+encodeURIComponent(job.id)+'/preview',abort.signal);
    if(version!==viewerVersion){next.dispose();return;}
    viewer=next;el('viewer-message').textContent='';el('reset-view').hidden=false;
  }catch(error){if(version===viewerVersion)el('viewer-message').textContent='三维预览暂时无法打开。'+error.message;}
}
const formatNames={dae:'BeamNG · DAE 场景白模',minimap:'赛道小地图',poster:'CM 赛道封面',ac:'AC 赛道安装包',project:'独立项目',obj:'OBJ 模型',obj_bundle:'OBJ 模型与材质',metadata:'数据来源记录',fbx:'FBX 模型',mtl:'OBJ 材质',attribution:'来源与署名',sources:'数据来源记录'};
function safeURL(path) {
  if(!path)return null;
  const url=new URL(path,location.href);return url.origin===location.origin?url.href:null;
}
function renderFiles(job) {
  const main=el('files'),extra=el('extra-files');main.replaceChildren();extra.replaceChildren();
  const list=[...(job.files || [])].sort((a,b)=>['project','ac'].indexOf(b.format)-['project','ac'].indexOf(a.format));
  for(const file of list) {
    if(file.format==='minimap'||file.format==='poster')continue;
    if(file.format==='obj'&&list.some(f=>f.format==='obj_bundle'))continue;
    const url=safeURL(file.url);if(!url)continue;
    const primary=['project','ac','dae'].includes(file.format);
    const link=document.createElement('a');link.className='file-link';link.href=url;link.download=file.name || '';link.title=file.name;
    const info=document.createElement('span'),name=document.createElement('b'),desc=document.createElement('small');
    name.textContent=formatNames[file.format] || file.name;
    const purpose=file.format==='project'?'可在工作台重新打开':file.format==='ac'?'可拖入 Content Manager 安装':'';
    desc.textContent=[purpose,Number.isFinite(file.size)?bytes(file.size):''].filter(Boolean).join(' · ');
    info.append(name,desc);link.append(icon('file'),info,icon('download'));(primary?main:extra).append(link);
  }
  el('technical-files').hidden=!extra.children.length;
}
function renderImages(job){
  for(const id of ['minimap','poster']){
    const file=job.files?.find(f=>f.format===id),url=safeURL(file?.url);
    el(id+'-panel').hidden=job.status!=='ready'||!url;
    const image=el('result-'+id);
    if(!url){image.removeAttribute('src');continue;}
    if(image.src!==url){
      if(id==='poster'){
        delete image.dataset.palette;
        image.onload=()=>{
          const canvas=document.createElement('canvas');canvas.width=canvas.height=1;
          const ctx=canvas.getContext('2d');ctx.drawImage(image,2,2,1,1,0,0,1,1);
          const [r,g,b]=ctx.getImageData(0,0,1,1).data;
          image.dataset.palette=Math.max(Math.abs(r-24),Math.abs(g-188),Math.abs(b-169))<6?'sway':'legacy';
        };
      }
      image.src=url;
    }
    const link=el('download-'+id);link.href=url;link.download=file.name||id+'.png';
  }
  const mode=job.request?.mode;
  el('minimap-caption').textContent=mode==='area'?(job.request?.route_mode==='manual'?'区域完整路网 · 指定走线见封面':'选区内的完整道路网络'):mode==='terrain'?'所选地形范围':'沿实际道路生成的路线';
}
function renderProfile(job) {
  drawElevation(job,el);
}
function renderJob() {
  const job=current();el('empty-results').hidden=Boolean(job);el('result-detail').hidden=!job;
  syncAgentLink();
  el('result-page-title').textContent=state.project?'项目成品':'生成任务';
  el('task-tools').hidden=!!state.project||!state.jobs.size;el('back-to-projects').hidden=!state.project;
  if(!job){outputJob=null;stopViewer();return;}
  el('job-name').textContent=job.name;
  el('job-indicator').className=job.status;
  el('job-stage').textContent=job.connectionError || job.error || job.stage || statusNames[job.status] || job.status;
  const ready=job.status==='ready'&&!!state.project;
  el('result-output').hidden=!ready;el('result-status').hidden=!!ready;
  if(!ready){outputJob=null;stopViewer();queue.paintSelected(job);return;}
  if(outputJob===job)return;
  outputJob=job;el('open-folder').hidden=false;library.paintAC();
  if(job.preview_error||job.has_preview===false){stopViewer();el('viewer-message').textContent=job.preview_error || '此项目没有保存三维预览，可下载已有文件。';}
  else loadViewer(job);
  const stats=job.scene || {},parts=[];
  if(Number.isFinite(stats.road_sections))parts.push('道路段 '+stats.road_sections.toLocaleString());
  if(Number.isFinite(stats.mesh_faces))parts.push('三角面 '+stats.mesh_faces.toLocaleString());
  if(stats.route_lengths_m?.length)parts.push('路线 '+stats.route_lengths_m.map(dist).join(' / '));
  if(stats.vegetation_count>0)parts.push('植被 '+stats.vegetation_count.toLocaleString()+' 棵');
  if(stats.guardrail_length_m>0)parts.push('护栏 '+dist(stats.guardrail_length_m));
  if(stats.bridge_assets?.spans)parts.push('桥段 '+stats.bridge_assets.spans+' · 人行桥段 '+stats.bridge_assets.footbridges+' · 桥墩 '+stats.bridge_assets.piers);
  if(stats.roadside_assets?.reflectors)parts.push('轮廓标 '+stats.roadside_assets.reflectors+' · 岩石 '+stats.roadside_assets.rocks);
  const fitting=stats.vertical_fit;
  if(fitting?.iterations)parts.push('纵断面 '+fitting.iterations+' 轮 · '+(fitting.converged?'已收敛':'达到迭代上限')+(fitting.matched_stations?' · 实测修正 '+fitting.matched_stations+' 处':''));
  el('scene-stats').textContent=parts.join('  ·  ');el('scene-stats').hidden=!parts.length;
  const report=el('width-report'),widths=stats.road_widths;
  el('width-details').hidden=true;
  report.hidden=!widths;
  if(widths){
    const sourceNames={manual_section:'分段实测校准',street_calibration:'同路实标车道校准',osm_moving_lanes:'扣除标宽的停车或骑行带',osm_width:'OSM 标注宽度',osm_lane_widths:'OSM 逐车道标宽合计',osm_estimate:'OSM 估宽',neighbor_width:'相邻同路推算',lanes:'按车道数估算',neighbor_lanes:'按同路相邻车道数估算',road_class:'按路型估算',manual:'手动指定'};
    const details=el('way-list');details.replaceChildren();
    const entries=new Set();
    for(const r of stats.width_sections||[]){
      const line=[r.name||r.highway,'ID '+r.osm_way_id,Number(r.width_m).toFixed(2)+' 米',sourceNames[r.width_source]||'未知',r.paved_margin_m?'含单侧 '+r.paved_margin_m+' m 铺装边带':'',r.clearance_trim_m?'相邻弯道让宽 '+r.clearance_trim_m+' 米':''].filter(Boolean).join(' · ');
      entries.add(line);
    }
    const printRows=()=>{if(!el('width-details').open || details.childElementCount)return;
      const fragment=document.createDocumentFragment();
      for(const line of entries){const div=document.createElement('div');div.textContent=line;fragment.append(div);}
      details.append(fragment);
    };
    el('width-details').hidden=!entries.size;el('width-details').ontoggle=printRows;printRows();
    const lines=Object.entries(widths.sources).map(([source,count])=>(sourceNames[source]||source)+' '+count+' 段');
    if(widths.compensated_sections){
      const factors=widths.factors.map(v=>Number(v.toFixed(3)));
      const range=factors.length>1?'–'+factors.at(-1):'';
      lines.push(widths.compensated_sections+' 段已加宽 ×'+factors[0]+range);
    }
    if(widths.trimmed)lines.unshift(widths.trimmed+' 段靠得太近，已局部收窄');
    if(widths.tight_zones)lines.unshift('仍有相邻路段可能重叠，请检查发卡弯和地图标宽');
    if(widths.minimum_applied_sections)lines.push(widths.minimum_applied_sections+' 段采用最小通行宽度');
    if(stats.driving_width_range_m?.length===2)lines.unshift('成品路宽 '+stats.driving_width_range_m.map(m=>Number(m.toFixed(2))).join('–')+' 米');
    report.textContent=lines.join(' · ');
  }
  renderAssetSources(stats);
  renderFiles(job);renderProfile(job);renderImages(job);
}
function renderAssetSources(stats) {
  const box=el('scenery-report'),list=el('scenery-source-list'),summary=stats.asset_sources;
  list.replaceChildren();box.hidden=true;
  if(!summary)return;
  const name=value=>typeof value==='string'&&!/[a-f\d]{32,}/i.test(value)?value:'';
  function row(label,value) {
    const term=document.createElement('dt'),detail=document.createElement('dd');
    term.textContent=label;detail.textContent=value;list.append(term,detail);
  }
  function bundled(source) {
    return source.reason&&source.reason!=='使用内置素材'?'内置素材（'+source.reason+'）':'内置可分发素材';
  }
  const dz=stats.districts;
  if(dz){
    row('区块生成',dz.buildings+' 栋建筑 · '+Math.round(dz.water_m2).toLocaleString()+' m² 水面'+(dz.limited?' · 达到本次模型预算':''));
    row('地图依据',(dz.mapped_buildings||0)+' 栋按轮廓 · '+dz.osm_zones+' 个用地范围 · '+dz.osm_water+' 个水体要素 · '+dz.zones+' 个手绘区块');
    if(dz.missing_nodes)row('缺少坐标',dz.missing_nodes+' 项未参与生成');
  }
  if(stats.deck_audit?.length){
    const worst=stats.deck_audit.reduce((a,b)=>a.max_deg>b.max_deg?a:b),spot=worst.spots?.[0];
    row('路面检查','相邻面最大折角 '+worst.max_deg+'° · 超过 8° 的边 '+stats.deck_audit.reduce((a,b)=>a+b.over_8,0)+' 条');
    if(spot&&worst.over_8)row('建议复查','第 '+worst.layer+' 层 · '+spot.lat+', '+spot.lon);
  }
  const photoCredit=name(stats.surface_materials?.road?.source).split(/\s+—\s+|\s+https?:\/\//)[0];
  if(summary.mode==='bundled'&&!summary.road&&!summary.roads){
    row('素材包',bundled(summary));
    if(photoCredit&&stats.road_sections)row('路面摄影',photoCredit);
  }
  else{
    const road=summary.road||summary.roads,trees=summary.trees;
    if(road&&stats.road_sections!==0){
      const material=name(road.material)||name(road.node)||name(road.label);
      row('路面',road.mode==='bundled'?[photoCredit,bundled(road)].filter(Boolean).join(' · '):[name(road.track||road.track_id),material].filter(Boolean).join(' · ')||'本机 AC 赛道');
    }
    if(trees){
      const models=Array.isArray(trees.models)?trees.models.map(model=>model.kind&&model.height_m?model.kind+' '+model.height_m+' m':name(model?.name)).filter(Boolean):[];
      const examples=models.slice(0,2).join('、')+(models.length>2?' 等 '+models.length+' 个样本':'');
      row('树木',trees.mode==='bundled'?bundled(trees):[name(trees.track||trees.track_id),examples||name(trees.label)].filter(Boolean).join(' · ')||'本机 AC 赛道');
    }
  }
  box.hidden=!list.childElementCount;
}
async function importFile(file) {
  if(!file)return;
  if(dirty&&/\.(osm|hgt)$/i.test(file.name)&&!confirm('更换地图数据会清空正在编辑的选线，是否继续？')){el('import-file').value='';return;}
  const navVersion=openSequence;
  el('import-btn').disabled=true;notify('正在导入 '+file.name+'…');
  try{
    const data=await request('/api/import?name='+encodeURIComponent(file.name),{method:'POST',headers:{'Content-Type':'application/octet-stream'},body:file});
    if(data.id)addJob(data,file.name,navVersion===openSequence);
    else if(data.config){
      el('way-widths').value='';identifyProject(file.name.replace(/\.[^.]+$/,''));editProject=null;lastMapBuild=null;state.draft=null;draftControls();
      state.config=data.config;clearResults();
      for(const k of ['a','b'])pointValue(k,null);
      district.restore({});drawing.restore({});navigation.restore();layoutPoints.restore();routeKey=null;restoredChoice=null;
      if(navVersion===openSequence)showView('map');
      map().resetSource(data.config);map().loadOverlay(await request('/api/map-overlay'));switchMode(state.mode);notify('已加载 '+file.name);
    }else throw new Error('服务未返回导入结果。');
  }catch(error){notify(error.message);}finally{el('import-btn').disabled=false;el('import-file').value='';}
}
function selectAssetTrack(value) {
  const field=el('asset-track');
  const previous=field.querySelector('option[data-saved]');
  if(previous&&previous.value!==value)previous.remove();
  if(value&&![...field.options].some(option=>option.value===value)){
    const option=new Option(value+(field.dataset.indexed?'（本机未找到）':'（本机待确认）'),value);
    option.dataset.saved='true';field.add(option);
  }
  field.value=value;
}
function setupAssetTrackChoices() {
  const field=el('asset-track'),hint=el('asset-track-hint');
  let requested=false,generation=0;
  async function load() {
    if(requested)return;
    requested=true;
    const current=generation;
    try{
      const {tracks}=await request('/api/ac/asset-tracks');
      if(current!==generation)return;
      const value=field.value;
      field.replaceChildren(new Option('自动选择',''),...tracks.map(name=>new Option(name,name)));
      field.dataset.indexed='true';
      selectAssetTrack(value);
      hint.hidden=tracks.length>0;
      hint.textContent=hint.hidden?'':'未发现本机素材赛道，可在项目页配置 AC 游戏目录。';
    }catch{
      if(current!==generation)return;
      requested=false;hint.hidden=false;hint.textContent='暂时无法读取本机赛道目录，仍可使用自动选择。';
    }
  }
  const observer=new IntersectionObserver(entries=>{if(entries.some(entry=>entry.isIntersecting))load();});
  observer.observe(field);
  field.addEventListener('focus',load);
  el('ac-dialog').addEventListener('close',()=>{generation++;requested=false;if(field.getClientRects().length)load();});
}
function insertVia(pos,name=null){if(drawing.manual())drawing.insertVia(pos);else navigation.add(pos,name,true);}
function setupUI() {
  district=districtUI({el,map,setTool,touch,request,notify});
  setupAssetTrackChoices();
  controls=mapSettings();renderIcons();
  setupInspector();
  setupStudio(()=>map()?.resize());
  setupSliders();
  el('new-project').onclick=el('start-another').onclick=()=>newProject();
  el('new-close').onclick=()=>el('new-dialog').close();
  el('new-form').onsubmit=createProject;
  el('open-local').onclick=()=>{
    const input=document.createElement('input');input.type='file';input.accept='.twproj';
    input.onchange=()=>importFile(input.files[0]);input.click();
  };
  el('switch-project').onclick=()=>showView('projects');
  el('open-finished').onclick=()=>{const j=current();if(j)openProject(j.project_id||j.id).catch(e=>notify(e.message));};
  document.addEventListener('input',e=>{if(e.isTrusted&&e.target.closest('#controls-panel'))touch();});
  document.addEventListener('click',e=>{
    if(e.isTrusted&&state.view==='map'&&e.target.closest('#map-view .leaflet-container,[data-bias],#mountain-preset,button[data-mode],#sample-route,#sample-area,#clear-points,#precision-stops,#width-auto'))touch();
  },true);
  snapshots=snapshotCache({capture:()=>map()?.collectBasemap(),post,report:message=>{el('snapshot-status').textContent=message;}});
  navigation=navigationEditor({state,map,setTool,pointValue,planRoute,notify});
  layoutPoints=layoutPointEditor({state,map,setTool});
  roadSection=roadSectionEditor();
  drawing=drawingEditor({state,map,setTool,refreshMode:switchMode,planRoute,feedback,notify,navigation});
  controls.loadMaterials(request).catch(error=>feedback('material-status','材质预览加载失败。'+error.message,true));
  preferences=studioPreferences({request,post,readRecipe:async()=>{if(state.view==='results'){const p=current();if(!p?.request)return null;return {...structuredClone(p.request),name:p.name,project_id:p.project_id || p.id,revision_token:p.revision_token || p.id};}const value=await mapRequest(true);if(editProject&&!checked('build-copy')){value.project_id=editProject;if(editToken)value.revision_token=editToken;}return value;},getProjectId:()=>state.view==='map'?editProject:state.view==='results'?(current()?.project_id || current()?.id):null,getProjectName:()=>state.view==='results'?current()?.name:state.view==='map'&&editProject?jobTitle():'',submitRecipe:async recipe=>{const job=await post('/api/jobs',recipe);addJob({...job,request:recipe},job.name || recipe.name || '自定义项目');},onAIJob:job=>addJob(job,job.name || 'AI 修改'),refreshLibrary:()=>{if(state.view==='projects')library.refresh();},notify});
  preferences.init();
  construction=constructionDisplay();
  library=projectLibrary({request,post,open:openProject,reuse:reuseProject,current,notify,
    changed:p=>{
      queue.projectChanged(p);
      if(editProject===p.id){
        if(p.removed){editProject=null;editToken=null;state.draft=null;lastMapBuild=null;identifyProject('');draftControls();editControls();}
        else if(p.name)identifyProject(p.name);
      }
      outputJob=null;queue.paint();
    },
    addVersion:(id,name)=>addJob({id,status:'queued'},name)});
  queue=buildQueue({state,request,post,active,statusNames,showView,renderJob,construction,onReady:rememberReady,notify});
  const resume=()=>{if(!el('project-name').value){newProject();return;}showView('map');};
  el('map-tab').onclick=resume;
  el('results-tab').onclick=el('construction-tasks').onclick=()=>{state.project=null;showView('results');};
  el('projects-tab').onclick=el('back-to-projects').onclick=()=>showView('projects');el('back-to-map').onclick=el('minimize-construction').onclick=()=>el('project-name').value?resume():showView('projects');
  document.addEventListener('keydown',e=>{if(e.key==='Escape'&&state.view==='construction'&&!document.querySelector('dialog[open]'))el('minimize-construction').click();});
  for(const btn of document.querySelectorAll('button[data-mode]'))btn.onclick=()=>{if(state.view!=='map')showView('map');switchMode(btn.dataset.mode);};
  for(const k of ['a','b']){
    el('pick-'+k).onclick=()=>{showView('map');setTool(k);clearResults();};
    el('form-'+k).onsubmit=e=>{e.preventDefault();search(k);};
    el('input-'+k).onfocus=()=>{setTool(k);};
    el('input-'+k).oninput=()=>{clearResults();if(state.points[k]){state.points[k]=null;map()?.endpoint(k,null);planRoute();}};
  }
  el('map-search-form').onsubmit=e=>{e.preventDefault();search('map');};
  el('map-query').oninput=clearResults;
  el('roundtrip').onchange=()=>{el('map-mode').textContent=modeNames[checked('roundtrip')?'roundtrip':'route'];planRoute();};
  el('include-terrain').onchange=e=>{state.terrain=e.target.checked;controls.updateVisibility();paintCoverage();};
  for(const id of ['terrain-coverage','corridor-radius','corridor-threshold'])el(id).oninput=paintCoverage;
  el('build-copy').onchange=editControls;
  el('clear-points').onclick=()=>{clearResults();pointValue('a',null);pointValue('b',null);navigation.restore();navigation.paint();setTool('a');planRoute();feedback('build-message','');el('input-a').focus();};
  el('swap-points').onclick=()=>{const {a,b}=state.points;pointValue('a',b);pointValue('b',a);navigation.reverse();setTool(!b?'a':!a?'b':'pan');planRoute();};
  el('sample-route').onclick=()=>{
    navigation.restore();navigation.paint();
    pointValue('a',{name:'莲馨家园总站',pos:[22.5682958,114.1773556]});pointValue('b',{name:null,pos:[22.5650853,114.1709102]});
    clearResults();setTool('pan');showView('map');map()?.fit();planRoute();feedback('build-message','');
  };
  el('sample-area').onclick=()=>{showView('map');updateBounds([22.568,114.188,22.5735,114.192],true);};
  el('draw-bounds').onclick=()=>{showView('map');setTool('draw');};
  el('bounds-form').onsubmit=e=>{e.preventDefault();try{updateBounds(['s','w','n','e'].map(k=>el('bound-'+k).valueAsNumber),true);}catch(error){feedback('build-message',error.message,true);}};
  el('retry-route').onclick=planRoute;
  el('stop-route').onclick=()=>{++previewCounter;routeController?.abort();cancelIssuedPreview();clearInterval(routeTimer);el('stop-route').hidden=true;el('retry-route').hidden=false;feedback('route-feedback','已停止路线预览，地图选点已保留。');};
  el('pan-tool').onclick=()=>setTool('pan');el('select-tool').onclick=()=>state.mode==='route'&&!drawing.manual()?setTool(state.activePoint):drawing.pick();
  el('build-btn').onclick=build;el('save-draft').onclick=()=>saveDraft();el('save-draft-as').onclick=()=>saveDraft(true);
  el('reset-view').onclick=()=>viewer?.reset();
  el('open-folder').onclick=async()=>{const j=current();if(!j)return;try{await post((state.project||j.persisted?'/api/projects/':'/api/jobs/')+encodeURIComponent(j.id)+'/open-folder',{});}catch(error){notify(error.message);}};
  el('import-btn').onclick=()=>el('import-file').click();el('import-file').onchange=e=>importFile(e.target.files[0]);
  document.addEventListener('keydown',e=>{if(e.key==='Escape'&&state.view==='map'&&!document.querySelector('dialog[open]')){clearResults();el('layer-panel').hidden=true;el('layers-toggle').setAttribute('aria-expanded','false');map()?.cancelDrawing();setTool('pan');}});
  document.addEventListener('pointerdown',e=>{if(!e.target.closest('.map-search-wrap,.point-form,.search-results'))clearResults();if(!e.target.closest('#layer-panel,#layers-toggle')){el('layer-panel').hidden=true;el('layers-toggle').setAttribute('aria-expanded','false');}});
}
async function init() {
  setupUI();
  if(!new URLSearchParams(location.search).has('job'))showView('projects');
  try{
    const config=await request('/api/config');state.config=config;
    if(!globalThis.L)throw new Error('本地地图组件未载入。');
    state.map=createMap(config,{zone:p=>district.add(p),mapChanged:snapshots.invalidate,point:setPoint,bounds:updateBounds,addVertex:drawing.addVertex,vertex:drawing.moveVertex,finishPolygon:drawing.finishPolygon,addManual:drawing.addManual,moveManual:drawing.moveManual,selectManual:drawing.selectManual,via:navigation.add,moveVia:navigation.move,alternative:chooseRoute,layoutPoint:layoutPoints.set,insertVia,canInsertVia:()=>state.mode==='route'||drawing.manual()});
    district.paint();switchMode('route');el('service-dot').className='ready';el('service-state').textContent='本机服务';
    const initial=new URLSearchParams(location.search).get('job');
    if(initial)queue.openInitial(initial);else queue.refresh();
    try{map().loadOverlay(await request('/api/map-overlay'));}catch(error){notify('道路叠加未载入。'+error.message);}
  }catch(error){el('service-dot').className='failed';el('service-state').textContent='服务异常';feedback('build-message',error.message,true);}
}
init();
