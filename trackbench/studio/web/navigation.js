const el=id=>document.getElementById(id);
const same=(a,b)=>a&&b&&a[0]===b[0]&&a[1]===b[1];

// Return the control-point interval closest to the map click.
export function nearestInterval(points,pos){
  const cosine=Math.cos(pos[0]*Math.PI/180);let best=Infinity,index=0;
  for(let i=1;i<points.length;i++){
    const a=points[i-1],b=points[i],x=(a[1]-pos[1])*cosine,y=a[0]-pos[0];
    const dx=(b[1]-a[1])*cosine,dy=b[0]-a[0];
    const t=Math.max(0,Math.min(1,-(x*dx+y*dy)/(dx*dx+dy*dy||1)));
    const d=(x+t*dx)**2+(y+t*dy)**2;
    if(d<best){best=d;index=i-1;}
  }
  return index;
}

export function navigationEditor({state,map,setTool,pointValue,planRoute,notify}){
  let vias=[];
  const points=()=>[state.points.a?.pos,...vias.map(p=>p.pos),state.points.b?.pos].filter(Boolean);
  function paint(show=true){
    const list=el('nav-vias');list.replaceChildren();map()?.viaPins(show?vias.map(v=>v.pos):[]);
    for(const [i,v] of vias.entries()){
      const row=document.createElement('li');
      function action(label,title,callback,disabled=false){
        const btn=document.createElement('button');btn.type='button';btn.textContent=label;
        btn.title=title;btn.setAttribute('aria-label',title);btn.onclick=callback;btn.disabled=disabled;row.append(btn);return btn;
      }
      const value=v.name||v.pos.map(n=>n.toFixed(5)).join(', ');
      action((i+1)+' · '+value,'定位途经点 '+(i+1),()=>map()?.focus(v.pos)).className='via-name';
      action('↑','上移途经点 '+(i+1),()=>reorder(i,i-1),i===0);
      action('↓','下移途经点 '+(i+1),()=>reorder(i,i+1),i===vias.length-1);
      action('删除','删除途经点 '+(i+1),()=>{vias.splice(i,1);changed();});list.append(row);
    }
  }
  function changed(){setTool('pan');paint();planRoute();}
  function reorder(i,j){[vias[i],vias[j]]=[vias[j],vias[i]];changed();}
  function add(pos,name=null,nearest=false){
    if(vias.length>=64){notify('最多支持 64 个途经点。');return;}
    const index=nearest&&state.points.a&&state.points.b?nearestInterval(points(),pos):vias.length;
    vias.splice(index,0,{pos,name});changed();
  }
  function move(i,pos){if(vias[i]){vias[i]={pos};changed();}}
  function restore(raw=[]){vias=raw.filter(Array.isArray).map(pos=>({pos:[...pos]}));}
  function fromManual(pins){
    const known=[state.points.a,...vias,state.points.b].filter(Boolean),find=pos=>known.find(v=>same(v.pos,pos))||{pos};
    const first=pins[0],last=pins.length>1?pins.at(-1):null;
    pointValue('a',first?find(first):null);pointValue('b',last?find(last):null);
    vias=pins.slice(1,-1).map(find);
  }
  el('add-via').onclick=()=>setTool(state.tool==='via'?'pan':'via');
  return {paint,add,move,points,restore,fromManual,waypoints:()=>vias.map(v=>[...v.pos]),reverse:()=>{vias.reverse();paint();}};
}
