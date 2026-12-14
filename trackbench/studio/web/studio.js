const id=k=>document.getElementById(k);
const checked=k=>id(k).checked;
const val=k=>id(k).value;

export function setupStudio(resizeMap){
  const view=id('map-view'), stage=id('model-lab'), panel=id('controls-panel'), prefs=id('workspace-dialog');
  const canvas=document.createElement('canvas');
  canvas.tabIndex=0;
  canvas.setAttribute('aria-label','三维参数样段。方向键旋转，加减键缩放，Home 复位。');
  const error=document.createElement('p');
  error.className='render-problem';
  error.textContent='三维样段需要 WebGL 2。地图编辑与构建仍可用。';
  let engine,loading,unavailable=false;
  const hero={width:8,grade:.135,land:true,trees:true,rail:true,mode:'terrain',paint:true,
    kit:true,crown:.02,ground:'grass',road:'asphalt',density:83,spread:'balanced',hero:true};
  function model(){
    const terrainOnly=id('include-terrain').disabled;
    const mode=val('road-profile');
    const width=Number(val('road-width'))||Math.max(Number(val('drive-width-min')),
      {auto:10,urban:14,rural:7,mountain:val('width-compensation')?7*Number(val('width-compensation')):8.4+Number(val('mountain-bias'))}[val('road-environment')]||10);
    const calibrated=val('road-environment')==='mountain'&&!val('road-width')&&!val('width-compensation');
    return {width:Math.min(30,width),calibrated,grade:mode==='smooth'?(Number(val('max-grade'))||8)/100:Number(val('terrain-grade'))/100,
      land:checked('include-terrain'),trees:checked('vegetation'),rail:checked('guardrails'),mode,
      paint:val('road-markings')!=='off',kit:checked('roadside-kit'),crown:Number(val('road-crown'))/100,
      ground:val('ground-material'),road:val('road-material'),density:Number(val('map-density')),spread:val('map-distribution'),terrainOnly};
  }
  function render(){
    const opts=model(),automatic=!val('road-width');
    const bias=Number(val('mountain-bias')), mountain=val('road-environment')==='mountain';
    id('mountain-choice').hidden=!mountain;
    for(const button of panel.querySelectorAll('[data-bias]')){
      button.setAttribute('aria-pressed',String(opts.calibrated&&Number(button.dataset.bias)===bias));
    }
    const width=Number(val('road-width'))||Math.max(opts.width,Number(val('drive-width-min')));
    const diff=Math.round((width-8.4)*100)/100;
    id('scale-size').textContent=(automatic?'主路示例 ':'全线 ')+Number(width.toFixed(2))+' m';
    id('scale-compare').textContent=diff?'比标准'+(diff>0?'宽 ':'窄 ')+Math.abs(diff)+' m':'标准宽度';
    const cut=panel.querySelector('.scale-cut');
    const px=100/Math.max(18,width+1), line=opts.calibrated?.7:.3;
    for(const [name,size] of Object.entries({road:width,ref:8.4,car:1.86,offset:width>=4.5?(width-2*line)/4:0})){
      cut.style.setProperty('--'+name,px*size+'%');
    }
    cut.style.setProperty('--inside',100*Math.max(.2,width-2*line)/width+'%');
    cut.classList.toggle('single',width<4.5);
    cut.classList.toggle('bare',!opts.paint);
    id('mountain-note').textContent='蓝线为标准 · 车宽 1.86 m · '+
      (opts.calibrated?'分段估宽，标宽优先':automatic?'实际宽度随路段变化':'分段校准优先');
    id('live-width').value=opts.width;
    id('width-auto').disabled=automatic;
    id('live-width-text').textContent=automatic?'自动':Number(val('road-width'))+' m';
    id('sample-state').textContent=opts.terrainOnly?'地形示意':
      (automatic?'参考宽度 ':'全线宽度 ')+opts.width+' m'+(Number(val('road-width'))>30?' · 显示上限':'');
    for(const b of stage.querySelectorAll('[data-toggle]')){
      const field=b.dataset.toggle;
      b.hidden=opts.terrainOnly&&field!=='vegetation';
      b.disabled=field==='roadside-kit'&&!opts.land;
      b.setAttribute('aria-pressed',String(field==='road-markings'?opts.paint:checked(field)));
    }
    const parent=prefs.open?id('hero-holder'):stage.hidden?null:id('model-holder');
    if(!parent)return;
    if(unavailable){parent.replaceChildren(error);return}
    if(canvas.parentNode!==parent){
      parent.append(canvas);
      engine?.reset();
    }
    if(engine){engine.set(prefs.open?hero:opts);return}
    loading??=import('./diorama.js').then(({createLab})=>{
      engine=createLab(canvas);
      canvas.dataset.ready='true';
      render();
    }).catch(e=>{
      console.warn('3D sample',e);unavailable=true;id('orbit-help').hidden=true;
      render();
    });
  }
  function setField(k,value){
    const field=id(k);
    if(field.type==='checkbox')field.checked=value;
    else field.value=value;
    for(const ev of ['input','change'])field.dispatchEvent(new Event(ev,{bubbles:true}));
  }
  // Orthographic projection gives the exact screen displacement per metre.
  // Freeze the axis during a drag so a redraw can't feed back into the input.
  const grip=id('edge-grip');
  let axis,drag;
  canvas.addEventListener('projection',({detail})=>{
    axis=detail;
    const {x,y,dx,dy}=axis, length=Math.hypot(dx,dy),width=model().width;
    grip.hidden=id('design-pane').hidden||id('include-terrain').disabled||length<.5||width<2||width>26;
    if(grip.hidden)return;
    grip.style.left=x+44*dx/length+'px';
    grip.style.top=y+44*dy/length+'px';
    grip.style.setProperty('--direction',Math.atan2(dy,dx)+'rad');
    grip.setAttribute('aria-valuenow',width);
    grip.setAttribute('aria-valuetext',id('sample-state').textContent);
    grip.querySelector('span').textContent=width+' m';
  });
  function adjust(width){
    const v=Math.max(2,Math.min(26,Math.round(width*10)/10));
    if(Number(val('road-width'))!==v)setField('road-width',v);
  }
  grip.onpointerdown=e=>{
    if(!e.isPrimary||e.button!==0||!axis)return;
    drag={...axis,start:model().width,x0:e.clientX,y0:e.clientY};
    grip.setPointerCapture(e.pointerId);
  };
  grip.onlostpointercapture=()=>drag=null;
  grip.onpointermove=e=>{
    if(!drag||!grip.hasPointerCapture(e.pointerId))return;
    const {x0,y0,dx,dy,start}=drag;
    if(Math.hypot(e.clientX-x0,e.clientY-y0)>2||drag.moved){
      drag.moved=true;
      adjust(start+((e.clientX-x0)*dx+(e.clientY-y0)*dy)/(dx*dx+dy*dy));
    }
  };
  grip.onkeydown=e=>{
    const d={ArrowLeft:-1,ArrowDown:-1,ArrowRight:1,ArrowUp:1}[e.key];
    if(d)adjust(model().width+d*(e.shiftKey?1:.1));
    else if(e.key==='Home')setField('road-width','');
    else return;
    e.preventDefault();
  };
  function switchStage(on){
    stage.hidden=!on;
    view.classList.toggle('sample-open',on);
    id('stage-lab').setAttribute('aria-pressed',String(on));
    id('stage-map').setAttribute('aria-pressed',String(!on));
    for(const n of view.children)if(n!==stage&&!n.classList.contains('stage-switch'))n.inert=on;
    render();
    if(!on)requestAnimationFrame(resizeMap);
  }
  id('stage-map').onclick=()=>switchStage(false);
  id('stage-lab').onclick=()=>switchStage(true);
  id('open-lab').onclick=()=>panel.querySelector('[data-pane=design-pane]').click();
  id('sample-top').onclick=()=>engine?.top();
  id('sample-reset').onclick=()=>engine?.reset();
  id('sample-in').onclick=()=>engine?.scale(1.18);
  id('sample-out').onclick=()=>engine?.scale(1/1.18);
  for(const b of stage.querySelectorAll('[data-toggle]'))b.onclick=()=>{
    const key=b.dataset.toggle;
    setField(key,key==='road-markings'?(val(key)==='off'?'auto':'off'):!checked(key));
  };
  for(const b of panel.querySelectorAll('[data-bias]'))b.onclick=()=>{
    setField('road-width','');
    setField('width-compensation','');
    setField('mountain-bias',b.dataset.bias);
  };
  id('live-width').oninput=e=>setField('road-width',e.target.value);
  id('width-auto').onclick=()=>setField('road-width','');
  panel.addEventListener('pane-change',e=>switchStage(e.detail==='design-pane'||e.detail==='land-pane'));
  panel.addEventListener('input',render);
  panel.addEventListener('change',render);
  panel.addEventListener('click',()=>queueMicrotask(render));
  new MutationObserver(render).observe(prefs,{attributes:true,attributeFilter:['open']});
  new MutationObserver(render).observe(id('include-terrain'),{attributes:true,attributeFilter:['disabled']});
  id('fold-panel').onclick=()=>{
    const folded=panel.classList.toggle('folded');
    panel.parentElement.classList.toggle('no-panel',folded);
    const b=id('fold-panel');
    b.setAttribute('aria-expanded',String(!folded));
    b.title=folded?'展开参数面板':'收起参数面板';b.setAttribute('aria-label',b.title);
    requestAnimationFrame(resizeMap);
  };
  document.addEventListener('keydown',e=>{
    if(document.querySelector('dialog[open]')||view.hidden||e.ctrlKey||e.metaKey||e.altKey||e.target.closest('input,select,textarea,[contenteditable]'))return;
    if(e.key==='Escape'&&!stage.hidden)switchStage(false);
    if(e.key==='/'&&stage.hidden){e.preventDefault();id('map-query').focus();}
  });
  const service=id('service-state'), status=service.parentElement;
  const sync=()=>status.title=service.textContent;
  new MutationObserver(sync).observe(service,{childList:true,subtree:true});sync();
  // Keep the full help available at the exact control it explains.
  for(const key of ['drive-width-help','scenery-assets-help','blend-help','width-compensation-help','grade-help']){
    const note=id(key);if(!note)continue;
    const label=note.closest('label');
    const wrap=document.createElement('details');
    wrap.className='inline-help'+(note.classList.contains('road-param')?' road-param':'');
    const summary=document.createElement('summary');
    summary.textContent=({ 'drive-width-help':'如何估算路宽','scenery-assets-help':'素材来源','road-profile-hint':'高程模式说明','terrain-grade-note':'修坡原理','blend-help':'过渡距离','width-compensation-help':'宽度补偿','grade-help':'纵坡设置'})[key];
    wrap.append(summary);
    if(label){label.after(wrap);wrap.classList.add('road-param')}else note.before(wrap);
    wrap.append(note);
  }
  render();
}
