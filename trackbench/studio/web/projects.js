import {icon} from './icons.js';

const el=id=>document.getElementById(id);
const projectId=p=>p?.project_id || p?.id;
const endpoint=id=>'/api/projects/'+encodeURIComponent(id);
const types={route:'A/B 路线',roundtrip:'往返路线',area:'区域路网',terrain:'纯地形',import:'导入项目'};
function button(text,style,action) {
  const node=document.createElement('button');node.type='button';node.className=style;node.textContent=text;node.onclick=action;return node;
}
function dateText(value) {
  if(!value)return '';
  const parsed=new Date(typeof value==='number'&&value<1e12?value*1000:value);
  return Number.isFinite(parsed.getTime())?parsed.toLocaleString('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}):'';
}
export function projectLibrary({request,post,open,reuse,current,changed,addVersion,notify}) {
  let items=[],section='active',revision=0,renaming,removing,visibleCount=40;
  let acId=null,installInfo=null,acVersion=0,checking=false,statusError='',configVersion=0,scan=null,scanTimer,scanEpoch=0;
  const busy=new Set(),messages=new Map();
  const tabIds={active:'projects-active',archived:'projects-archived',trash:'projects-trash'};
  function openSafe(id){open(id).catch(e=>notify(e.message));}
  async function change(p,verb,body={},message=''){
    const data=await post(endpoint(p.id)+'/'+verb,body);changed({...p,...data,removed:['trash','purge'].includes(verb)});await refresh();if(message)notify(message);
  }
  function remove(p,permanent){
    removing={p,permanent};el('remove-title').textContent=permanent?'永久删除项目？':'移到回收站？';
    el('remove-body').textContent='「'+p.name+'」'+(permanent?'的本地项目文件及历史版本将被永久删除，无法恢复。':'及其历史版本将一起移入回收站，可以恢复。');
    el('remove-confirm').textContent=permanent?'永久删除':'移到回收站';el('remove-message').hidden=true;el('remove-dialog').showModal();el('remove-close').focus();
  }
  async function history(p,host,toggle){
    if(host.childElementCount){host.hidden=!host.hidden;toggle.setAttribute('aria-expanded',String(!host.hidden));return;}
    toggle.disabled=true;
    try{const data=await request(endpoint(p.id)+'/revisions');
      for(const [index,v] of (data.projects || []).entries()){
        const row=button((v.name || p.name)+' · '+(dateText(v.updated_at)||'版本 '+(index+1)),'text-btn',()=>openSafe(v.id));host.append(row);
      }
      host.hidden=false;toggle.setAttribute('aria-expanded','true');
    }catch(e){notify(e.message);}finally{toggle.disabled=false;}
  }
  const look=el('quick-look');
  let inspection;
  el('quick-close').onclick=()=>look.close();
  look.addEventListener('close',()=>{
    inspection?.abort();
    el('quick-reset').onclick=null;
    el('quick-model').replaceWith(el('quick-model').cloneNode(false));
  });
  async function peek(p){
    if(look.open)return;
    const {signal}=inspection=new AbortController();
    el('quick-title').textContent=p.name || '三维速览';
    el('quick-open').onclick=()=>{look.close();openSafe(p.id);};
    const message=el('quick-message');
    message.textContent='正在读取本地模型…';
    look.showModal();
    try{
      const {showPreview}=await import('./viewer.js');
      const handle=await showPreview(el('quick-model'),endpoint(p.id)+'/preview',signal);
      if(signal.aborted)return;
      message.textContent='';
      el('quick-reset').onclick=()=>handle.reset();
    }catch(error){if(!signal.aborted)message.textContent=error.message;}
  }
  function rows(){
    const parent=el('project-list'),q=el('project-search').value.trim().toLocaleLowerCase();
    const list=items.filter(p=>String(p.name || '').toLocaleLowerCase().includes(q));parent.replaceChildren();
    el('library-state').textContent=list.length?'共 '+list.length+' 个项目':q?'没有找到同名项目。':section==='trash'?'回收站为空。':section==='archived'?'归档的项目会显示在这里。':'点击「新建项目」开始，也可以打开已有的 .twproj 文件。';
    for(const p of list.slice(0,visibleCount)){
      const wrapper=document.createElement('div'),row=document.createElement('article'),mark=document.createElement('span'),info=document.createElement('div'),actions=document.createElement('div'),meta=document.createElement('small'),versions=document.createElement('div');
      wrapper.className='project-entry';row.className='project-row';row.dataset.projectId=p.id;mark.className='project-mark';mark.append(icon(({terrain:'mountain',area:'area',route:'route',roundtrip:'route'})[p.mode]||'box'));
      info.className='project-row-info';actions.className='project-row-controls';versions.className='revision-list';versions.hidden=true;
      const draft=p.status==='draft'||p.kind==='draft';
      const name=section==='trash'?document.createElement('strong'):button(p.name || '未命名项目','',()=>openSafe(p.id));name.textContent=p.name || '未命名项目';
      meta.textContent=[draft?'草稿':'',types[p.mode] || '本地项目',p.has_ac?'可驾驶':'',dateText(p.updated_at)].filter(Boolean).join(' · ');
      info.append(name,meta);
      if(section==='trash'){
        actions.append(button('恢复项目','outline-btn',()=>change(p,'restore',{},p.archived?'项目已恢复到「已归档」。':'项目已恢复到「我的项目」。').catch(e=>notify(e.message))),
          button('永久删除','text-btn destructive',()=>remove(p,true)));
      }else{
        if(p.has_preview){
          const quick=button('速览','peek-btn',()=>peek(p));
          quick.prepend(icon('box'));
          quick.title='三维速览 · 空格';
          quick.setAttribute('aria-label','三维速览 '+p.name);
          actions.append(quick);
          name.setAttribute('aria-keyshortcuts','Space');
          name.title='打开项目 · 空格速览';
          name.onkeydown=e=>{if(e.code==='Space'){e.preventDefault();peek(p);}};
        }
        actions.append(button(draft?'继续编辑':'查看成品','outline-btn',()=>openSafe(p.id)));
        if(!draft&&section==='active'&&['route','roundtrip','area','terrain'].includes(p.mode))
          actions.append(button('编辑地图','outline-btn',()=>open(p.id,true).catch(e=>notify(e.message))));
        if(p.revision_count>1){const toggle=button('历史版本（'+p.revision_count+'）','text-btn',e=>history(p,versions,e.currentTarget));toggle.setAttribute('aria-expanded','false');actions.append(toggle);}
        actions.append(button('重命名','text-btn',()=>{
          renaming=p;el('rename-message').hidden=true;el('rename-input').value=p.name;el('rename-dialog').showModal();el('rename-input').select();
        }),button(section==='archived'?'取消归档':'归档','text-btn',()=>change(p,'archive',{archived:section!=='archived'},section==='archived'?'已移回我的项目。':'项目已归档。').catch(e=>notify(e.message))),
        button('删除','text-btn destructive',()=>remove(p,false)));
      }
      row.append(mark,info,actions);wrapper.append(row,versions);parent.append(wrapper);
    }
    if(list.length>visibleCount)parent.append(button('显示更多项目','outline-btn library-more',()=>{visibleCount+=40;rows();}));
  }
  async function refresh(){
    const seq=++revision;el('library-state').textContent='正在读取本机项目…';el('refresh-projects').disabled=true;
    try{const data=await request('/api/projects?state='+section);if(seq!==revision)return;items=data.projects || [];rows();}
    catch(e){if(seq===revision){items=[];el('project-list').replaceChildren();el('library-state').textContent=e.message;}}
    finally{if(seq===revision)el('refresh-projects').disabled=false;}
  }
  function checkStatus(id){
    const version=++acVersion;acId=id;checking=true;installInfo=null;statusError='';
    request(endpoint(id)+'/ac-status').then(data=>{if(acVersion===version)installInfo=data;})
      .catch(e=>{if(acVersion===version)statusError=e.message;})
      .finally(()=>{if(acVersion===version){checking=false;paintAC();}});
  }
  function paintAC(){
    const p=current(),ready=p?.status==='ready',hasAC=Boolean(p?.has_ac||p?.files?.some(f=>f.format==='ac')),show=ready&&hasAC;
    el('project-actions').hidden=!ready;
    el('reuse-project').hidden=!ready||!types[p?.request?.mode]||p.request.mode==='import';
    el('edit-plants').hidden=!ready||!p.files?.some(f=>f.format==='project');
    el('install-ac').hidden=el('result-ac-config').hidden=!show;
    if(show && acId!==projectId(p))checkStatus(projectId(p));
    const layouts=(p?.scene?.layouts || []).filter(v=>typeof v==='string'&&v);
    const select=el('ac-layout'),signature=[p?.id,...layouts].join('|');
    if(select.dataset.signature!==signature){select.dataset.signature=signature;select.replaceChildren(...layouts.map(v=>new Option(v==='outbound'?'去程 A → B':v==='return'?'返程 B → A':v,v)));}
    const installed=installInfo?.current===true;
    el('ac-layout-row').hidden=!show||!installed||layouts.length<2;
    const action=el('install-ac'),working=busy.has('ac-'+p?.id);
    action.textContent=working?'处理中…':checking?'正在检查安装…':statusError?'重新检查安装':!installed?(installInfo?.installed?'更新游戏中的赛道':'安装到 Assetto Corsa'):
      !installInfo?.can_launch?'已安装到游戏':installInfo.launch_method==='content-manager'?'在 CM 中练习':installInfo.launch_method==='steam'?'通过 Steam 启动':'打开驾驶练习';
    action.disabled=working||checking||(installed&&!installInfo?.can_launch);el('edit-plants').disabled=busy.has('plants-'+p?.id);
    const message=messages.get(p?.id),label=el('ac-action-message');
    label.textContent=message?.text||statusError||(show&&installed&&!installInfo?.can_launch?'请在 Assetto Corsa 中选择这条赛道练习。':'');label.hidden=!label.textContent;label.classList.toggle('error',!!message?.error||!!statusError);
  }
  function scanText(text){el('scan-state').textContent=text;el('scan-state').hidden=!text;}
  function scanUI(active){el('scan-ac').disabled=active;el('scan-stop').hidden=!active;el('scan-stop').disabled=!active;}
  function renderScan(data,epoch){
    if(epoch!==scanEpoch||!el('ac-dialog').open)return;
    scan=data.id;const active=['queued','running','cancelling'].includes(data.status),choices=el('scan-candidates');choices.replaceChildren();scanUI(active);
    for(const candidate of data.candidates||[]){const root=typeof candidate==='string'?candidate:candidate.root;if(!root)continue;
      const item=button(root,'outline-btn',()=>{el('ac-root').value=root;el('ac-root').focus();});item.title='使用此目录';choices.append(item);}
    scanText((data.message || (active?'正在搜索…':choices.childElementCount?'选择下面的游戏目录，再点击保存。':'未找到游戏，可手动填写目录。'))+(active&&data.scanned?' · 已检查 '+data.scanned+' 个目录':''));
    if(!active){scan=null;return;}
    scanTimer=setTimeout(async()=>{try{renderScan(await request('/api/ac/discover/'+encodeURIComponent(scan)),epoch);}catch(e){if(epoch===scanEpoch){scanUI(false);scanText(e.message);}}},900);
  }
  async function startScan(){
    const epoch=++scanEpoch;clearTimeout(scanTimer);scanUI(true);scanText('正在搜索电脑上的游戏目录…');el('scan-candidates').replaceChildren();
    try{const data=await post('/api/ac/discover',{});if(epoch!==scanEpoch){if(data.id&&data.status==='running')post('/api/ac/discover/'+encodeURIComponent(data.id)+'/cancel',{}).catch(()=>{});return;}renderScan(data,epoch);}
    catch(e){if(epoch===scanEpoch){scanUI(false);scanText(e.message);}}
  }
  function stopScan(){
    ++scanEpoch;clearTimeout(scanTimer);const id=scan;scan=null;scanUI(false);
    if(id)post('/api/ac/discover/'+encodeURIComponent(id)+'/cancel',{}).catch(e=>scanText(e.message));scanText('已停止查找。');
  }
  async function config(){
    if(el('ac-dialog').open)return;
    const seq=++configVersion;el('ac-config-message').hidden=true;el('ac-status').textContent='正在检查游戏目录…';el('ac-root').value='';scanText('');el('scan-candidates').replaceChildren();scanUI(false);el('ac-dialog').showModal();
    try{const data=await request('/api/ac');if(seq!==configVersion||!el('ac-dialog').open)return;
      el('ac-status').textContent=data.message || (data.available?'已识别游戏目录。':'请查找或填写游戏安装目录。');
      if(!el('ac-root').value)el('ac-root').value=data.root || '';
    }catch(e){if(seq===configVersion)el('ac-status').textContent=e.message;}
  }
  async function acAction(){
    const p=current();if(!p||p.status!=='ready'||checking)return;
    if(statusError||!installInfo){checkStatus(projectId(p));paintAC();return;}
    if(!installInfo.available){await config();return;}
    const key='ac-'+p.id;if(busy.has(key))return;busy.add(key);
    const launch=installInfo.current===true;messages.set(p.id,{text:launch?'正在打开驾驶练习…':'正在安装赛道文件…'});paintAC();
    try{const result=await post(endpoint(projectId(p))+'/'+(launch?'open-ac':'install-ac'),launch&&el('ac-layout').value?{layout:el('ac-layout').value}:{});
      messages.set(p.id,{text:result.message || (launch?'已提交启动请求。':'赛道已安装。')});}
    catch(e){messages.set(p.id,{text:e.message,error:true});}
    finally{busy.delete(key);if(current()?.id===p.id)checkStatus(projectId(p));paintAC();}
  }
  for(const [value,id] of Object.entries(tabIds))el(id).onclick=()=>{
    section=value;visibleCount=40;for(const [k,tab] of Object.entries(tabIds))el(tab).setAttribute('aria-pressed',String(k===section));refresh();
  };
  el('refresh-projects').onclick=refresh;el('project-search').oninput=()=>{visibleCount=40;rows();};
  el('remove-close').onclick=()=>el('remove-dialog').close();
  el('remove-form').onsubmit=async e=>{
    e.preventDefault();const {p,permanent}=removing;el('remove-confirm').disabled=true;
    try{await change(p,permanent?'purge':'trash',{},permanent?'已永久删除项目。':'项目已移入回收站。');el('remove-dialog').close();}
    catch(error){el('remove-message').hidden=false;el('remove-message').textContent=error.message;}finally{el('remove-confirm').disabled=false;}
  };
  el('rename-close').onclick=()=>el('rename-dialog').close();
  el('rename-form').onsubmit=async e=>{
    e.preventDefault();const name=el('rename-input').value.trim(),submit=e.submitter;if(!renaming||!name)return;submit.disabled=true;
    try{await change(renaming,'rename',{name});el('rename-dialog').close();}
    catch(error){el('rename-message').hidden=false;el('rename-message').textContent=error.message;}finally{submit.disabled=false;}
  };
  el('library-ac-config').onclick=el('result-ac-config').onclick=config;
  const macPicker=window.webkit?.messageHandlers?.pickACRoot;
  if(macPicker){
    el('ac-root').placeholder='例如 /Volumes/Games/steamapps/common/assettocorsa';
    el('scan-ac').lastChild.textContent='查找本机游戏';
  }
  el('pick-ac').onclick=async()=>{
    const btn=el('pick-ac'),version=configVersion;
    btn.disabled=true;
    try{
      const root=macPicker ? await macPicker.postMessage(null) : (await post('/api/ac/pick',{})).root;
      if(version===configVersion&&root)el('ac-root').value=root;
    }catch(e){if(version===configVersion)scanText(e.message);}
    finally{btn.disabled=false;}
  };
  el('scan-ac').onclick=startScan;el('scan-stop').onclick=stopScan;
  el('ac-close').onclick=()=>el('ac-dialog').close();el('ac-dialog').onclose=()=>{++configVersion;stopScan();};
  el('ac-config-form').onsubmit=async e=>{
    e.preventDefault();const root=el('ac-root').value.trim(),submit=e.submitter;if(!root)return;submit.disabled=true;
    try{const data=await post('/api/ac/config',{root});el('ac-dialog').close();notify(data.message || '游戏目录已保存。');acId=null;paintAC();}
    catch(error){el('ac-config-message').textContent=error.message;el('ac-config-message').hidden=false;}finally{submit.disabled=false;}
  };
  el('install-ac').onclick=acAction;
  el('reuse-project').onclick=()=>{const p=current();if(p?.request)reuse(p);};
  el('edit-plants').onclick=async()=>{
    const p=current();if(!p)return;const key='plants-'+p.id;if(busy.has(key))return;busy.add(key);paintAC();
    try{const {openPlantEditor}=await import('/assets/plant-editor.js');await openPlantEditor(projectId(p),{onSaved:(id,name)=>addVersion(id,name || p.name)});}
    catch(error){messages.set(p.id,{text:error.message,error:true});}finally{busy.delete(key);paintAC();}
  };
  window.addEventListener('focus',()=>{if(!el('results-view').hidden&&current()?.id&&!checking&&!busy.size){acId=null;paintAC();}});
  return {refresh,paintAC,checkOnOpen(){acId=null;}};
}
