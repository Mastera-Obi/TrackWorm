import {elevationControls} from './elevation.js';
import {plantingPreview} from './editor.js';
const presets = [
  {name:'快速', road:6, terrain:48, hint:'适合先看路线和大致地形。'},
  {name:'均衡', road:3, terrain:24, hint:'适合首次生成和一般驾驶。'},
  {name:'精细', road:2, terrain:12, hint:'保留更多弯道和山坡细节。'},
  {name:'超精细', road:1, terrain:6, hint:'适合小范围精修，生成时间较长。'}
];
const layouts = [
  ['balanced','近远均衡'],['roadside','沿路为主'],['uniform','全区均匀']
];
export function forestControls(parent, prefix) {
  parent.innerHTML='<label class="range-title" for="'+prefix+'-density">植被密度 <output></output></label><input type="range" id="'+prefix+'-density" min="0" max="100" step="1" value="65"><label class="studio-field">分布方式<select id="'+prefix+'-distribution"></select></label>';
  const density=parent.querySelector('input'),label=parent.querySelector('output'),distribution=parent.querySelector('select');
  for(const [value,name] of layouts) distribution.add(new Option(name,value));
  const preview=prefix==='map'?()=>{}:plantingPreview(parent,density,distribution);
  function display(){const n=Number(density.value);label.textContent=n===0?'不种植':n<30?'零星':n<55?'疏朗':n<80?'适中':n<95?'茂密':'密林';density.setAttribute('aria-valuetext',label.textContent+' '+n+'%');preview();}
  distribution.addEventListener('change',display);
  density.oninput=display;display();
  return {
    read:()=>({density:Number(density.value),distribution:distribution.value}),
    restore(data={}){density.value=data.density ?? 65;distribution.value=layouts.some(([id])=>id===data.distribution)?data.distribution:'balanced';display();}
  };
}
export function mapSettings() {
  const el=id=>document.getElementById(id);
  const heights=elevationControls(el);
  const quality=el('precision'),road=el('road-spacing'),terrain=el('terrain-spacing'),stops=el('precision-stops');
  const forest=forestControls(el('map-forest'),'map');
  let presetsRoad=[],restoredRoad=null;
  function paintMaterial(){
    const ground=el('bank-swatch');
    ground.hidden=!el('include-terrain').checked;
    const url='/api/materials/'+el('ground-material').value+'/preview.png';
    if(ground.getAttribute('src')!==url)ground.src=url;
    const selected=presetsRoad.find(m=>m.id===el('road-material').value);
    const preview=selected?.preview_url?new URL(selected.preview_url,location.href):null;
    const shown=preview?.origin===location.origin&&!el('road-material').closest('label').hidden;
    el('material-swatch').hidden=!shown;
    if(!shown)return;
    const image=el('material-preview');image.src=preview.href;image.alt=selected.label+'路面纹理';
    el('material-label').textContent=selected.label;el('material-description').textContent=selected.description||'';
  }
  async function loadMaterials(request){
    const data=await request('/api/materials');presetsRoad=data.road || (data.materials || []).filter(m=>!m.kind||m.kind==='road');
    const field=el('road-material'),value=restoredRoad||field.value;
    if(presetsRoad.length)field.replaceChildren(...presetsRoad.map(m=>new Option(m.label,m.id)));
    if([...field.options].some(o=>o.value===value))field.value=value;
    paintMaterial();
  }
  el('ground-material').addEventListener('change',paintMaterial);
  el('road-material').addEventListener('change',()=>{restoredRoad=el('road-material').value;paintMaterial();});
  function paintQuality(){
    const index=presets.findIndex(p=>p.road===road.valueAsNumber&&p.terrain===terrain.valueAsNumber);
    const name=index<0?'自定义':presets[index].name;
    if(index>=0)quality.value=index;
    quality.setAttribute('aria-valuetext',name);el('precision-label').textContent=name;
    el('precision-hint').textContent=index<0?'正在使用高级设置中的间距。':presets[index].hint;
    [...stops.children].forEach((b,i)=>b.setAttribute('aria-pressed',String(i===index)));
  }
  function applyPreset(index){
    const p=presets[index];road.value=p.road;terrain.value=p.terrain;paintQuality();
  }
  for(const [index,p] of presets.entries()){
    const button=document.createElement('button');button.type='button';button.textContent=p.name;
    button.addEventListener('click',()=>applyPreset(index));stops.append(button);
  }
  quality.oninput=()=>applyPreset(Number(quality.value));road.oninput=terrain.oninput=paintQuality;
  function updateVisibility(){paintMaterial();el('ground-row').hidden=!el('include-terrain').checked;el('map-forest').hidden=!el('vegetation').checked;}
  el('vegetation').onchange=updateVisibility;
  applyPreset(1);updateVisibility();
  return {updateVisibility,loadMaterials,
    read(){const rule=forest.read(),survey=heights.read();return {road_profile:el('road-profile').value,...(survey.length?{survey}:{}),road_material:el('road-material').value,ground_material:el('ground-material').value,vegetation_density:rule.density,vegetation_distribution:rule.distribution};},
    restore(settings={}){
      el('road-profile').value=settings.road_profile || 'terrain';heights.restore(settings.survey);restoredRoad=settings.road_material || 'asphalt';el('road-material').value=restoredRoad;el('ground-material').value=settings.ground_material || 'grass';
      el('drive-width-min').value=settings.drive_width_min ?? '';el('terrain-coverage').value=settings.terrain_coverage || 'auto';
      el('corridor-threshold').value=settings.corridor_threshold_km ?? 10;el('corridor-radius').value=settings.corridor_radius_m ?? 150;
      forest.restore({density:settings.vegetation_density,distribution:settings.vegetation_distribution});
      road.value=settings.road_spacing ?? settings.road_step ?? presets[1].road;terrain.value=settings.terrain_spacing ?? settings.terrain_step ?? presets[1].terrain;
      paintQuality();updateVisibility();
    }
  };
}
