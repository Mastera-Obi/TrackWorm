import {icon} from './icons.js';

const el=id=>document.getElementById(id);
const endpoint=id=>'/api/projects/'+encodeURIComponent(id);
const types={route:'A/B 路线',roundtrip:'往返路线',area:'区域路网',terrain:'纯地形',import:'导入工程'};
function button(text,style,action) {
  const node=document.createElement('button');node.type='button';node.className=style;node.textContent=text;node.onclick=action;return node;
}
function dateText(value) {
  if(!value)return '';
  const parsed=new Date(typeof value==='number'&&value<1e12?value*1000:value);
  return Number.isFinite(parsed.getTime())?parsed.toLocaleString('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}):'';
}
export function projectLibrary({request,post,open,reuse,current,changed,addVersion,notify}) {
  let items=[],archive=false,revision=0,renaming=null,acInfo=null,acRevision=0,visibleCount=40,acLookup=null;
  const actionKey=(project,verb)=>project.id+'/'+verb;
  const inFlight=new Set(),messages=new Map();
  function rows(){
    const parent=el('project-list'),q=el('project-search').value.trim().toLocaleLowerCase();
    const list=items.filter(p=>String(p.name || '').toLocaleLowerCase().includes(q));parent.replaceChildren();
    el('library-state').textContent=list.length?'共 '+list.length+' 个工程':(q?'没有匹配「'+el('project-search').value.trim()+'」的工程。':archive?'归档的工程会显示在这里，可随时恢复。':'完成一次构建或导入工程后，可在这里重新打开。');
    for(const p of list.slice(0,visibleCount)){
      const row=document.createElement('article'),mark=document.createElement('span'),info=document.createElement('div'),actions=document.createElement('div'),meta=document.createElement('small');
      row.className='project-row';row.dataset.projectId=p.id;mark.className='project-mark';mark.append(icon(p.mode==='terrain'?'mountain':'box'));
      info.className='project-row-info';actions.className='project-row-controls';
      const details=async()=>{try{await open(p.id);}catch(e){notify(e.message);}};
      const name=button(p.name || '未命名工程','',details);
      const draft=p.status==='draft'||p.kind==='draft';
      meta.textContent=[draft?'草稿':'',types[p.mode] || '本地工程',p.has_ac?'AC 赛道':'',dateText(p.updated_at)].filter(Boolean).join(' · ');
      info.append(name,meta);actions.append(button(draft?'继续编辑':'打开工程','outline-btn',details),button('重命名','text-btn',()=>{
        renaming=p;el('rename-message').hidden=true;el('rename-input').value=p.name;el('rename-dialog').showModal();el('rename-input').select();
      }),button(archive?'恢复':'归档','text-btn',async e=>{
        const control=e.currentTarget;control.disabled=true;
        try{const value=await post(endpoint(p.id)+'/archive',{archived:!p.archived});changed({...p,...value});await refresh();notify(p.archived?'工程已恢复。':'工程已归档，可在「已归档」中恢复。');}
        catch(error){notify(error.message);}finally{control.disabled=false;}
      }));
      row.append(mark,info,actions);parent.append(row);
    }
    if(list.length>visibleCount)parent.append(button('显示更多工程','outline-btn library-more',()=>{visibleCount+=40;rows();}));
  }
  async function refresh(){
    const number=++revision;el('library-state').textContent='正在读取本机工程…';el('refresh-projects').disabled=true;
    try{const data=await request('/api/projects?archived='+(archive?'1':'0'));if(number!==revision)return;items=data.projects || [];rows();}
    catch(error){if(number===revision){items=[];el('project-list').replaceChildren();el('library-state').textContent=error.message;}}
    finally{if(number===revision)el('refresh-projects').disabled=false;}
  }
  function filter(value){archive=value;visibleCount=40;el('projects-active').setAttribute('aria-pressed',String(!value));el('projects-archived').setAttribute('aria-pressed',String(value));refresh();}
  function paintAC(){
    const p=current(),ready=p?.status==='ready',hasAC=Boolean(p?.has_ac||p?.files?.some(f=>f.format==='ac'));
    el('project-actions').hidden=!ready;
    el('reuse-project').hidden=!ready||!types[p?.request?.mode]||p.request.mode==='import';
    el('edit-plants').hidden=!ready||!p.files?.some(f=>f.format==='project');
    for(const id of ['install-ac','open-ac','result-ac-config'])el(id).hidden=!ready||!hasAC;
    if(ready&&hasAC&&!acInfo&&!acLookup){acLookup=request('/api/ac').then(data=>{acInfo=data;paintAC();}).catch(()=>{});}
    const layouts=(p?.scene?.layouts || []).filter(n=>typeof n==='string'&&n);
    const layoutSelect=el('ac-layout'),signature=[p?.id,...layouts].join('|');
    if(layoutSelect.dataset.signature!==signature){
      layoutSelect.dataset.signature=signature;layoutSelect.replaceChildren(...layouts.map(v=>new Option(v==='outbound'?'去程 A → B':v==='return'?'返程 B → A':v,v)));
    }
    el('ac-layout-row').hidden=!ready||!hasAC||layouts.length<2;
    el('open-ac').textContent=acInfo?.launch_method==='content-manager'?'在 CM 打开练习':acInfo?.launch_method==='steam'?'通过 Steam 启动':'在 AC 中打开';
    if(ready){
      el('install-ac').disabled=inFlight.has(actionKey(p,'install-ac'));
      el('open-ac').disabled=inFlight.has(actionKey(p,'open-ac'));
      el('edit-plants').disabled=inFlight.has(actionKey(p,'edit-plants'));
    }
    const message=messages.get(p?.id);
    el('ac-action-message').textContent=message?.text || '';el('ac-action-message').hidden=!message;el('ac-action-message').classList.toggle('error',!!message?.error);
  }
  async function config(){
    if(el('ac-dialog').open)return;
    const turn=++acRevision;el('ac-config-message').hidden=true;el('ac-status').textContent='正在检查 AC 安装目录…';el('ac-root').value='';el('ac-dialog').showModal();
    try{const data=await request('/api/ac');if(turn!==acRevision||!el('ac-dialog').open)return;acInfo=data;
      el('ac-status').textContent=data.message || (data.available?'已识别游戏目录。':'请输入游戏安装目录。');
      if(!el('ac-root').value)el('ac-root').value=data.root || '';
    }catch(e){if(turn===acRevision)el('ac-status').textContent=e.message;}
  }
  async function acAction(verb) {
    const p=current();if(!p||p.status!=='ready')return;
    const key=actionKey(p,verb);if(inFlight.has(key))return;
    inFlight.add(key);messages.set(p.id,{text:verb==='install-ac'?'正在安装赛道文件…':'正在打开赛道…'});paintAC();
    try{
      const info=acInfo || (acInfo=await request('/api/ac'));
      if(!info.available){messages.set(p.id,{text:info.message || '请先设置 AC 游戏目录。'});await config();return;}
      if(verb==='open-ac' && !info.can_launch){messages.set(p.id,{text:'未找到已注册的 Content Manager 或 Steam 启动入口。可安装赛道后从游戏进入练习。',error:true});return;}
      const selected=el('ac-layout').value,body=verb==='open-ac'&&selected?{layout:selected}:{};
      const result=await post(endpoint(p.id)+'/'+verb,body);
      const text=result.message || (verb==='install-ac'?(result.status==='current'?'当前版本已安装。':'赛道已安装。'):'已打开赛道。');
      messages.set(p.id,{text:text+(result.path?'  '+result.path:'')});
    }catch(error){messages.set(p.id,{text:error.message,error:true});}
    finally{inFlight.delete(key);paintAC();}
  }
  el('projects-active').onclick=()=>filter(false);el('projects-archived').onclick=()=>filter(true);el('refresh-projects').onclick=refresh;
  el('project-search').oninput=()=>{visibleCount=40;rows();};
  el('rename-close').onclick=()=>el('rename-dialog').close();
  el('rename-form').onsubmit=async e=>{
    e.preventDefault();const p=renaming,name=el('rename-input').value.trim(),submit=e.submitter;if(!p||!name)return;submit.disabled=true;
    try{const value=await post(endpoint(p.id)+'/rename',{name});changed({...p,...value,name:value.name || name});el('rename-dialog').close();await refresh();}
    catch(error){el('rename-message').hidden=false;el('rename-message').textContent=error.message;}finally{submit.disabled=false;}
  };
  el('library-ac-config').onclick=config;el('result-ac-config').onclick=config;
  el('ac-close').onclick=()=>el('ac-dialog').close();el('ac-dialog').onclose=()=>++acRevision;
  el('ac-config-form').onsubmit=async e=>{
    e.preventDefault();const root=el('ac-root').value.trim(),submit=e.submitter;if(!root)return;submit.disabled=true;
    try{const data=await post('/api/ac/config',{root});acInfo=data.available===undefined?await request('/api/ac'):data;
      el('ac-dialog').close();notify(acInfo.message || '游戏目录已保存。');paintAC();}
    catch(error){el('ac-config-message').textContent=error.message;el('ac-config-message').hidden=false;}finally{submit.disabled=false;}
  };
  el('install-ac').onclick=()=>acAction('install-ac');el('open-ac').onclick=()=>acAction('open-ac');
  el('reuse-project').onclick=()=>{const p=current();if(p?.request)reuse(p);};
  el('edit-plants').onclick=async()=>{
    const p=current();if(!p)return;
    const key=actionKey(p,'edit-plants');if(inFlight.has(key))return;inFlight.add(key);paintAC();
    try {const {openPlantEditor}=await import('/assets/plant-editor.js');await openPlantEditor(p.id,{onSaved:(id,name)=>addVersion(id,name || p.name)});}
    catch(error){messages.set(p.id,{text:error.message,error:true});}finally{inFlight.delete(key);paintAC();}
  };
  return {refresh,paintAC};
}
