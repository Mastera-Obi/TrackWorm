const el=id=>document.getElementById(id);
const canStop=job=>['queued','running'].includes(job.status)&&job.cancellable!==false;
const shortTime=seconds=>Number.isFinite(seconds)?Math.floor(seconds/60)+'分 '+Math.floor(seconds%60)+'秒':'';
const put=(id,value)=>{const node=el(id);if(node.textContent!==value)node.textContent=value;};

export function buildQueue({state,request,post,active,statusNames,showView,renderJob,construction,onReady,notify}){
  const jobs=state.jobs,removedProjects=new Set(),names=new Map(),nodes=new Map();
  let timer,inFlight=false,again=false,serial=0,dismissed=null,geometry=null,preferred=null,order=0;
  try{
    preferred=sessionStorage.getItem('selected-build');
    for(const id of JSON.parse(sessionStorage.getItem('removed-build-projects')||'[]'))removedProjects.add(id);
  }catch{}
  const label=j=>j.sendingCancel&&canStop(j)?'正在提交取消':j.status==='queued'&&j.queue_position?'排队第 '+j.queue_position+' 位':statusNames[j.status]||j.status;
  const chosen=()=>jobs.get(state.job);
  function choose(id){
    state.job=id;preferred=id;dismissed=null;
    try{if(id)sessionStorage.setItem('selected-build',id);else sessionStorage.removeItem('selected-build');}catch{}
  }
  function entry(data){
    let job=jobs.get(data.id);
    if(!job){job={id:data.id,order:++order};jobs.set(data.id,job);}
    return job;
  }
  function merge(job,data){
    // A delayed list or cancel acknowledgement cannot revive a finished build.
    if(job.status&&!active(job)&&active(data))return;
    if(job.status==='cancelling'&&['running','queued'].includes(data.status))return;
    if(job.status==='running'&&data.status==='queued')return;
    const was=job.status;
    Object.assign(job,data,{name:names.get(data.project_id)||data.name||job.name,connectionError:null});
    if(!active(job))delete job.visual;
    if(was!==job.status&&job.status==='ready')onReady(job);
  }
  function insertNode(job){
    const button=document.createElement('button'),name=document.createElement('strong'),status=document.createElement('small');
    button.type='button';button.dataset.jobId=job.id;button.append(name,status);button.onclick=()=>select(job.id);
    const option=new Option('',job.id),monitor=new Option('',job.id);
    el('task-list').prepend(button);el('job-select').prepend(option);el('monitor-select').prepend(monitor);
    const item={button,name,status,option,monitor};nodes.set(job.id,item);return item;
  }
  function selectors(){
    const latest=new Map(),repeated=new Map();
    for(const j of jobs.values()){
      repeated.set(j.name,(repeated.get(j.name)||0)+1);
      if(j.status==='ready')latest.set(j.project_id||j.id,j.id);
    }
    for(const j of jobs.values()){
      j.superseded=j.status==='ready'&&latest.get(j.project_id||j.id)!==j.id;
      const n=nodes.get(j.id)||insertNode(j),text=label(j),name=j.name||'构建任务';
      if(n.name.textContent!==name)n.name.textContent=name;
      const caption=repeated.get(j.name)>1?'#'+j.order+' · '+text:text;
      if(n.status.textContent!==caption)n.status.textContent=caption;
      const description=name+' · '+text+' · #'+j.order;
      if(n.option.text!==description){n.option.text=description;n.monitor.text=description;n.button.title=description;}
      if(n.button.dataset.status!==j.status)n.button.dataset.status=j.status;
      const pressed=String(state.job===j.id);
      if(n.button.getAttribute('aria-pressed')!==pressed)n.button.setAttribute('aria-pressed',pressed);
    }
    put('job-count',String(jobs.size));el('job-select-row').hidden=!!state.project||jobs.size<2;
    el('task-list').hidden=!!state.project||jobs.size<2;el('monitor-select').hidden=jobs.size<2;
    if(state.job){el('job-select').value=state.job;el('monitor-select').value=state.job;}
  }
  function progress(id,job){
    const meter=el(id);
    if(Number.isFinite(job.progress)){if(!meter.hasAttribute('value')||meter.value!==job.progress)meter.value=job.progress;}
    else meter.removeAttribute('value');
  }
  function cancelButton(id,j){
    const btn=el(id);btn.hidden=!active(j);btn.disabled=!canStop(j)||!!j.sendingCancel;
    const text=j.sendingCancel||j.status==='cancelling'?'正在取消…':'取消构建';
    if(btn.textContent!==text)btn.textContent=text;
  }
  function monitor(j){
    const bar=el('build-monitor');bar.hidden=!j||dismissed===j.id||(state.view==='results'&&!state.project);
    if(bar.hidden)return;
    bar.dataset.status=j.status;put('monitor-name',j.name||'构建任务');put('monitor-state',label(j));
    const stage=j.connectionError||j.error||j.stage||label(j);put('monitor-stage',stage);el('monitor-stage').title=stage;
    progress('job-progress',j);put('monitor-percent',Number.isFinite(j.progress)?Math.round(j.progress)+'%':'等待进度');
    put('monitor-elapsed',shortTime(j.elapsed_s));cancelButton('cancel-job',j);
    el('dismiss-monitor').hidden=!!active(j);
  }
  function paintSelected(j){
    const live=active(j);put('selected-state',label(j));el('selected-meter').hidden=!live;
    put('selected-progress',live&&Number.isFinite(j.progress)?Math.round(j.progress)+'%':'');
    if(live)progress('selected-meter',j);
    const note=j.superseded?'工程已更新，可在任务列表中选择最近完成的版本。':j.detailError||j.connectionError||
      (j.status==='queued'?'轮到此任务时将自动开始。':j.status==='cancelling'?'正在停止该任务，可以继续查看其他任务。':
       j.status==='running'?shortTime(j.elapsed_s):j.status==='ready'?'正在读取构建文件…':
       j.elapsed_s>0?'运行用时 '+shortTime(j.elapsed_s):j.status==='error'?'本次构建没有可导出的成品。':'此任务在队列中已取消。');
    put('selected-note',note||'');cancelButton('cancel-selected-job',j);
    el('show-construction').hidden=!live;el('retry-detail').hidden=!j.detailError;
  }
  function geometryFor(j){
    if(geometry&&(geometry.id!==j?.id||!j)){geometry.abort.abort();geometry=null;}
    if(!j||!j.geometry_revision||j.loadedGeometry===j.geometry_revision||geometry)return;
    const pending={id:j.id,abort:new AbortController(),revision:j.geometry_revision};geometry=pending;
    request('/api/jobs/'+encodeURIComponent(j.id)+'/geometry',{signal:pending.abort.signal}).then(data=>{
      if(geometry!==pending||state.view!=='construction'||chosen()!==j||j.status!=='running')return;
      j.visual={...j.visual,request:j.request,live:{...j.visual?.live,...data}};j.loadedGeometry=pending.revision;
      construction.update(j);
    }).catch(()=>{}).finally(()=>{if(geometry===pending)geometry=null;});
  }
  async function detail(j){
    if(j.loadingDetail||j.hasDetail||j.detailError||j.superseded)return;
    j.loadingDetail=true;
    try{
      let data;
      try{data=await request('/api/jobs/'+encodeURIComponent(j.id),{signal:AbortSignal.timeout(15000)});}
      catch(error){
        if(error.status!==404||!j.project_id)throw error;
        const saved=await request('/api/projects/'+encodeURIComponent(j.project_id),{signal:AbortSignal.timeout(8000)});
        if(saved.revision_token&&saved.revision_token!==j.id)throw Error('工程已更新，请打开工程中的最新结果。');
        data={...saved,id:j.id,project_id:j.project_id,persisted:true};
      }
      if(jobs.get(j.id)!==j)return;
      merge(j,data);
      if(!j.request&&j.project_id){
        try{const p=await request('/api/projects/'+encodeURIComponent(j.project_id),{signal:AbortSignal.timeout(8000)});
          if(!p.revision_token||p.revision_token===j.id){j.request=p.request;j.revision_token=p.revision_token;}}
        catch{/* Imported results can be viewed without a saved recipe. */}
      }
      j.hasDetail=true;
    }catch(error){j.detailError=error.message;}
    finally{j.loadingDetail=false;if(state.view==='results'&&!state.project&&chosen()===j)renderJob();}
  }
  function paint(){
    selectors();const j=chosen();monitor(j);
    geometryFor(state.view==='construction'&&j?.status==='running'?j:null);
    if(state.view==='construction'){
      if(active(j))construction.update(j);else showView('results');
    }else if(state.view==='results'){
      renderJob();if(!state.project&&j?.status==='ready')detail(j);
    }
  }
  function select(id){
    if(!jobs.has(id))return;
    choose(id);state.project=null;showView(state.view==='construction'&&active(chosen())?'construction':'results');
  }
  function add(data,name,open=true){
    const j=entry(data);j.localMutation=++serial;
    if(data.request)j.request=data.request;
    if(data.visual&&(!j.status||active(j)))j.visual=data.visual;
    const alreadyReady=j.status==='ready';
    merge(j,{...data,name:data.name||name,status:data.status||'queued'});
    if(alreadyReady)onReady(j);
    if(open){choose(j.id);state.project=null;showView(active(j)?'construction':'results');}
    else {if(!state.job)choose(j.id);paint();}
    refresh();
  }
  async function cancel(j){
    if(!j||!canStop(j)||j.sendingCancel)return;
    j.sendingCancel=true;j.localMutation=++serial;paint();
    try{
      const data=await post('/api/jobs/'+encodeURIComponent(j.id)+'/cancel',{},AbortSignal.timeout(12000));
      merge(j,{...data,status:data.status||'cancelling'});
    }catch(error){notify(error.message);}
    finally{j.localMutation=++serial;j.sendingCancel=false;paint();refresh();}
  }
  function projectChanged(p){
    if(p.removed){
      removedProjects.add(p.id);
      for(const [id,j] of jobs){
        if((j.project_id||id)!==p.id)continue;
        jobs.delete(id);const n=nodes.get(id);
        n?.button.remove();n?.option.remove();n?.monitor.remove();nodes.delete(id);
      }
      if(!jobs.has(state.job))choose([...jobs.keys()].at(-1)||null);
      if(state.project?.id===p.id)state.project=null;
    }else{
      if(removedProjects.delete(p.id))refresh();
      names.set(p.id,p.name);
      for(const j of jobs.values())if((j.project_id||j.id)===p.id)j.name=p.name;
      if(state.project?.id===p.id)Object.assign(state.project,p);
    }
    try{sessionStorage.setItem('removed-build-projects',JSON.stringify([...removedProjects]));}catch{}
  }
  async function poll(){
    if(inFlight){again=true;return;}
    inFlight=true;const started=serial;let failed=false;
    try{
      const data=await request('/api/jobs',{signal:AbortSignal.timeout(10000)});
      for(const record of data.jobs){
        if(removedProjects.has(record.project_id||record.id))continue;
        const j=entry(record);
        if((j.localMutation||0)<=started)merge(j,record);
      }
      if(!state.job&&jobs.size)choose(jobs.has(preferred)?preferred:[...jobs.keys()].at(-1));
    }catch(error){failed=true;for(const j of jobs.values())if(active(j))j.connectionError=error.message;}
    finally{
      inFlight=false;paint();clearTimeout(timer);
      if(again){again=false;refresh();}
      else if(failed||[...jobs.values()].some(active))timer=setTimeout(poll,document.hidden||failed?2500:state.view==='construction'?450:850);
    }
  }
  function refresh(){clearTimeout(timer);if(inFlight){again=true;return;}timer=setTimeout(poll,0);}
  async function openInitial(id){
    try{const data=await request('/api/jobs/'+encodeURIComponent(id));add(data,data.name||'导入的模型');}
    catch{refresh();}
  }
  el('job-select').onchange=e=>select(e.target.value);
  el('monitor-select').onchange=e=>{choose(e.target.value);if(state.view==='construction')select(e.target.value);else paint();};
  el('monitor-details').onclick=()=>select(state.job);
  el('show-construction').onclick=()=>{if(active(chosen()))showView('construction');};
  el('cancel-job').onclick=el('cancel-selected-job').onclick=()=>cancel(chosen());
  el('retry-detail').onclick=()=>{const j=chosen();if(j){delete j.detailError;paint();}};
  el('dismiss-monitor').onclick=()=>{dismissed=state.job;paint();};
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh();});
  return {add,paint,paintSelected,refresh,openInitial,projectChanged};
}
