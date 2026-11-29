import {icon,renderIcons} from './icons.js';
import {createMap} from './map.js';

const el = id => document.getElementById(id);
const modeNames = {route:'A/B 路线',roundtrip:'往返路线',area:'区域路网',terrain:'纯地形'};
const pointName = {a:'起点 A',b:'终点 B'};
const state = {mode:'route',tool:'a',activePoint:'a',points:{a:null,b:null},bounds:null,preview:null,
  jobs:new Map(),job:null,view:'map',config:null,map:null,terrain:true};
let previewCounter=0,routeController,searchCounter=0,pollTimer,viewer,viewerKey=null,viewerVersion=0,toastTimer;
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
  if(!res.ok) {const error=new Error(data.error || data.message || '请求失败（HTTP '+res.status+'）');error.status=res.status;throw error;}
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
  state.tool=tool;
  if(tool==='a'||tool==='b') state.activePoint=tool;
  map()?.configure(state.mode,tool);
  for(const k of ['a','b']) {
    el('pick-'+k).classList.toggle('armed',tool===k);
    el('pick-'+k).setAttribute('aria-pressed',String(tool===k));
  }
  const message=tool==='pan' ? (state.mode==='route'?'拖动平移地图 · 拖动 A/B 标记可调整位置':state.bounds?'拖动角点调整范围 · 可重新框选':'拖动平移地图 · 点击框选工具选定范围')
    : tool==='draw'?'按住并拖动鼠标，框选生成范围':'单击地图设置'+pointName[tool]+' · 拖动地图可平移';
  el('instruction-text').textContent=message;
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
async function planRoute() {
  const version=++previewCounter;
  routeController?.abort();routeController=new AbortController();
  state.preview=null;map()?.route(null);el('retry-route').hidden=true;
  const {a,b}=state.points;
  if(state.mode!=='route'||!a||!b){feedback('route-feedback','');return;}
  feedback('route-feedback','正在沿道路计算路线…');
  try {
    const data=await post('/api/route',{start:a.pos,end:b.pos,roundtrip:checked('roundtrip')},routeController.signal);
    if(version!==previewCounter)return;
    state.preview=data;map()?.route(data.map);
    const lengths=data.lengths_m || [];
    feedback('route-feedback',lengths.length?lengths.map((n,i)=>(i?'返程 ':'去程 ')+dist(n)).join('  ·  '):'道路路线已就绪');
  } catch(error) {
    if(version!==previewCounter||error.name==='AbortError')return;
    el('retry-route').hidden=false;feedback('route-feedback',error.message,true);
  }
}
function updateBounds(values,fit=false) {
  if(!values || values.some(n=>!Number.isFinite(n)) || values[0]>=values[2] || values[1]>=values[3]) throw new Error('南边界须小于北边界，西边界须小于东边界。');
  state.bounds=values.slice();map()?.setBounds(values);
  ['s','w','n','e'].forEach((key,i)=>el('bound-'+key).value=values[i].toFixed(6));
  const [s,w,n,e]=values,lat=(s+n)/2,lon=(w+e)/2;
  const width=map().distance([lat,w],[lat,e]),height=map().distance([s,lon],[n,lon]);
  el('bounds-summary').textContent=dist(width)+' × '+dist(height)+'  ·  '+(width*height/1000000).toFixed(2)+' km²';
  el('draw-bounds').querySelector('span').textContent='重新框选范围';setTool('pan');
  if(fit)map().fit();feedback('build-message','');
}
function switchMode(value) {
  state.mode=value;clearResults();map()?.cancelDrawing();
  for(const btn of document.querySelectorAll('[data-mode]')) {
    const active=btn.dataset.mode===value;btn.classList.toggle('active',active);btn.setAttribute('aria-pressed',String(active));
  }
  const route=value==='route',terrain=value==='terrain';
  el('route-fields').hidden=!route;el('area-fields').hidden=route;el('paths-row').hidden=value!=='area';
  el('include-terrain').disabled=terrain;el('include-terrain').checked=terrain||state.terrain;
  el('guardrails-row').hidden=terrain;el('guardrails').disabled=terrain;
  for(const node of document.querySelectorAll('.road-param'))node.hidden=terrain;
  el('map-mode').textContent=modeNames[route&&checked('roundtrip')?'roundtrip':value];
  el('format-hint').textContent=terrain?'OBJ · FBX · TWPROJ':'AC ZIP · OBJ · FBX · TWPROJ';
  el('build-btn').querySelector('span').textContent=terrain?'生成地形':'生成赛道';
  setTool(route?(state.points.a?(state.points.b?'pan':'b'):'a'):(state.bounds?'pan':'draw'));
  for(const k of ['a','b'])map()?.endpoint(k,state.points[k]?.pos);
  map()?.setBounds(state.bounds);planRoute();feedback('build-message','');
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
  if(target!=='map') {setPoint(target,pos,item.name);map().focus(pos);return;}
  map().found(pos);
  const container=el('map-search-results');note(container,(item.name || '已定位')+'  ·  '+coord(pos));
  const actions=document.createElement('div');actions.className='search-assign';
  if(state.mode==='route')for(const k of ['a','b']) {
    const btn=document.createElement('button');btn.textContent='设为'+pointName[k];btn.onclick=()=>setPoint(k,pos,item.name);actions.append(btn);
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
  const values={vegetation:checked('vegetation'),guardrails:state.mode!=='terrain' && checked('guardrails')};
  for(const [input,key] of [['road-width','road_width'],['road-spacing','road_spacing'],['terrain-spacing','terrain_spacing']]) {
    if(state.mode==='terrain'&&input.startsWith('road'))continue;
    if(!checked('include-terrain')&&input==='terrain-spacing')continue;
    const field=el(input);
    if(!field.validity.valid){el('advanced').open=true;field.reportValidity();throw new Error('请检查构建参数。');}
    if(field.value!=='')values[key]=Number(field.value);
  }
  return values;
}
function jobTitle() {
  return el('project-name').value.trim() || modeNames[state.mode==='route'&&checked('roundtrip')?'roundtrip':state.mode]+'模型';
}
async function build() {
  try {
    if(!map())throw new Error('地图服务尚未就绪。');
    const value={mode:state.mode,name:jobTitle(),terrain:checked('include-terrain'),road_scope:state.mode==='area'&&checked('include-paths')?'all':'motor',settings:settings()};
    if(state.mode==='route') {
      for(const k of ['a','b']) {
        const point=state.points[k],text=el('input-'+k).value.trim();
        if(!point || text!==(point.name || coord(point.pos))) {
          const coordinates=parseCoord(text);
          if(coordinates)pointValue(k,{pos:coordinates,name:null});
          else {
            setTool(k);
            if(text) {await search(k);throw new Error('请从搜索结果中选择'+pointName[k]+'。');}
            throw new Error('请在地图上选取'+pointName[k]+'，也可输入地名或坐标。');
          }
        }
      }
      value.start=state.points.a.pos;value.end=state.points.b.pos;
      if(checked('roundtrip'))value.mode='roundtrip';
    }else{
      if(!state.bounds){setTool('draw');throw new Error('请在地图上拖出矩形，或输入地理范围。');}
      value.bounds=state.bounds;
    }
    el('build-btn').disabled=true;feedback('build-message','正在提交构建…');
    const data=await post('/api/jobs',value);
    if(!data.id)throw new Error('本机服务未返回任务编号。');
    feedback('build-message','');addJob(data,value.name);
  }catch(error){feedback('build-message',error.message,true);}finally{el('build-btn').disabled=false;}
}
function showView(view) {
  state.view=view;const results=view==='results';
  el('map-view').hidden=results;el('results-view').hidden=!results;
  for(const id of ['map','results']) {
    const tab=el(id+'-tab');tab.classList.toggle('active',id===view);
    if(id===view)tab.setAttribute('aria-current','page');else tab.removeAttribute('aria-current');
  }
  if(results)renderJob();else {stopViewer();requestAnimationFrame(()=>map()?.resize());}
}
function addJob(data,name) {
  const job={...data,name,status:data.status || 'queued'};
  state.jobs.set(job.id,job);state.job=job.id;el('job-count').textContent=String(state.jobs.size);
  const option=document.createElement('option');option.value=job.id;option.textContent=name+' · '+job.id.slice(0,6);el('job-select').prepend(option);
  el('job-select').value=job.id;showView('results');schedulePoll(0);
}
function schedulePoll(wait) {
  clearTimeout(pollTimer);
  if(![...state.jobs.values()].some(j=>['queued','running'].includes(j.status)))return;
  pollTimer=setTimeout(poll,wait);
}
async function poll() {
  const active=[...state.jobs.values()].filter(j=>['queued','running'].includes(j.status));
  await Promise.all(active.map(async job=>{
    try{const data=await request('/api/jobs/'+encodeURIComponent(job.id));Object.assign(job,data);job.connectionError=null;}
    catch(error){if(error.status===404){job.status='error';job.error=error.message;}else job.connectionError=error.message;}
  }));
  if(state.view==='results')renderJob();
  schedulePoll(1100);
}
function stopViewer() {
  ++viewerVersion;viewer?.dispose();viewer=null;viewerKey=null;el('reset-view').hidden=true;
}
async function loadViewer(job) {
  if(viewerKey===job.id)return;
  stopViewer();viewerKey=job.id;const version=viewerVersion;
  // A pending renderer may still own the previous canvas until its fetch settles.
  const old=el('preview-canvas'),canvas=old.cloneNode(false);old.replaceWith(canvas);
  el('viewer-message').textContent='正在载入三维网格…';
  try{
    const {showPreview}=await import('./viewer.js');
    if(version!==viewerVersion)return;
    const next=await showPreview(canvas,job.preview_url || '/api/jobs/'+encodeURIComponent(job.id)+'/preview');
    if(version!==viewerVersion){next.dispose();return;}
    viewer=next;el('viewer-message').textContent='';el('reset-view').hidden=false;
  }catch(error){if(version===viewerVersion)el('viewer-message').textContent='三维预览暂时无法打开。'+error.message;}
}
const formatNames={ac:'AC 赛道安装包',project:'独立工程',obj:'OBJ 模型',fbx:'FBX 模型',mtl:'OBJ 材质',attribution:'来源与署名'};
function safeURL(path) {
  if(!path)return null;
  const url=new URL(path,location.href);return url.origin===location.origin?url.href:null;
}
function renderFiles(job) {
  const files=el('files');files.replaceChildren();
  for(const file of job.files || []) {
    const url=safeURL(file.url);if(!url)continue;
    const link=document.createElement('a');link.className='file-link';link.href=url;link.download=file.name || '';link.title=file.name;
    const info=document.createElement('span'),name=document.createElement('b'),desc=document.createElement('small');
    name.textContent=formatNames[file.format] || file.name;desc.textContent=(formatNames[file.format]?file.name+'  ·  ':'')+(Number.isFinite(file.size)?bytes(file.size):file.format || '');
    info.append(name,desc);link.append(icon('file'),info,icon('download'));files.append(link);
  }
}
function renderProfile(job) {
  const box=el('profile-panel'),data=job.profile || [];
  if(data.length<2 || !['absolute','relative'].includes(job.profile_reference)){box.hidden=true;return;}
  const samples=data.filter(p=>Array.isArray(p)&&Number.isFinite(p[0])&&Number.isFinite(p[1]));
  if(samples.length<2){box.hidden=true;return;}
  let low=Infinity,high=-Infinity;for(const p of samples){low=Math.min(low,p[1]);high=Math.max(high,p[1]);}
  const start=samples[0][0],length=samples.at(-1)[0]-start;
  if(length<=0){box.hidden=true;return;}
  const line=samples.map(p=>(1000*(p[0]-start)/length).toFixed(2)+','+(64-58*(p[1]-low)/Math.max(1,high-low)).toFixed(2)).join(' ');
  el('profile-line').setAttribute('points',line);
  el('profile-fill').setAttribute('points','0,68 '+line+' 1000,68');
  const prefix=job.profile_reference==='absolute'?'海拔':'相对起点';
  el('profile-range').textContent=prefix+' '+low.toFixed(1)+' 至 '+high.toFixed(1)+' m · '+dist(length);box.hidden=false;
}
function renderJob() {
  const job=state.jobs.get(state.job);el('empty-results').hidden=Boolean(job);el('result-detail').hidden=!job;if(!job)return;
  el('job-select').value=job.id;el('job-name').textContent=job.name;
  const ready=job.status==='ready',failed=job.status==='error';
  el('job-indicator').className=job.status;
  el('job-stage').textContent=job.connectionError || (failed?job.error:job.stage) || ({queued:'等待构建',running:'正在生成模型',ready:'构建完成',error:'构建失败'}[job.status]);
  el('open-folder').hidden=!ready;
  if(ready && job.preview_error){stopViewer();el('viewer-message').textContent='三维预览未生成。'+job.preview_error;}
  else if(ready)loadViewer(job);
  else {stopViewer();el('viewer-message').textContent=failed?'构建未完成。请查看上方错误信息。':'正在等待构建产物…';}
  const stats=job.scene || {},parts=[];
  if(Number.isFinite(stats.road_sections))parts.push('道路段 '+stats.road_sections.toLocaleString());
  if(Number.isFinite(stats.mesh_faces))parts.push('三角面 '+stats.mesh_faces.toLocaleString());
  if(stats.route_lengths_m?.length)parts.push('路线 '+stats.route_lengths_m.map(dist).join(' / '));
  if(stats.vegetation_count>0)parts.push('植被 '+stats.vegetation_count.toLocaleString()+' 棵');
  if(stats.guardrail_length_m>0)parts.push('护栏 '+dist(stats.guardrail_length_m));
  el('scene-stats').textContent=parts.join('  ·  ');el('scene-stats').hidden=!parts.length;
  renderFiles(job);renderProfile(job);
}
async function importFile(file) {
  if(!file)return;
  el('import-btn').disabled=true;notify('正在导入 '+file.name+'…');
  try{
    const data=await request('/api/import?name='+encodeURIComponent(file.name),{method:'POST',headers:{'Content-Type':'application/octet-stream'},body:file});
    if(data.id)addJob(data,file.name);
    else if(data.config){
      state.config=data.config;clearResults();
      for(const k of ['a','b'])pointValue(k,null);
      state.bounds=null;el('bounds-summary').textContent='尚未选定范围';
      ['s','w','n','e'].forEach(k=>el('bound-'+k).value='');
      el('draw-bounds').querySelector('span').textContent='在地图上框选';
      showView('map');map().resetSource(data.config);map().loadOverlay(await request('/api/map-overlay'));switchMode(state.mode);notify('已加载 '+file.name);
    }else throw new Error('服务未返回导入结果。');
  }catch(error){notify(error.message);}finally{el('import-btn').disabled=false;el('import-file').value='';}
}
function setupUI() {
  renderIcons();
  el('map-tab').onclick=()=>showView('map');el('results-tab').onclick=()=>showView('results');el('back-to-map').onclick=()=>showView('map');
  for(const btn of document.querySelectorAll('[data-mode]'))btn.onclick=()=>{if(state.view!=='map')showView('map');switchMode(btn.dataset.mode);};
  for(const k of ['a','b']){
    el('pick-'+k).onclick=()=>{showView('map');setTool(k);clearResults();};
    el('form-'+k).onsubmit=e=>{e.preventDefault();search(k);};
    el('input-'+k).onfocus=()=>{setTool(k);};
    el('input-'+k).oninput=()=>{clearResults();if(state.points[k]){state.points[k]=null;map()?.endpoint(k,null);planRoute();}};
  }
  el('map-search-form').onsubmit=e=>{e.preventDefault();search('map');};
  el('map-query').oninput=clearResults;
  el('roundtrip').onchange=()=>{el('map-mode').textContent=modeNames[checked('roundtrip')?'roundtrip':'route'];planRoute();};
  el('include-terrain').onchange=e=>state.terrain=e.target.checked;
  el('swap-points').onclick=()=>{const {a,b}=state.points;pointValue('a',b);pointValue('b',a);setTool(!b?'a':!a?'b':'pan');planRoute();};
  el('sample-route').onclick=()=>{
    pointValue('a',{name:'莲馨家园总站',pos:[22.5682958,114.1773556]});pointValue('b',{name:null,pos:[22.5650853,114.1709102]});
    clearResults();setTool('pan');showView('map');map()?.fit();planRoute();feedback('build-message','');
  };
  el('sample-area').onclick=()=>{showView('map');updateBounds([22.568,114.188,22.5735,114.192],true);};
  el('draw-bounds').onclick=()=>{showView('map');setTool('draw');};
  el('bounds-form').onsubmit=e=>{e.preventDefault();try{updateBounds(['s','w','n','e'].map(k=>el('bound-'+k).valueAsNumber),true);}catch(error){feedback('build-message',error.message,true);}};
  el('retry-route').onclick=planRoute;
  el('pan-tool').onclick=()=>setTool('pan');el('select-tool').onclick=()=>setTool(state.mode==='route'?state.activePoint:'draw');
  el('build-btn').onclick=build;
  el('job-select').onchange=e=>{state.job=e.target.value;renderJob();};
  el('reset-view').onclick=()=>viewer?.reset();
  el('open-folder').onclick=async()=>{try{await post('/api/jobs/'+encodeURIComponent(state.job)+'/open-folder',{});}catch(error){notify(error.message);}};
  el('import-btn').onclick=()=>el('import-file').click();el('import-file').onchange=e=>importFile(e.target.files[0]);
  document.addEventListener('keydown',e=>{if(e.key==='Escape'){clearResults();el('layer-panel').hidden=true;el('layers-toggle').setAttribute('aria-expanded','false');map()?.cancelDrawing();setTool('pan');}});
  document.addEventListener('pointerdown',e=>{if(!e.target.closest('.map-search-wrap,.point-form,.search-results'))clearResults();if(!e.target.closest('#layer-panel,#layers-toggle')){el('layer-panel').hidden=true;el('layers-toggle').setAttribute('aria-expanded','false');}});
}
async function init() {
  setupUI();
  try{
    const config=await request('/api/config');state.config=config;
    if(!globalThis.L)throw new Error('本地地图组件未载入。');
    state.map=createMap(config,{point:setPoint,bounds:updateBounds});
    switchMode('route');el('service-dot').className='ready';el('service-state').textContent='本机服务';
    const initial=new URLSearchParams(location.search).get('job');
    if(initial)addJob({id:initial,status:'queued'},'导入的模型');
    try{map().loadOverlay(await request('/api/map-overlay'));}catch(error){notify('道路叠加未载入。'+error.message);}
  }catch(error){el('service-dot').className='failed';el('service-state').textContent='服务异常';feedback('build-message',error.message,true);}
}
init();
