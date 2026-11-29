import {forestControls} from './settings.js';
import {showPreview} from './viewer.js';

const rootPath=id=>'/api/projects/'+encodeURIComponent(id)+'/plants';
const bound=(n,low,high)=>Math.max(low,Math.min(high,n));
const count=n=>Number(n || 0).toLocaleString('zh-CN');
let opened=null;

async function checked(url,options){
  const r=await fetch(url,options);
  if(!r.ok){const data=await r.json().catch(()=>({}));throw new Error(data.error || '请求失败（HTTP '+r.status+'）');}
  return r;
}
function makeGround(grid) {
  if(!grid?.width || !grid.height || !grid.samples?.length)return null;
  const w=grid.width,h=grid.height,values=grid.samples,canvas=document.createElement('canvas');
  canvas.width=w;canvas.height=h;
  const ctx=canvas.getContext('2d'),image=ctx.createImageData(w,h);
  let min=Infinity,max=-Infinity;
  for(const value of values)if(Number.isFinite(value)){min=Math.min(min,value);max=Math.max(max,value);}
  for(let y=0;y<h;y++)for(let x=0;x<w;x++){
    const index=y*w+x,v=values[index];if(!Number.isFinite(v))continue;
    const left=values[y*w+Math.max(0,x-1)],up=values[Math.max(0,y-1)*w+x];
    const height=(v-min)/Math.max(1,max-min);
    const shade=bound((v-(left ?? v))*.9+(v-(up ?? v))*.65,-20,22);
    const p=index*4;image.data[p]=117+height*61+shade;image.data[p+1]=143+height*45+shade;image.data[p+2]=114+height*51+shade;image.data[p+3]=255;
  }
  ctx.putImageData(image,0,0);return canvas;
}
function markup(){
  const dlg=document.createElement('dialog');dlg.className='pe-editor';dlg.setAttribute('aria-label','本地植被编辑');
  dlg.innerHTML=`<div class="pe-shell">
    <header class="pe-head"><div><h2>编辑植被</h2><p data-pe="summary" role="status">正在读取工程…</p></div><button data-pe="close" class="pe-button">关闭</button></header>
    <div class="pe-content"><aside class="pe-controls"><h3>批量布置</h3><div data-pe="forest" class="forest-fields"></div><button data-pe="scatter" class="pe-primary" disabled>重新布置自动植被</button><p class="pe-note">手动种植的树会保留。</p>
    <details data-pe="advanced"><summary>单株编辑</summary><div class="pe-tools"><button data-mode="select" class="pe-button">选树</button><button data-mode="plant" class="pe-button">种植</button><button data-mode="erase" class="pe-button">移除</button><button data-mode="pan" class="pe-button">平移</button></div>
    <label class="pe-label">种植品种<select data-pe="species"></select></label><label class="pe-label">大小 <output data-pe="scale-label">1.0 ×</output><input data-pe="scale" type="range" step=".1" min=".5" max="2" value="1"></label><p data-pe="hint" class="pe-note"></p></details>
    <figure class="pe-specimen"><canvas data-pe="specimen" width="340" height="230" aria-label="所选品种树形参考图"></canvas><figcaption><b data-pe="specimen-name"></b><span>树形参考</span></figcaption></figure><div class="pe-swatch"><b data-pe="swatch"></b><span data-pe="dimensions"></span></div>
    <button data-pe="undo" class="pe-button" disabled>撤销上一步</button></aside>
    <section class="pe-panel"><div class="pe-panel-head"><h3>俯视编辑</h3><div><button data-pe="zoom-out" aria-label="缩小俯视图">−</button><button data-pe="zoom-in" aria-label="放大俯视图">＋</button><button data-pe="fit">全图</button></div></div><canvas data-pe="plan" tabindex="0" aria-label="点击选树，拖动平移，滚轮缩放"></canvas><div class="pe-panel-foot"><span data-pe="position">局部坐标 · 米</span><span data-pe="zoom">100%</span></div></section>
    <section class="pe-panel pe-model"><div class="pe-panel-head"><h3>三维预览</h3><div><button data-pe="reset" aria-pressed="true">全景</button><button data-pe="focus" aria-pressed="false" disabled>树木近景</button></div></div><canvas data-pe="model" aria-label="当前植被修改的三维模型"></canvas><div class="pe-panel-foot" data-pe="preview-status" role="status">等待模型数据</div></section></div>
    <footer class="pe-foot"><div><strong data-pe="changes">尚无修改</strong><p data-pe="feedback" role="status"></p></div><div class="pe-footer-actions"><div data-pe="discard" hidden><span>放弃未保存的修改？</span><button data-pe="keep" class="pe-button">继续编辑</button><button data-pe="discard-now" class="pe-button">放弃并关闭</button></div><label class="copy-check"><input data-pe="copy" type="checkbox">另存为独立工程</label><label data-pe="name-label" hidden>新工程名<input data-pe="name" maxlength="160" placeholder="自动命名"></label><button data-pe="save" class="pe-primary" disabled>保存到当前工程</button></div></footer></div>`;
  document.body.append(dlg);return dlg;
}
export async function openPlantEditor(id,{onSaved}={}) {
  if(opened){opened.focus();return;}
  if(!document.getElementById('plant-editor-styles')){const css=document.createElement('link');css.id='plant-editor-styles';css.rel='stylesheet';css.href='/assets/plant-editor.css';document.head.append(css);}
  const dlg=markup();opened=dlg;dlg.showModal();
  const get=k=>dlg.querySelector('[data-pe="'+k+'"]'),plan=get('plan'),ctx=plan.getContext('2d');
  const mainAbort=new AbortController();let viewAbort,viewHandle,previewTimer,drawingFrame=0,version=0,closed=false,saving=false;
  let scene,ground,world,roadPath,palette=new Map(),original=new Map(),removed=new Set(),added=new Map(),history=[],serial=0;
  let mode='pan',pointer=null,zoom=1,center=[0,0],scale=1,selected=null,zoomMin=.25;
  let wantsFocus=false,scatter=null,scattering=false;
  const forest=forestControls(get('forest'),'editor');
  const dirty=()=>!!scatter||added.size>0||removed.size>0;
  function specimen(entry){
    const canvas=get('specimen'),g=canvas.getContext('2d'),W=canvas.width,H=canvas.height;
    g.clearRect(0,0,W,H);g.fillStyle='#e9efe2';g.fillRect(0,0,W,H);
    const [base,mid,shoulder,lowR,highR]=entry.profile || [.34,.62,.84,.58,.78];
    const pixels=Math.min(W*.65/(2*entry.radius),H*.79/entry.height),height=entry.height*pixels,r=entry.radius*pixels,x=W*.5,y=H*.9;
    g.strokeStyle='#bdcbb4';g.lineWidth=1;g.beginPath();g.moveTo(22,y);g.lineTo(W-22,y);g.stroke();
    g.fillStyle='rgba(67,90,55,.16)';g.beginPath();g.ellipse(x+r*.13,y,r*.64,5,0,0,Math.PI*2);g.fill();
    g.fillStyle='#765e47';g.beginPath();g.moveTo(x-height*.019,y);g.lineTo(x+height*.019,y);g.lineTo(x+height*.011,y-mid*height);g.lineTo(x-height*.011,y-mid*height);g.fill();
    const rgb=/^#([0-9a-f]{6})$/i.exec(entry.color),color=rgb?Number.parseInt(rgb[1],16):0x476e49;
    function ring(level,radius){return Array.from({length:7},(_,i)=>{const a=(i+.18)*2*Math.PI/7;return [x+Math.cos(a)*radius*r,y-level*height+Math.sin(a)*radius*r*.15,Math.sin(a)];});}
    const rings=[ring(base,lowR),ring(mid,1),ring(shoulder,highR),ring(1,0)],faces=[];
    for(let j=0;j<3;j++)for(let i=0;i<7;i++){const k=(i+1)%7,vertices=[rings[j][i],rings[j][k],rings[j+1][k],rings[j+1][i]];faces.push({vertices,depth:vertices.reduce((s,v)=>s+v[2],0),light:.68+.25*(1+Math.cos((i+1)*2*Math.PI/7))+.035*j});}
    for(const face of faces.sort((a,b)=>a.depth-b.depth)){const rgb=[color>>16,(color>>8)&255,color&255].map(v=>Math.min(255,Math.round(v*face.light)));g.fillStyle='rgb('+rgb.join(',')+')';g.beginPath();g.moveTo(...face.vertices[0].slice(0,2));for(const v of face.vertices.slice(1))g.lineTo(v[0],v[1]);g.closePath();g.fill();}
    get('specimen-name').textContent=entry.name || entry.id;
  }
  function speciesInfo(){
    const entry=palette.get(get('species').value),factor=Number(get('scale').value);
    get('scale-label').textContent=factor.toFixed(1)+' ×';if(!entry)return;
    get('swatch').style.background=entry.color;
    get('dimensions').textContent='高 '+(entry.height*factor).toFixed(1)+' m · 冠幅 '+(entry.radius*2*factor).toFixed(1)+' m';
    specimen(entry);
  }
  function report(text,error=false){get('feedback').textContent=text;get('feedback').classList.toggle('pe-error',error);}
  function payload(){return {...(scatter?{scatter}:{}),remove:[...removed],add:[...added.values()].map(({x,z,species,scale})=>({x,z,species,scale}))};}
  const options=(body,signal)=>({method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal});
  function stop(){
    closed=true;mainAbort.abort();viewAbort?.abort();viewHandle?.dispose();viewHandle=null;clearTimeout(previewTimer);cancelAnimationFrame(drawingFrame);observer.disconnect();++version;
    if(dlg.open)dlg.close();dlg.remove();opened=null;
  }
  function close(){if(saving)return;if(dirty()){get('discard').hidden=false;get('keep').focus();}else stop();}
  function updateChanges() {
    get('undo').disabled=!history.length || saving||scattering;get('save').disabled=!dirty()||saving||scattering;
    get('scatter').disabled=!scene?.can_plant||scattering||saving;get('scatter').textContent=scattering?'正在布置…':'重新布置自动植被';
    get('changes').textContent=dirty()?[scatter?'已重新布置自动植被':'',added.size?'手动新增 '+count(added.size)+' 棵':'',removed.size?'移除 '+count(removed.size)+' 棵':''].filter(Boolean).join(' · '):'尚无修改';
    get('focus').disabled=original.size-removed.size+added.size===0;
    get('summary').textContent='当前植被 '+count(original.size-removed.size+added.size)+' 棵';
  }
  function setMode(value){
    mode=value;plan.style.cursor=mode==='pan'?'grab':'crosshair';
    for(const b of dlg.querySelectorAll('[data-mode]'))b.setAttribute('aria-pressed',String(b.dataset.mode===value));
    get('hint').textContent=(value==='plant'?'单击地形种植所选品种。':value==='erase'?'单击植被圆点移除。':value==='select'?'单击植被圆点选中，可在右侧聚焦。':'拖动查看地形。')+'滚轮缩放，拖动平移。';
  }
  function fit(){
    if(!world)return;center=[(world[0]+world[2])/2,(world[1]+world[3])/2];zoom=1;paint();
  }
  function xy(px,pz){return [(px-plan.clientWidth/2)/scale+center[0],(pz-plan.clientHeight/2)/scale+center[1]];}
  function zoomAt(step,x=plan.clientWidth/2,y=plan.clientHeight/2){
    if(!world)return;
    const before=xy(x,y),old=zoom;zoom=bound(zoom*step,zoomMin,128);scale*=zoom/old;
    const after=xy(x,y);center=[center[0]+before[0]-after[0],center[1]+before[1]-after[1]];paint();
  }
  function eachPlant(action){for(const [key,p] of original)if(!removed.has(key))action(key,p);for(const [key,p] of added)action(key,p);}
  function paint(){
    if(closed||!scene||!world||!ctx)return;
    const W=plan.clientWidth,H=plan.clientHeight;if(!W||!H)return;
    const density=Math.min(devicePixelRatio||1,2);if(plan.width!==Math.round(W*density)||plan.height!==Math.round(H*density)){plan.width=Math.round(W*density);plan.height=Math.round(H*density);}
    ctx.setTransform(density,0,0,density,0,0);ctx.fillStyle='#263c32';ctx.fillRect(0,0,W,H);
    const dx=world[2]-world[0],dz=world[3]-world[1];scale=Math.min((W-24)/Math.max(.1,dx),(H-24)/Math.max(.1,dz))*zoom;
    ctx.translate(W/2,H/2);ctx.scale(scale,scale);ctx.translate(-center[0],-center[1]);
    ctx.fillStyle='#617662';ctx.fillRect(world[0],world[1],dx,dz);
    if(ground)ctx.drawImage(ground,world[0],world[1],dx,dz);
    ctx.strokeStyle='#b9c7a9';ctx.lineWidth=1/scale;ctx.strokeRect(world[0],world[1],dx,dz);
    ctx.strokeStyle='#f4ead8';ctx.lineWidth=Math.max(1/scale,2);if(roadPath)ctx.stroke(roadPath);
    const nw=xy(0,0),se=xy(W,H);
    eachPlant((key,p)=>{
      if(p.x<nw[0]-25||p.x>se[0]+25||p.z<nw[1]-25||p.z>se[1]+25)return;
      const spec=palette.get(p.species),r=Math.max(2.2/scale,(spec?.radius || 1.8)*(p.scale || 1));
      ctx.fillStyle=spec?.color || '#436d4b';ctx.beginPath();ctx.arc(p.x,p.z,r,0,2*Math.PI);ctx.fill();
      if(added.has(key)||key===selected){ctx.strokeStyle='#e4f3ac';ctx.lineWidth=1/scale;ctx.stroke();
        if(key===selected){ctx.beginPath();ctx.arc(p.x,p.z,Math.max(r+3/scale,9/scale),0,Math.PI*2);ctx.strokeStyle='#ffe89b';ctx.lineWidth=2/scale;ctx.stroke();}}
    });
    get('zoom').textContent=Math.round(zoom*100)+'%';
  }
  function requestPaint(){if(!drawingFrame)drawingFrame=requestAnimationFrame(()=>{drawingFrame=0;paint();});}
  function nearest(x,z){
    let result=null,min=Infinity;
    eachPlant((key,p)=>{const d=Math.hypot(x-p.x,z-p.z),r=(palette.get(p.species)?.radius || 2)*(p.scale || 1);
      if(d<=Math.max((matchMedia('(pointer:coarse)').matches?26:18)/scale,r)&&d<min){result=key;min=d;}});
    return result;
  }
  function focusSelected(){
    if(selected===null){let best=Infinity;eachPlant((k,p)=>{const d=Math.hypot(p.x-center[0],p.z-center[1]);if(d<best){best=d;selected=k;}});}
    const plant=added.get(selected) || original.get(selected),s=plant && palette.get(plant.species);
    if(!plant||!s)return;
    wantsFocus=true;get('focus').setAttribute('aria-pressed','true');get('reset').setAttribute('aria-pressed','false');
    get('species').value=plant.species;speciesInfo();requestPaint();
    const ok=viewHandle?.focusPlant(plant.x,plant.z,s.height*(plant.scale || 1),s.radius*(plant.scale || 1),plant.y);
    if(ok)get('preview-status').textContent='已聚焦 '+s.name+' · 拖动环绕，点击「全景」复位';
    else get('preview-status').textContent='当前植被网格就绪后自动聚焦。';
  }
  async function preview(){
    if(closed||!scene)return;
    const seq=++version;viewAbort?.abort();viewAbort=new AbortController();get('preview-status').textContent='正在生成三维预览…';let objectURL;
    try {
      const response=await checked(rootPath(id)+'/preview',options(payload(),viewAbort.signal));
      const blob=await response.blob();if(closed||seq!==version)return;
      objectURL=URL.createObjectURL(blob);const old=get('model'),canvas=old.cloneNode(false);
      viewHandle?.dispose();viewHandle=null;old.replaceWith(canvas);
      const handle=await showPreview(canvas,objectURL);if(closed||seq!==version){handle.dispose();return;}
      viewHandle=handle;get('preview-status').textContent='已更新 · 拖动旋转，滚轮缩放';if(wantsFocus&&selected!==null)focusSelected();
    }catch(e){if(!closed&&seq===version&&e.name!=='AbortError')get('preview-status').textContent='预览失败。'+e.message;}
    finally{if(objectURL)URL.revokeObjectURL(objectURL);}
  }
  function changed(){
    get('discard').hidden=true;get('focus').disabled=selected===null;report('');updateChanges();requestPaint();++version;viewAbort?.abort();
    clearTimeout(previewTimer);get('preview-status').textContent='修改待更新…';previewTimer=setTimeout(preview,420);
  }
  function edit(x,z){
    if(!scene||saving||scattering||mode==='pan')return;
    if(mode==='select'){selected=nearest(x,z);
      if(selected!==null)focusSelected();else report('此处没有可选的植被。');requestPaint();return;}
    if(mode==='plant'){
      if(!scene.can_plant || x<world[0]||x>world[2]||z<world[1]||z>world[3]){report('请在可种植的地形范围内点选。',true);return;}
      if(added.size>=500){report('单个修订版本最多新增 500 株，保存后可继续编辑。',true);return;}
      const species=get('species').value;if(!palette.has(species))return;
      const key='added-'+(++serial),p={x,z,species,scale:Number(get('scale').value)};
      added.set(key,p);history.push({type:'add',key});selected=key;
    }else{
      const key=nearest(x,z);if(key===null){report('此处没有植被，可放大后再点选。');return;}
      if(added.has(key)){history.push({type:'erase-added',key,p:added.get(key)});added.delete(key);}
      else{history.push({type:'erase',key});removed.add(key);}
      selected=null;
    }
    changed();
  }
  function undo(){
    if(saving||scattering)return;const op=history.pop();if(!op)return;
    if(op.type==='scatter'){original=op.original;removed=op.removed;scatter=op.rule;forest.restore(scatter || scene.scatter);selected=null;changed();return;}
    if(op.type==='add')added.delete(op.key);else if(op.type==='erase-added')added.set(op.key,op.p);else removed.delete(op.key);
    selected=null;changed();
  }
  async function redistribute(){
    if(!scene?.can_plant||scattering||saving)return;
    const rule=forest.read(),previous={type:'scatter',original,removed,rule:scatter};
    scattering=true;updateChanges();report('正在生成植被分布…');
    try{const response=await checked(rootPath(id)+'/distribute',options({scatter:rule},mainAbort.signal)),data=await response.json();if(closed)return;
      history.push(previous);original=new Map(data.plants.map(p=>[p.id,p]));removed=new Set([...previous.removed].filter(k=>previous.original.get(k)?.source==='manual'&&original.has(k)));
      scatter=rule;selected=null;wantsFocus=false;setCameraMode(false);changed();
    }catch(e){if(!closed)report(e.message,true);}finally{scattering=false;if(!closed)updateChanges();}
  }
  function setCameraMode(near){get('focus').setAttribute('aria-pressed',String(near));get('reset').setAttribute('aria-pressed',String(!near));}
  get('scatter').onclick=redistribute;get('copy').onchange=()=>{get('name-label').hidden=!get('copy').checked;get('save').textContent=get('copy').checked?'另存为新工程':'保存到当前工程';};
  const observer=new ResizeObserver(requestPaint);observer.observe(plan);
  plan.addEventListener('pointerdown',e=>{if(!scene||e.button!==0||!e.isPrimary)return;e.preventDefault();plan.focus();pointer={id:e.pointerId,x:e.clientX,y:e.clientY,cx:center[0],cz:center[1],drag:false};plan.setPointerCapture(e.pointerId);});
  plan.addEventListener('pointermove',e=>{
    if(!scene)return;const b=plan.getBoundingClientRect(),p=xy(e.clientX-b.left,e.clientY-b.top);get('position').textContent='X '+p[0].toFixed(1)+' · Z '+p[1].toFixed(1)+' m';
    if(pointer?.id!==e.pointerId)return;const dx=e.clientX-pointer.x,dy=e.clientY-pointer.y;
    if(Math.hypot(dx,dy)>4)pointer.drag=true;if(pointer.drag){center=[pointer.cx-dx/scale,pointer.cz-dy/scale];plan.style.cursor='grabbing';requestPaint();}
  });
  plan.addEventListener('pointerup',e=>{if(pointer?.id!==e.pointerId)return;const dragged=pointer.drag;pointer=null;plan.releasePointerCapture(e.pointerId);plan.style.cursor=mode==='pan'?'grab':'crosshair';
    const b=plan.getBoundingClientRect();if(!dragged)edit(...xy(e.clientX-b.left,e.clientY-b.top));});
  plan.addEventListener('lostpointercapture',()=>{pointer=null;});plan.addEventListener('wheel',e=>{e.preventDefault();const b=plan.getBoundingClientRect();zoomAt(Math.exp(-bound(e.deltaY,-200,200)*.002),e.clientX-b.left,e.clientY-b.top);},{passive:false});
  dlg.addEventListener('keydown',e=>{if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='z'&&e.target.tagName!=='INPUT'){e.preventDefault();undo();}});
  dlg.addEventListener('cancel',e=>{e.preventDefault();close();});get('close').onclick=close;get('keep').onclick=()=>get('discard').hidden=true;get('discard-now').onclick=stop;
  get('fit').onclick=fit;get('zoom-in').onclick=()=>zoomAt(1.5);get('zoom-out').onclick=()=>zoomAt(1/1.5);
  get('reset').onclick=()=>{wantsFocus=false;setCameraMode(false);viewHandle?.reset();get('preview-status').textContent='全景 · 拖动旋转，滚轮缩放';};get('focus').onclick=focusSelected;
  get('undo').onclick=undo;get('scale').oninput=speciesInfo;get('species').onchange=speciesInfo;
  for(const control of dlg.querySelectorAll('[data-mode]'))control.onclick=()=>setMode(control.dataset.mode);
  get('save').onclick=async()=>{
    if(!dirty()||saving||scattering)return;saving=true;updateChanges();report('正在保存工程修改…');
    try{const data=payload(),name=get('name').value.trim();data.save_as=get('copy').checked;if(scene.revision_token&&!data.save_as)data.revision_token=scene.revision_token;if(data.save_as&&name)data.name=name;
      const response=await checked(rootPath(id)+'/save',options(data,mainAbort.signal)),job=await response.json();
      if(!job.id)throw new Error('服务未返回新版本任务。');stop();onSaved?.(job.id,job.name);
    }catch(e){if(!closed){report(e.message,true);saving=false;updateChanges();}}
  };
  try{
    const response=await checked(rootPath(id),{signal:mainAbort.signal});scene=await response.json();if(closed)return;
    world=scene.bounds;if(!Array.isArray(world)||world.length!==4||world.some(n=>!Number.isFinite(n))||world[2]<=world[0]||world[3]<=world[1])throw new Error('工程没有有效的俯视范围。');
    palette=new Map((scene.palette || []).map(s=>[s.id,s]));original=new Map((scene.plants || []).map(p=>[p.id,p]));
    ground=makeGround(scene.terrain);roadPath=new Path2D();for(const line of scene.roads || []){if(!line?.length)continue;roadPath.moveTo(...line[0]);for(const p of line.slice(1))roadPath.lineTo(...p);}
    for(const s of palette.values())get('species').add(new Option(s.name || s.id,s.id));
    forest.restore(scene.scatter);speciesInfo();
    dlg.querySelector('[data-mode="plant"]').disabled=!scene.can_plant||!palette.size;
    get('species').disabled=!scene.can_plant;get('scale').disabled=!scene.can_plant;setMode('select');
    if(!scene.can_plant)report('此工程没有可种植的地形。');fit();updateChanges();preview();
  }catch(e){if(!closed){get('summary').textContent='植被数据未载入';report(e.message,true);}}
}
