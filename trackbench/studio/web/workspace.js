const el=id=>document.getElementById(id);
const scriptExample='grade = 4 / 100\ncurrent["settings"]["road_profile"] = "smooth"\ncurrent["settings"]["max_grade"] = grade\nbuild(current)';
const media=matchMedia('(prefers-color-scheme: dark)');
function message(id,text,error=false){const box=el(id);box.textContent=text;box.classList.toggle('error',error);}
async function copyText(text){
  if(navigator.clipboard?.writeText){await navigator.clipboard.writeText(text);return;}
  const tmp=document.createElement('textarea');tmp.value=text;(document.querySelector('dialog[open]')||document.body).append(tmp);tmp.select();
  const ok=document.execCommand('copy');tmp.remove();if(!ok)throw new Error('复制失败，可选中代码后按 Ctrl+C。');
}
export function studioPreferences({request,post,readRecipe,getProjectId,getProjectName,submitRecipe,onAIJob,refreshLibrary,notify}){
  let pref={mode:null,theme:'system'},busyPref=false,recipeBase=null,editors={json:'',script:scriptExample},editorType='json';
  let fileProject=null,fileSerial=0,editorContext;
  let providers=[],aiPlan=null,aiBusy=false,skillLoaded=false,aiConfigLoaded=false;
  function paint(){
    const dark=pref.theme==='dark'||(pref.theme==='system'&&media.matches);document.documentElement.dataset.theme=dark?'dark':'light';
    document.documentElement.dataset.mode=pref.mode || 'standard';el('expert-tools').hidden=pref.mode!=='expert';el('expert-parameters').hidden=pref.mode!=='expert';
    el('agent-page').hidden=pref.mode!=='expert';el('theme-pref').value=pref.theme;el('prefs-close').hidden=!pref.mode;
    for(const b of document.querySelectorAll('[data-experience]'))b.setAttribute('aria-pressed',String(b.dataset.experience===pref.mode));
  }
  async function savePref(next,close){
    if(busyPref)return;busyPref=true;const old=pref;pref={...pref,...next};paint();message('pref-message','正在保存设置…');
    for(const n of document.querySelectorAll('[data-experience],#theme-pref'))n.disabled=true;
    try{const saved=await post('/api/preferences',pref);pref={...pref,...saved};paint();message('pref-message','');if(close)el('workspace-dialog').close();}
    catch(e){pref=old;paint();message('pref-message',e.message,true);}
    finally{busyPref=false;for(const n of document.querySelectorAll('[data-experience],#theme-pref'))n.disabled=false;}
  }
  function modeDialog(){paint();el('workspace-dialog').showModal();}
  function setRecipeMode(value){
    editors[editorType]=el('recipe-code').value;editorType=value;el('recipe-code').value=editors[value];
    el('recipe-help').textContent=value==='script'?'脚本以载入的配方 current 为基础，支持变量、四则运算、列表、字典和 build(current)。':'可编辑选区顶点、走线点顺序、路面材质、地形范围和导出格式。';
    message('recipe-status','');
  }
  async function loadRecipe(){
    try{const recipe=await readRecipe();if(!recipe)throw new Error('此工程没有地图配方。可从地图编辑页载入设置，或输入完整 JSON。');recipeBase=recipe;editors.json=JSON.stringify(recipeBase,null,2);if(editorType==='json')el('recipe-code').value=editors.json;
      message('recipe-status',editorType==='script'?'已载入地图设置为 current，脚本内容保留。':'已载入当前地图设置。');}
    catch(e){message('recipe-status',e.message,true);}
  }
  async function validate(build){
    const buttons=[el('validate-recipe'),el('submit-recipe')];buttons.forEach(b=>b.disabled=true);
    try{
      let body;if(editorType==='script'){const base=recipeBase || await readRecipe();body={recipe:base,code:el('recipe-code').value};}
      else{try{body={recipe:JSON.parse(el('recipe-code').value)};}catch(e){throw new Error('JSON 格式有误。'+e.message);}}
      message('recipe-status','正在验证…');const result=await post('/api/recipe/validate',body);
      if(!result.valid)throw new Error(result.message||'参数未通过验证。');
      if(build){await submitRecipe(result.recipe);el('expert-dialog').close();}else message('recipe-status','代码验证通过，可以构建。');
    }catch(e){message('recipe-status',e.message,true);}finally{buttons.forEach(b=>b.disabled=false);}
  }
  async function loadAI(){
    if(aiConfigLoaded)return;
    try{const data=await request('/api/ai/config');providers=data.providers || [];el('ai-provider').replaceChildren(...providers.map(p=>new Option(p.label,p.id)));
      el('ai-provider').value=data.provider || providers[0]?.id || '';el('ai-url').value=data.base_url || '';el('ai-model').value=data.model || '';
      el('ai-key').value='';el('ai-key').placeholder=data.has_key?'已配置密钥，留空保留':'输入密钥';
      el('ai-remember-option').hidden=!data.can_remember;
      el('ai-session-note').hidden=!!data.can_remember;
      el('ai-remember').checked=!!(data.can_remember && data.remember);
      aiConfigLoaded=true;
    }catch(e){message('ai-status',e.message,true);}
  }
  async function loadFiles(){
    const id=getProjectId();el('ai-context').textContent=id?'当前工程 · '+(getProjectName() || '已选择工程'):'当前未选择已保存工程';el('ai-open-work').hidden=!id;if(fileProject===id&&el('ai-files').childElementCount)return;
    fileProject=id;const sequence=++fileSerial;el('ai-files').replaceChildren();el('attachment-count').textContent='0';
    if(!id){el('ai-files').textContent='打开已保存的工程后可选择文件。';return;}
    try{const data=await request('/api/ai/files?project_id='+encodeURIComponent(id));if(sequence!==fileSerial)return;
      for(const f of data.files||[]){const label=document.createElement('label'),box=document.createElement('input');label.className='inline-check';box.type='checkbox';box.value=f.path;
        box.onchange=()=>{const selected=el('ai-files').querySelectorAll('input:checked').length;if(selected>6){box.checked=false;message('ai-status','每次最多选择六个工程文件。',true);return;}el('attachment-count').textContent=String(selected);planClear();};label.append(box,document.createTextNode(f.path+' · '+(f.size<1024?f.size+' B':Math.ceil(f.size/1024)+' KB')));el('ai-files').append(label);}
      if(!el('ai-files').childElementCount)el('ai-files').textContent='这个工程暂时没有可选文件。';
    }catch(e){if(sequence===fileSerial)el('ai-files').textContent=e.message;}
  }
  function tab(which){
    for(const b of document.querySelectorAll('[data-expert-tab]'))b.setAttribute('aria-pressed',String(b.dataset.expertTab===which));
    el('recipe-panel').hidden=which!=='recipe';el('ai-panel').hidden=which!=='ai';
    if(which==='ai'){loadAI();loadFiles();}
  }
  async function aiTask(messageText,action){
    if(aiBusy)return;aiBusy=true;const buttons=['ai-save','ai-test','ai-plan','ai-apply'];
    buttons.forEach(id=>el(id).disabled=true);message('ai-status',messageText);
    try{await action();}catch(e){message('ai-status',e.message,true);}finally{aiBusy=false;buttons.forEach(id=>el(id).disabled=false);}
  }
  function planClear(){aiPlan=null;el('ai-review').hidden=true;}
  function describeAction(action){
    if(typeof action==='string')return action;
    const labels={write_file:'写入工程文件',scatter:'重新布置植被',build:'构建赛道',build_project:'构建工程',rename:'重命名工程',rename_project:'重命名工程',archive:'归档工程',archive_project:'归档工程',edit_plants:'修改植被',save_draft:'保存工程草稿',update_recipe:'更新工程配方'};
    const entry=document.createElement('details'),summary=document.createElement('summary'),code=document.createElement('pre');summary.textContent=action.label||action.description||labels[action.type||action.action]||action.type||action.action||'查看修改内容';code.textContent=JSON.stringify(action,null,2);entry.append(summary,code);return entry;
  }
  el('workspace-options').onclick=modeDialog;el('prefs-close').onclick=()=>el('workspace-dialog').close();
  el('workspace-dialog').addEventListener('cancel',e=>{if(!pref.mode||busyPref)e.preventDefault();});
  for(const b of document.querySelectorAll('[data-experience]'))b.onclick=()=>savePref({mode:b.dataset.experience},true);
  el('theme-pref').onchange=e=>savePref({theme:e.target.value},false);media.addEventListener('change',paint);
  el('expert-tools').onclick=async()=>{el('expert-dialog').showModal();tab('recipe');const context=getProjectId();if(editorContext!==context){editorContext=context;recipeBase=null;editors.json='';if(editorType==='json')el('recipe-code').value='';planClear();}if(!el('recipe-code').value || (editorType==='json'&&el('recipe-code').value===JSON.stringify(recipeBase,null,2)) || editorType==='script')await loadRecipe();};
  el('expert-close').onclick=()=>el('expert-dialog').close();el('recipe-type').onchange=e=>setRecipeMode(e.target.value);
  for(const b of document.querySelectorAll('[data-expert-tab]'))b.onclick=()=>tab(b.dataset.expertTab);
  el('load-recipe').onclick=loadRecipe;el('copy-recipe').onclick=()=>copyText(el('recipe-code').value).then(()=>message('recipe-status','代码已复制。')).catch(e=>message('recipe-status',e.message,true));
  el('validate-recipe').onclick=()=>validate(false);el('submit-recipe').onclick=()=>validate(true);
  el('ai-provider').onchange=()=>{const p=providers.find(p=>p.id===el('ai-provider').value);if(p){el('ai-url').value=p.base_url||'';el('ai-model').value=p.model||'';el('ai-key').value='';el('ai-key').placeholder='输入此服务使用的密钥';}planClear();};
  el('ai-save').onclick=()=>aiTask('正在保存服务连接…',async()=>{
    const data={provider:el('ai-provider').value,base_url:el('ai-url').value.trim(),model:el('ai-model').value.trim(),remember:el('ai-remember').checked};
    if(el('ai-key').value)data.api_key=el('ai-key').value;
    await post('/api/ai/config',data);el('ai-key').value='';aiConfigLoaded=false;await loadAI();planClear();message('ai-status','连接设置已保存。');
  });
  el('ai-test').onclick=()=>aiTask('正在测试连接…',async()=>{const data=await post('/api/ai/test',{});message('ai-status',data.message || '连接测试完成。');});
  el('ai-instruction').oninput=planClear;
  el('ai-plan').onclick=()=>aiTask('正在向所选服务请求方案…',async()=>{
    planClear();const instruction=el('ai-instruction').value.trim();if(!instruction)throw new Error('请先填写希望 AI 修改的内容。');
    const project_id=getProjectId();let recipe;try{recipe=await readRecipe();}catch{/* The saved project or instruction can supply its own context. */}const files=[...el('ai-files').querySelectorAll('input:checked')].map(box=>box.value);const data=await post('/api/ai/plan',{instruction,...(project_id?{project_id}:{}),...(recipe?{recipe}:{}),files});
    aiPlan=data.id;el('ai-summary').textContent=data.message||'';el('ai-actions').replaceChildren();
    for(const a of data.actions||[]){const li=document.createElement('li');li.append(describeAction(a));el('ai-actions').append(li);}
    el('ai-apply').hidden=!aiPlan||!data.actions?.length;el('ai-review').hidden=false;message('ai-status','方案已返回。');
  });
  el('ai-apply').onclick=()=>aiTask('正在应用已确认的方案…',async()=>{
    if(!aiPlan)return;const data=await post('/api/ai/apply',{id:aiPlan});planClear();refreshLibrary();
    const job=data.job||data.results?.find(r=>r.job)?.job;message('ai-status',data.message || '已应用修改。');
    fileProject=null;loadFiles();if(job?.id){el('expert-dialog').close();onAIJob(job);}
  });
  el('ai-skill-details').ontoggle=async()=>{if(!el('ai-skill-details').open||skillLoaded)return;try{const data=await request('/api/ai/skill');el('ai-skill').textContent=[data.skill,data.prompt].filter(Boolean).join('\n\n');skillLoaded=true;}catch(e){message('ai-status',e.message,true);}};
  el('ai-open-work').onclick=()=>aiTask('正在打开工程文件夹…',async()=>{await post('/api/ai/open-workspace',{project_id:getProjectId()});message('ai-status','已打开工程文件夹。');});
  el('copy-skill').onclick=()=>copyText(el('ai-skill').textContent).then(()=>message('ai-status','Skill 与提示词已复制。')).catch(e=>message('ai-status',e.message,true));
  el('recipe-help').textContent='可编辑路线端点、模型内容、材质、采样间距和导出格式。';
  return {async init(){try{pref={...pref,...await request('/api/preferences')};paint();if(!pref.mode)modeDialog();}catch(e){paint();notify('未能读取工作台偏好。'+e.message);}}};
}
