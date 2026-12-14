// Preserve exact values loaded from saved recipes until a person moves the slider.
const scales={
  'drive-width-min':[0,18,.5,'米',6], 'road-width':[1.4,26,.1,'米',8.4],
  'road-spacing':[1,12,.5,'米',3], 'terrain-spacing':[1,80,1,'米',24],
  'road-crown':[0,8,.1,'%',0], 'road-offset':[-3,3,.05,'米',0],
  'drain-width':[.3,4,.1,'米',1], 'drain-depth':[0,1.5,.05,'米',0],
  'width-compensation':[1,1.6,.01,'倍',1.1], 'max-grade':[0,30,1,'米',8],
  'smoothing':[0,150,1,'米',42], 'side-blend':[0,120,1,'米',32],
  'scene-padding':[10,2000,10,'米',100], 'network-padding':[10,2000,10,'米',100],
  'corridor-radius':[1,200,1,'米',150], 'corridor-threshold':[.5,50,.5,'公里',10]
};
export function setupSliders(){
  const sync=[];
  for(const [key,[min,max,step,unit,fallback]] of Object.entries(scales)){
    const field=document.getElementById(key), label=field.closest('label');
    const name=label.textContent.trim().replace(/（.*?）/g,'');
    const range=document.createElement('input'),out=document.createElement('output'),reset=document.createElement('button');
    const row=document.createElement('div'),head=document.createElement('div'),title=document.createElement('span');
    title.textContent=name;row.className='tune';head.className='tune-head';
    range.type='range';range.id=key+'-dial';range.step=step;range.setAttribute('aria-label',name);
    const help=field.getAttribute('aria-describedby');if(help)range.setAttribute('aria-describedby',help);
    reset.type='button';reset.textContent=field.defaultValue||field.required?'重置':'自动';reset.className='text-btn';
    reset.setAttribute('aria-label',name+'恢复默认');
    head.append(title,out,reset);row.append(head,range);
    label.replaceChildren(row,field);
    label.classList.add('dial-wrap');
    field.setAttribute('aria-label',name+'精确值');field.hidden=true;
    function write(v){
      field.value=v;for(const event of ['input','change'])field.dispatchEvent(new Event(event,{bubbles:true}));
    }
    range.oninput=()=>write(range.value);
    reset.onclick=e=>{e.preventDefault();write(field.defaultValue||(field.required?fallback:''));};
    sync.push(()=>{
      const value=field.value===''?fallback:field.valueAsNumber;
      range.min=Math.min(min,value);range.max=Math.max(max,value);range.value=value;
      const text=field.value===''?'自动':key==='max-grade'&&value===0?'不设上限':value+' '+unit;
      out.value=text;range.setAttribute('aria-valuetext',text);
      range.disabled=reset.disabled=field.disabled;
      label.classList.toggle('not-used',field.disabled);
    });
  }
  const refresh=()=>sync.forEach(f=>f());
  for(const event of ['change','input','pane-change','click'])document.getElementById('controls-panel').addEventListener(event,()=>queueMicrotask(refresh));
  document.addEventListener('sync-sliders',refresh);
  refresh();
}
