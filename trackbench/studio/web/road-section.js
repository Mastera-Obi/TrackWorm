const el=id=>document.getElementById(id);
const fields={'road-crown':['road_crown_pct',0],'road-offset':['road_offset',0],'drain-width':['drain_width',1],'drain-depth':['drain_depth',0]};
const trim=n=>String(Number(n.toFixed(3)));
const line=points=>points.map(([x,y],i)=>(i?'L':'M')+x.toFixed(2)+' '+y.toFixed(2)).join(' ');

export function roadSectionEditor(){
  function value(id,fallback){const number=el(id).valueAsNumber;return Number.isFinite(number)?number:fallback;}
  function paint(){
    const inputs=Object.entries(fields),invalid=inputs.some(([id])=>!el(id).validity.valid);
    const forced=value('road-width',0),floor=value('drive-width-min',0);
    const samples={auto:10,urban:14,rural:7,mountain:el("width-compensation").value?7*value("width-compensation",1):8.4+Number(el("mountain-bias").value)},width=forced>0?forced:Math.max(samples[el('road-environment').value]||10,floor);
    const crown=value('road-crown',0),offset=value('road-offset',0);
    const terrain=el('include-terrain').checked,legacy=el('road-profile').value==='legacy';
    const depth=terrain?Math.max(0,value('drain-depth',0)):0,drain=depth?Math.max(.3,value('drain-width',1)):0;
    const blend=Math.max(0,value('side-blend',32)),transition=el('side-transition').value;
    const half=width/2,drop=half*crown/100,scale=145/(half+2.5+drain);
    // The centre is the design height. Each road edge drops by half-width × crossfall.
    const vScale=Math.min(23,50/Math.max(1,Math.abs(offset),Math.abs(offset-drop-depth)));
    const centerY=78-offset*vScale,edgeY=centerY+drop*vScale,ditchY=edgeY+depth*vScale;
    const halfPx=half*scale,shoulderPx=2.5*scale,drainPx=drain*scale;
    const side=direction=>{
      const deckEdge=210+direction*halfPx,near=deckEdge+direction*shoulderPx,end=near+direction*drainPx;
      const p=[[deckEdge,edgeY],[near,edgeY]];
      if(drain)p.push([near+direction*drainPx/2,ditchY],[end,edgeY]);
      const outside=direction<0?91:61;
      const span=blend===0?0:Math.max(2,Math.min(52,blend*1.6));
      for(let i=1;i<=16;i++){
        const t=i/16,mix=transition==='linear'?t:transition==='steep'?t*t:t*t*(3-2*t);
        p.push([end+direction*span*t,edgeY+(outside-edgeY)*mix]);
      }
      p.push([direction<0?12:408,outside]);return p;
    };
    const deck=[[210-halfPx,edgeY],[210,centerY],[210+halfPx,edgeY]],left=side(-1).reverse(),right=side(1);
    const ground=[...left,...deck,...right],showGround=terrain&&!legacy;
    el('section-earth').setAttribute('d',showGround?line(ground)+' L408 140 L12 140Z':'');
    el('section-ground').setAttribute('d',showGround?line(ground):'');
    el('section-deck').setAttribute('d',line(deck));
    const x1=210-halfPx,x2=210+halfPx;
    el('section-width-line').setAttribute('d','M'+x1+' 20v8m0-4H'+x2+'m0-4v8');
    el('section-width-label').textContent=(forced>0?'指定总宽 ':'示意总宽 ')+trim(width)+' m';
    el('section-caption').textContent=(forced>0?'按手动总宽绘制。':'自动路宽会按每段道路计算，此处仅展示示例宽度。')+'图中纵向放大，路侧过渡横向压缩。';
    const details=['中心比路边高 '+trim(drop)+' 米',offset<0?'路面中心下调 '+trim(-offset)+' 米':'路面中心抬高 '+trim(offset)+' 米',
      !terrain?'当前仅生成道路':depth?'两侧各有 '+trim(drain)+' 米宽、'+trim(depth)+' 米深的排水沟':'侧沟深度为 0，当前关闭'];
    if(legacy)details.push('旧版地形跟随工程需切换道路高程模式才能应用横断面');
    if(el('transverse-markings').checked)details.push(el('road-material').value==='gravel'?'碎石路面跳过减速标线':'横向标线与路面齐平');
    const summary=invalid?'请检查输入范围。':details.join(' · ')+'。';
    el('section-summary').textContent=summary;el('section-desc').textContent=el('section-width-label').textContent+'。'+summary;
  }
  function read(){
    const result={};
    for(const [id,[key,fallback]] of Object.entries(fields)){
      const input=el(id);
      if(!input.validity.valid){el('advanced').open=true;input.reportValidity();throw Error('请检查道路横断面参数。');}
      const n=value(id,fallback);if(n!==fallback)result[key]=n;
    }
    const transition=el('side-transition').value;
    if(transition!=='smooth')result.side_transition=transition;
    if(el('transverse-markings').checked)result.transverse_markings=true;
    return result;
  }
  function restore(settings={}){
    for(const [id,[key,fallback]] of Object.entries(fields))el(id).value=settings[key]??fallback;
    el('side-transition').value=settings.side_transition||'smooth';el('transverse-markings').checked=!!settings.transverse_markings;paint();
  }
  for(const id of [...Object.keys(fields),'road-width','road-environment','mountain-bias','width-compensation','drive-width-min','side-blend','side-transition','transverse-markings','include-terrain','road-material','road-profile']){
    el(id).addEventListener('input',paint);
  }
  paint();return {read,restore,paint};
}
