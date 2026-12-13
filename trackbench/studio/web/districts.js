export function districtUI({el,map,setTool,touch,request,notify}){
  let zones=[],draft=null,seed=1,skip=new Set(),version=0;
  const type=el('zone-type'), density=el('district-density'), level=el('tree-filter'),track=el('asset-track');
  const names=Object.fromEntries([...type.options].map(o=>[o.value,o.text]));
  function paint(){
    map()?.zones(zones,draft);
    el('district-label').value=density.valueAsNumber===0?'关闭':density.valueAsNumber<35?'稀疏':density.valueAsNumber<70?'适中':'密集';
    el('district-seed').textContent='布局 '+seed;
    el('zone-edit').hidden=!draft;el('zone-start').disabled=!!draft;
    el('zone-finish').disabled=!draft||draft.points.length<3;type.disabled=!!draft;
    el('zone-note').textContent=draft?'已选 '+draft.points.length+' 点 · 地图上继续点选，完成后生效。':'分区只在生成范围内生效。房屋按街道和坡度估放。水面优先，留空区可排除误标。';
    const list=el('zone-list');list.replaceChildren();
    zones.forEach((z,i)=>{
      const row=document.createElement('div'),btn=document.createElement('button'),focus=document.createElement('button');
      row.className='zone-actions';btn.type=focus.type='button';btn.className=focus.className='text-btn';
      btn.textContent='移除';focus.textContent=(i+1)+' · '+names[z.kind]+'　'+z.points.length+' 点';
      btn.onclick=()=>{zones.splice(i,1);paint();touch()};
      focus.onclick=()=>{el('stage-map').click();map()?.focus(z.points[0],16)};
      row.append(focus,btn);list.append(row);
    });
  }
  function leave(){if(draft){draft=null;paint()}}
  el('controls-panel').addEventListener('pane-change',e=>{if(draft&&e.detail!=='land-pane')setTool('pan')});
  el('zone-start').onclick=()=>{
    if(!map())return;
    if(zones.length>=24){notify('每个项目最多 24 个分区');return}
    el('stage-map').click();setTool('zone');draft={kind:type.value,points:[]};paint();
  };
  el('zone-finish').onclick=()=>{if(!draft||draft.points.length<3)return;zones.push(draft);touch();setTool('pan')};
  el('zone-undo').onclick=()=>{draft?.points.pop();paint()};
  el('zone-cancel').onclick=()=>setTool('pan');
  el('reseed').onclick=()=>{seed=seed%9999+1;paint();touch()};
  density.oninput=paint;
  function add(p){
    if(!draft||draft.points.length>=96)return;
    const q=draft.points.at(-1);if(q&&map().distance(p,q)<.25)return;
    draft.points.push(p);paint();
  }
  function clear(preserve=false){
    version++;if(!preserve)skip.clear();
    el('tree-pick').hidden=!track.value||el('scenery-assets').value!=='auto';
    el('scan-trees').disabled=false;el('tree-grid').replaceChildren();el('tree-reject').textContent='';
    el('tree-summary').textContent=skip.size?'已排除 '+skip.size+' 个样本':'可查看高度、模型类型和原文件。点击不合适的树将其排除。';
  }
  async function scan(){
    const v=++version;
    el('scan-trees').disabled=true;el('tree-summary').textContent='正在检查网格和贴图…';
    try{
      const data=await request('/api/ac/tree-catalog?'+new URLSearchParams({track:track.value,level:level.value}));
      if(v!==version)return;
      const grid=el('tree-grid');grid.replaceChildren();
      const count=()=>{const n=data.trees.filter(t=>!skip.has(t.id)).length;
        el('tree-summary').textContent=(data.scanned||0)+' 个模型文件 · '+n+' / '+data.trees.length+' 个可用样本'+(n?'，点选可排除':'，将回退到内置植被')};
      el('tree-reject').textContent=Object.entries(data.excluded).map(([k,v])=>k+' · '+v).join('　');
      for(const t of data.trees){
        const b=document.createElement('button'),img=document.createElement('img'),h=document.createElement('b'),txt=document.createElement('small');
        b.type='button';img.src=t.thumbnail;img.alt=t.kind;h.textContent=t.height_m.toFixed(1)+' m';txt.textContent=t.kind;
        b.title=[t.file,t.name,t.family,t.cost+' 个面','筛选分 '+t.score+' / 100'].join(' · ');
        b.append(img,h,txt);b.setAttribute('aria-pressed',String(!skip.has(t.id)));
        b.onclick=()=>{if(skip.has(t.id))skip.delete(t.id);else skip.add(t.id);touch();b.setAttribute('aria-pressed',String(!skip.has(t.id)));count()};
        grid.append(b);
      }
      count();
    }catch(e){if(v===version)el('tree-summary').textContent=e.message}
    finally{if(v===version)el('scan-trees').disabled=false}
  }
  el('scan-trees').onclick=scan;
  track.addEventListener('change',()=>clear());level.onchange=()=>clear(true);
  el('scenery-assets').addEventListener('change',()=>clear(true));
  function restore(s){
    zones=structuredClone(s.zones||[]);seed=s.district_seed??1;draft=null;
    density.value=s.district_density??55;el('district').value=s.district||'auto';
    el('water').checked=s.water!==false;el('corner-fit').value=s.corner_fit||'auto';
    level.value=s.tree_filter||'balanced';skip=new Set(s.tree_skip||[]);clear(true);paint();
  }
  function read(){
    if(draft)throw Error('请完成或取消正在绘制的环境分区。');
    return {district:el('district').value,district_density:density.valueAsNumber,district_seed:seed,
      water:el('water').checked,corner_fit:el('corner-fit').value,zones:structuredClone(zones),
      tree_filter:level.value,tree_skip:track.value?[...skip]:[]};
  }
  restore({});
  return {add,paint,leave,restore,read};
}
