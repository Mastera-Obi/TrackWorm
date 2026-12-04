const modes = {
  terrain:'沿道路中心线读取地形海拔，保留爬升和下降。桥面与洞内高度按两端估算。',
  smooth:'沿路线平滑并限制纵坡，适合简化起伏。',
  flat:'普通地面道路统一到一个海拔，适合水平练习场地。',
  legacy:'此工程使用旧版高程算法。'
};

export function elevationControls(el) {
  const profile=el('road-profile'), file=el('survey-file'), clear=el('survey-clear');
  let observations=[];
  function paint() {
    el('road-profile-hint').textContent=modes[profile.value]||'';
    for(const id of ['smoothing','max-grade']) el(id).disabled=profile.value!=='smooth';
    clear.hidden=!observations.length;
    el('survey-hint').textContent=observations.length?'已载入 '+observations.length+' 个实测点，构建后与路面剖面对照。':'可选 GPX 或 CSV，CSV 每行为纬度、经度、海拔米。';
  }
  profile.addEventListener('change',paint);
  clear.onclick=()=>{observations=[];file.value='';paint();};
  file.onchange=async()=>{
    const input=file.files[0];
    if(!input)return;
    try{
      if(input.size>8*1024*1024)throw Error('请选择 8 MiB 以内的轨迹文件。');
      const content=await input.text();
      let rows;
      if(/\.gpx$/i.test(input.name)){
        const doc=new DOMParser().parseFromString(content,'application/xml');
        if(doc.querySelector('parsererror'))throw Error('无法读取 GPX 文件。');
        rows=Array.from(doc.querySelectorAll('trkpt,rtept,wpt')).filter(p=>p.querySelector('ele')?.textContent.trim())
          .map(p=>[Number(p.getAttribute('lat')),Number(p.getAttribute('lon')),Number(p.querySelector('ele').textContent)]);
      }else{
        rows=content.trim().split(/\r?\n/).filter(Boolean).map((line,index)=>{
          const cells=line.split(/[,，\t;]/).map(v=>v.trim());
          if(index===0 && /lat|纬度/i.test(cells[0]))return null;
          return cells.length===3&&cells.every(Boolean)?cells.map(Number):[NaN];
        }).filter(Boolean);
      }
      if(!rows.length||rows.some(r=>r.length!==3||!r.every(Number.isFinite)||Math.abs(r[0])>90||Math.abs(r[1])>180||r[2]<-500||r[2]>9000))
        throw Error('请提供有效的纬度、经度和海拔（米）。');
      if(rows.length>5000)rows=Array.from({length:5000},(_,i)=>rows[Math.round(i*(rows.length-1)/4999)]);
      observations=rows;paint();
    }catch(error){el('survey-hint').textContent=error.message;file.value='';}
  };
  paint();
  return {read:()=>observations,restore(rows){observations=Array.isArray(rows)?rows:[];file.value='';paint();}};
}

const svgNamespace='http://www.w3.org/2000/svg';
const previousCharts=new WeakMap();
const metric=(n,unit,digits=1)=>Number.isFinite(n) ? n.toFixed(digits)+' '+unit : '—';

function graphic(tag, attrs, text) {
  const child=document.createElementNS(svgNamespace,tag);
  for(const [name,value] of Object.entries(attrs)) child.setAttribute(name,value);
  if(text!==undefined) child.textContent=text;
  return child;
}

function nearestStation(rows, distance) {
  let left=0, right=rows.length-1;
  while(left<right) {
    const mid=Math.floor((left+right)/2);
    if(rows[mid][0]<distance) left=mid+1;
    else right=mid;
  }
  if(left && distance-rows[left-1][0]<rows[left][0]-distance) return left-1;
  return left;
}

function heightScale(low,high) {
  const span=Math.max(2,high-low);
  const unit=10**Math.floor(Math.log10(span/4));
  const multiples=[1,2,2.5,5,10];
  const target=span/(4*unit);
  const step=multiples.reduce((a,b)=>Math.abs(a-target)<=Math.abs(b-target)?a:b)*unit;
  const base=Math.floor((low-(high===low ? step : 0))/step)*step;
  const top=Math.ceil((high+(high===low ? step : 0))/step)*step;
  return {base,top,step};
}

// Each subpath represents consecutive samples. A missing mesh height leaves a gap.
function seriesPaths(rows,column,x,y,bottom) {
  const strokes=[], fills=[];
  let points=[];
  function finish() {
    if(!points.length) return;
    const path='M'+points.map(p=>p.join(',')).join(' L');
    strokes.push(points.length===1 ? path+'h0' : path);
    fills.push(path+' L'+points.at(-1)[0]+','+bottom+' H'+points[0][0]+'Z');
    points=[];
  }
  for(const row of rows) {
    if(Number.isFinite(row[column])) points.push([x(row[0]).toFixed(2),y(row[column]).toFixed(2)]);
    else finish();
  }
  finish();
  return {stroke:strokes.join(' '),fill:fills.join(' ')};
}

export function drawElevation(job,el) {
  const panel=el('profile-panel'), plot=el('profile-plot');
  const previous=previousCharts.get(panel);
  previous?.observer.disconnect();
  previousCharts.delete(panel);
  const cmp=job.scene?.elevation_comparison;
  const rows=(cmp?.samples || (job.profile||[]).map(([s,h])=>[s,null,h])).filter(row=>Number.isFinite(row?.[0]));
  const start=rows[0]?.[0],end=rows.at(-1)?.[0],length=end-start;
  panel.hidden=rows.length<2 || !(length>0);
  if(panel.hidden)return;
  const relative=!cmp && job.profile_reference==='relative';
  const survey=(cmp ? (cmp.survey||[]) : (!relative && job.scene?.source_elevation_profile_m || []))
    .filter(row=>Number.isFinite(row?.[1]) && row[0]>=start && row[0]<=end);
  const heights=rows.flatMap(row=>[row[1],row[2]]).concat(survey.map(point=>point[1])).filter(Number.isFinite);
  if(!heights.length){panel.hidden=true;return;}
  const low=heights.reduce((a,b)=>Math.min(a,b)), high=heights.reduce((a,b)=>Math.max(a,b));
  const {base,top,step}=heightScale(low,high);
  const hasDEM=rows.some(r=>Number.isFinite(r[1]));
  const hasDeck=rows.some(r=>Number.isFinite(r[2]));
  const axisUnit=length>=1000?'km':'m';
  const stationLabel=s=>metric(s/(axisUnit==='km'?1000:1),axisUnit,axisUnit==='km'?3:1);
  el('profile-road-key').hidden=!hasDeck;
  el('profile-road-key').textContent=cmp?'可驾驶路面':'工程道路';
  el('profile-dem-key').hidden=el('profile-input-reading').hidden=!hasDEM;
  el('profile-survey-key').hidden=!survey.length;
  el('profile-survey-key').textContent=cmp?'实测点':'输入高程点';
  el('profile-range').textContent=(relative?'相对高度 ':'海拔 ')+low.toFixed(1)+'–'+high.toFixed(1)+' m';
  el('profile-climb').textContent=cmp && hasDeck ? ['爬升 '+metric(cmp.ascent_m,'m'),'下降 '+metric(cmp.descent_m,'m')].join('  ·  ') : '';
  plot.setAttribute('aria-valuemax',rows.length-1);
  const chart={id:job.id,station:start,observer:null};
  let index=previous && previous.id===job.id ? nearestStation(rows,previous.station) : 0;
  let left,right,bottom,x,y;
  const marker=el('profile-marker'), guide=marker.querySelector('line'), dot=marker.querySelector('circle');

  function read(i) {
    index=Math.max(0,Math.min(rows.length-1,i));
    const [s,dem,deck]=rows[index];
    const a=rows[index===0?0:index-1], b=rows[index===0?1:index];
    const grade=Number.isFinite(a[2])&&Number.isFinite(b[2])&&b[0]>a[0] ? 100*(b[2]-a[2])/(b[0]-a[0]) : null;
    chart.station=s;
    const gradeLabel=grade===null?'—':(grade>0?'+':'')+grade.toFixed(1)+'%';
    el('profile-station').textContent=stationLabel(s);
    el('profile-deck').textContent=metric(deck,'m');
    el('profile-input').textContent=metric(dem,'m');
    el('profile-grade').textContent=gradeLabel;
    plot.setAttribute('aria-valuenow',index);
    plot.setAttribute('aria-valuetext',[stationLabel(s),'路面 '+metric(deck,'m'),hasDEM?'输入地形 '+metric(dem,'m'):'','纵坡 '+gradeLabel].filter(Boolean).join('，'));
    if(!x)return;
    const px=x(s);
    guide.setAttribute('x1',px);guide.setAttribute('x2',px);
    guide.setAttribute('y1',12);guide.setAttribute('y2',bottom);
    dot.style.display=Number.isFinite(deck)?'':'none';
    if(Number.isFinite(deck)){dot.setAttribute('cx',px);dot.setAttribute('cy',y(deck));}
  }

  function paint() {
    const width=plot.clientWidth,height=plot.clientHeight;
    if(width<80||height<70)return;
    plot.setAttribute('viewBox','0 0 '+width+' '+height);
    left=48;right=width-13;bottom=height-23;
    x=s=>left+(right-left)*(s-start)/length;
    y=h=>bottom-(bottom-12)*(h-base)/(top-base);
    const grid=document.createDocumentFragment();
    for(let v=base;v<=top+step*.01;v+=step) {
      const py=y(v);
      grid.append(graphic('line',{x1:left,x2:right,y1:py,y2:py}),
        graphic('text',{x:left-7,y:py+3,'text-anchor':'end'},Number(v.toFixed(2))+' m'));
    }
    const divisions=width>=620?5:width>=430?4:2;
    for(let i=0;i<=divisions;i++) {
      const s=start+length*i/divisions,px=x(s);
      const value=axisUnit==='km'?Number((s/1000).toFixed(2)):Math.round(s);
      grid.append(graphic('text',{x:px,y:height-5,'text-anchor':i===0?'start':i===divisions?'end':'middle'},value+' '+axisUnit));
    }
    el('profile-grid').replaceChildren(grid);
    const road=seriesPaths(rows,2,x,y,bottom);
    el('profile-line').setAttribute('d',road.stroke);
    el('profile-fill').setAttribute('d',road.fill);
    el('profile-dem').setAttribute('d',seriesPaths(rows,1,x,y,bottom).stroke);
    const points=document.createDocumentFragment();
    const stride=Math.max(1,Math.ceil(survey.length/(width*1.3)));
    survey.forEach(([s,h],i)=>{
      if(i%stride && i!==survey.length-1)return;
      const point=graphic('circle',{cx:x(s),cy:y(h),r:3.2});
      point.append(graphic('title',{},stationLabel(s)+' · '+metric(h,'m')));
      points.append(point);
    });
    el('profile-survey').replaceChildren(points);
    read(index);
  }
  function pointAt(event) {
    if(!x)return;
    const px=event.clientX-plot.getBoundingClientRect().left;
    read(nearestStation(rows,start+length*Math.max(0,Math.min(1,(px-left)/(right-left)))));
  }
  plot.onpointermove=event=>{if(event.pointerType!=='touch') pointAt(event);};
  plot.onpointerdown=pointAt;
  plot.onkeydown=event=>{
    const target={ArrowLeft:index-1,ArrowRight:index+1,Home:0,End:rows.length-1,PageUp:index+10,PageDown:index-10}[event.key];
    if(target===undefined)return;
    event.preventDefault();read(target);
  };
  read(index);paint();
  chart.observer=new ResizeObserver(paint);
  chart.observer.observe(plot);
  previousCharts.set(panel,chart);
}
