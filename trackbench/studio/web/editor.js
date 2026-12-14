const byId = id => document.getElementById(id);

export function setupInspector() {
  const inspector = document.querySelector('.inspector');
  const scroll = inspector.querySelector('.inspector-scroll');
  const buttons = [...inspector.querySelectorAll('[data-pane]')];
  const offsets = new Map();
  let active = 'route-pane';
  function show(id) {
    offsets.set(active, scroll.scrollTop);
    active = id;
    for (const button of buttons) {
      const current = button.dataset.pane === id;
      button.setAttribute('aria-pressed', String(current));
      byId(button.dataset.pane).hidden = !current;
    }
    scroll.scrollTop = offsets.get(id) || 0;
    inspector.dispatchEvent(new CustomEvent('pane-change',{detail:id}));
  }
  for (const button of buttons) button.onclick = () => show(button.dataset.pane);
  inspector.addEventListener('invalid', event => {
    const pane = event.target.closest('.editor-pane');
    if (pane && inspector.classList.contains('folded')) byId('fold-panel').click();
    if (pane) show(pane.id);
    const details = event.target.closest('details');
    if (details) details.open = true;
  }, true);

  const summary = byId('design-summary');
  summary.onclick = () => show('design-pane');
  function refresh() {
    const terrain = byId('include-terrain').disabled;
    const grade = byId('road-profile');
    const forest = byId('vegetation').checked
      ? byId('map-distribution').selectedOptions[0].text + ' ' + byId('map-forest').querySelector('output').textContent
      : '无植被';
    buttons[1].querySelector('span').textContent = terrain ? '精度' : '道路';
    const profile = terrain ? '纯地形' : grade.selectedOptions[0]?.text.split(' · ')[0];
    const width = terrain ? '' : byId('road-width').value ? byId('road-width').value+' m'
      : +byId('drive-width-min').value>0 ? '下限 '+byId('drive-width-min').value+' m' : '';
    summary.textContent = [byId('precision-label').textContent, width||profile, forest].join('  /  ');
  }
  inspector.addEventListener('input', refresh);
  inspector.addEventListener('change', refresh);
  inspector.addEventListener('click', () => queueMicrotask(refresh));
  new MutationObserver(refresh).observe(byId('precision-label'), {childList:true});
  new MutationObserver(refresh).observe(byId('include-terrain'), {attributes:true,attributeFilter:['disabled']});
  byId('mountain-preset').onclick = () => {
    const apply = (id,value) => {
      const field = byId(id);
      if (field.type === 'checkbox') field.checked = value;
      else field.value = value;
      field.dispatchEvent(new Event('input',{bubbles:true}));
      field.dispatchEvent(new Event('change',{bubbles:true}));
    };
    apply('precision',2);
    apply('road-environment','mountain');
    apply('scenery-assets','bundled');
    if (byId('road-material').querySelector('[value="asphalt_patched"]')) apply('road-material','asphalt_patched');
    apply('road-width','');
    apply('mountain-bias',0);
    apply('width-compensation','');
    apply('drive-width-min','');
    apply('road-profile','terrain');
    apply('terrain-grade',14);
    apply('roadside-kit',true);
    apply('terrain-coverage','corridor');
    apply('corridor-radius',135);
    apply('include-terrain',true);
    apply('vegetation',true);
    apply('map-distribution','roadside');
    apply('map-density',96);
    offsets.delete('design-pane');
    show('design-pane');
  };
  refresh();
}

// Illustrate the relative falloff. Actual instances are placed on the built ground mesh.
export function plantingPreview(parent, density, mode) {
  const canvas = document.createElement('canvas');
  canvas.width = 600;
  canvas.height = 176;
  canvas.className = 'planting-preview';
  const caption = document.createElement('small');
  caption.className = 'param-note';
  parent.append(canvas,caption);
  const ctx = canvas.getContext('2d');
  return () => {
    const close = mode.value === 'roadside';
    const share = close ? .94 : mode.value === 'balanced' ? .53 : 0;
    ctx.fillStyle = '#ebedf2';
    ctx.fillRect(0,0,600,176);
    const axis = x => 88 + 28*Math.sin(x/107 - .5);
    let seed = 179;
    const random = () => (seed = seed*16807 % 2147483647)/2147483647;
    for (let i=0; i<Number(density.value)*3; i++) {
      const x = random()*600;
      const offset = random()<share ? (close? 22+random()**2*29 : 30+random()**2*62) : 28+random()*88;
      const y = axis(x) + (random()<.5 ? -1 : 1)*offset;
      ctx.fillStyle = ['#47715b','#6c9573','#abc09b'][i%3];
      ctx.beginPath();
      ctx.arc(x,y,3+random()*6,0,Math.PI*2);
      ctx.fill();
    }
    ctx.beginPath();
    for (let x=0;x<=600;x+=2) ctx.lineTo(x,axis(x));
    ctx.strokeStyle = '#424b5a';
    ctx.lineWidth = 24;
    ctx.stroke();
    ctx.setLineDash([12,10]);
    ctx.strokeStyle = '#faf3dd';
    ctx.lineWidth = 2;
    ctx.stroke();
    ctx.setLineDash([]);
    caption.textContent = '分布示意 · ' + (close ? '优先填满路侧，远山保留少量树群' : mode.value==='balanced' ? '路边与远山都有树群' : '按整个选区分散种植');
  };
}
