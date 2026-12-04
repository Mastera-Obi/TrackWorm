const el=id=>document.getElementById(id);
export const pointTypes={pit:{mark:'P',name:'维修区出生点'},start:{mark:'S',name:'Start 发车点'},hotspot:{mark:'H',name:'Hotspot 热点'}};

export function layoutPointEditor({state,map,setTool}){
  const rows=new Map();let points={};
  function paint(){
    for(const [key,row] of rows){
      const pos=points[key],selected=state.tool==='layout-'+key;
      row.output.textContent=pos?pos.map(v=>v.toFixed(5)).join(', '):key==='hotspot'?'未设置':'自动';
      row.place.textContent=selected?'取消选点':pos?'重新选点':'地图选点';
      row.place.setAttribute('aria-pressed',String(selected));row.clear.hidden=!pos;
      map()?.layoutPin(key,state.mode==='terrain'?null:pos);
    }
  }
  function set(key,pos){
    if(!Object.hasOwn(pointTypes,key))return;
    if(pos)points[key]=[...pos];else delete points[key];
    setTool('pan');
  }
  for(const [key,type] of Object.entries(pointTypes)){
    const row=document.createElement('div'),info=document.createElement('div'),title=document.createElement('strong'),output=document.createElement('small');
    title.textContent=type.name;info.append(title,output);
    const place=document.createElement('button'),clear=document.createElement('button');
    place.type=clear.type='button';place.className='small-btn';clear.className='text-btn';place.id='pick-layout-'+key;
    place.setAttribute('aria-label','在地图上设置'+type.name);clear.id='clear-layout-'+key;clear.textContent='清除';clear.setAttribute('aria-label','清除'+type.name);
    place.onclick=()=>setTool(state.tool==='layout-'+key?'pan':'layout-'+key);clear.onclick=()=>set(key,null);
    row.append(info,place,clear);el('layout-points').append(row);rows.set(key,{place,clear,output});
  }
  function read(){
    if(state.mode==='terrain')return {};
    const session=el('session-type').value,result={};
    if(session!=='auto')result.session_type=session;
    if(Object.keys(points).length)result.layout_points=structuredClone(points);return result;
  }
  function restore(settings={}){
    points={};
    for(const key of Object.keys(pointTypes)){
      const pos=settings.layout_points?.[key];
      if(Array.isArray(pos)&&pos.length===2&&pos.every(Number.isFinite))points[key]=[...pos];
    }
    el('session-type').value=['practice','timed'].includes(settings.session_type)?settings.session_type:'auto';paint();
  }
  return {paint,set,read,restore};
}
