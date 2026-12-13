// A small, deterministic, metre-scale design sample. No bitmap or remote resources.
import * as T from './vendor/three/three.module.min.js';

const {sin,cos,abs,sqrt,min,max,PI}=Math;
const clamp=(x,a,b)=>min(b,max(a,x));
const ease=x=>{x=clamp(x,0,1);return x*x*(3-2*x)};
const surfaces={asphalt:0x444b55,asphalt_coarse:0x525154,asphalt_patched:0x393f49,concrete:0xa8a7a1,gravel:0x97806b};

function landscape(opts){
  const root=new T.Group(),materials=new Map(),batches=new Map();
  let seed=733;
  const rand=()=>((seed=seed*16807%2147483647)/2147483647);
  function material(color){
    if(!materials.has(color))materials.set(color,new T.MeshStandardMaterial({color,roughness:.85,side:T.DoubleSide}));
    return materials.get(color);
  }
  function add(mesh){
    mesh.castShadow=mesh.receiveShadow=true;
    root.add(mesh);return mesh;
  }
  function grid(n,m,point,color){
    const positions=[],faces=[];
    for(let j=0;j<=m;j++)for(let i=0;i<=n;i++){
      positions.push(...point(i/n,j/m));
      if(i<n&&j<m){const a=i+j*(n+1),b=a+n+1;faces.push(a,b,a+1,a+1,b,b+1)}
    }
    const g=new T.BufferGeometry();
    g.setAttribute('position',new T.Float32BufferAttribute(positions,3));g.setIndex(faces);g.computeVertexNormals();
    return add(new T.Mesh(g,material(color)));
  }
  const transforms=new T.Object3D();
  function part(shape,c,x,y,z,w,h,d,ry=0,rx=0){
    const key=shape+'-'+c;
    if(!batches.has(key))batches.set(key,{shape,c,list:[]});
    transforms.position.set(x,y,z);transforms.scale.set(w,h,d);
    transforms.rotation.set(rx,ry,0,'YXZ');transforms.updateMatrix();
    batches.get(key).list.push(transforms.matrix.clone());
  }
  const {width,grade,land,trees,rail,mode,paint,kit,crown}=opts;
  const hw=width/2,extent=48,bank=44;
  const center=z=>11.2*sin(z*.084+.25)+3.5*sin(z*.039-1);
  const tangent=z=>.9408*cos(z*.084+.25)+.1365*cos(z*.039-1);
  const scale=z=>sqrt(1+tangent(z)**2);
  const height=z=>mode==='flat'?0:-(.66*z+9*sin(.063*z-.32))*grade;
  const shoulder=(r,z)=>height(z)-min(hw,abs(r))*crown;
  const rise=(r,z)=>{
    const edge=abs(r)-hw;
    const gain=ease((edge-1.7)/19);
    const mountain= 3.6+3*cos(z*.096+r*.06)+2.1*sin(.29*r+.18*z)+sin(z*.44-r*.22)*.65
      + 12*Math.exp(-(((r+25)/15)**2+((z+21)/22)**2)) + (r<0?2:-1.65);
    return land?gain*mountain:0;
  };
  const y=(r,z)=>shoulder(r,z)+rise(r,z);
  const point=(r,z,offset=0)=>[center(z)+r*scale(z),y(r,z)+offset,z];
  const ground={earth:0xc7a68b,rock:0xaab2bb,grass:0xb9cbb0}[opts.ground]||0xb9cbb0;
  const floor=-13;
  // Road and each verge share the same station samples and the same boundary.
  for(const side of [-1,1]){
    function cut(u,v){
      const z=(2*v-1)*extent;
      const outer=land?side*bank:center(z)+side*(hw+2.3)*scale(z);
      const x=T.MathUtils.lerp(center(z)+side*hw*scale(z),outer,u);
      const r=(x-center(z))/scale(z);
      return [x,y(r,z),z];
    }
    if(land){
      grid(46,144,(u,v)=>cut(side>0?u:1-u,v),ground);
      const wall=(p,w)=>[p[0],T.MathUtils.lerp(p[1],floor,w),p[2]];
      grid(144,1,(u,v)=>wall(cut(1,u),v),0x859397);
      for(const end of [0,1])grid(46,1,(u,v)=>wall(cut(u,end),v),0x96a1a3);
    }
    if(land)for(const e of [-extent,extent])grid(1,1,(u,v)=>{const p=point(side*hw*u,e);return [p[0],T.MathUtils.lerp(p[1],floor,v),e]},0x96a1a3);
    if(!opts.terrainOnly){
      grid(1,144,(u,v)=>point((side>0?u:u-1)*hw,(2*v-1)*extent),surfaces[opts.road]);
      if(paint){
        grid(1,144,(u,v)=>point(side*(hw-(opts.calibrated?.70:.30)+.16*(u-.5)),(2*v-1)*extent,.046),0xfffdf2);
      }
      if(rail){
        grid(1,144,(u,v)=>point(side*(hw+.81+u*.19),(2*v-1)*extent,.96),0xdee6ec);
        grid(1,144,(u,v)=>point(side*(hw+.87),(2*v-1)*extent,.55+u*.41),0x91a0af);
        for(let z=-47;z<=47;z+=3){
          const [x,h]=point(side*(hw+.89),z);part('box',0x727e90,x,h+.43,z,.15,.9,.15);
        }
      }
      if(kit)for(let z=-46;z<47;z+=10){
        const [x,h]=point(side*(hw+1.4),z);part('box',0xf7f7ed,x,h+.75,z,.26,1.5,.26);
        part('box',0xe89d36,x,h+1.26,z,.28,.26,.28);
      }
    }
  }
  if(opts.terrainOnly)grid(8,144,(u,v)=>point((2*u-1)*hw,(2*v-1)*extent),ground);
  if(land){
    for(const [h,color] of [[-13.35,0x505c6b],[-13.85,0xeff5fb],[-14.75,0x34414f]]){
      part('box',color,0,h,0,bank*2,h===-13.35?.7:h===-13.85?.31:1.5,extent*2);
    }
  }
  if(paint&&!opts.terrainOnly){
    for(let z=-47;z<=45;z+=5)grid(1,5,(u,v)=>point((u-.5)*.23,z+v*2.65,.055),0xffd563);
  }
  if(land&&trees){
    const foliage=[0x447d72,0x305e5c,0x6b9282,0x416963,0x538579];
    const verge=opts.spread==='roadside'&&!opts.terrainOnly;
    for(let i=0;i<Math.round(opts.density*(verge?4.2:3.3));i++){
      const first=verge&&i<64;
      const z=first?((Math.floor(i/2)*19)%32+.5)*2.9-46.4+rand()*.4:rand()*91-45.5;
      const side=first?(i%2?1:-1):rand()<.5?1:-1;
      const near=verge?.86:opts.spread==='balanced'?.47:0;
      const r=side*(hw+(first?3.1+rand()*.85:3+(rand()<near?rand()**1.6*12:rand()*43)));
      const x=center(z)+r*scale(z),h=y(r,z),size=first?8+rand()*3:3+rand()*6.2;
      const color=foliage[Math.floor(rand()*foliage.length)];
      if(abs(x)>bank-2)continue;
      part('box',0x574f48,x,h+.4,z,.36,size*.49,.36);
      part('cone',color,x,h+size*.49,z,size*.25,size*.76,size*.25,x);
      part('cone',color,x,h+size*.79,z,size*.174,size*.62,size*.174,z);
    }
  }
  if(land&&kit)for(let i=0;i<110;i++){
    const z=rand()*92-46,r=(rand()<.5?-1:1)*(hw+3.3+rand()*16);
    const x=center(z)+r*scale(z),s=.6+rand()*1.9;
    if(abs(x)<bank-2)part('stone',0x87949c,x,y(r,z),z,s,s*.9,s*1.24,x,z);
  }
  if(!opts.terrainOnly){
    // An original scale reference, fitted to the lane tangent.
    const z=6,r=hw*.48,[x,h]=point(r,z),yaw=Math.atan(tangent(z));
    function car(c,a,b,d,w,H,l){part('box',c,x+a*cos(yaw)+d*sin(yaw),h+b,z-a*sin(yaw)+d*cos(yaw),w,H,l,yaw)}
    car(0x0069e2,0,.61,0,1.86,.74,4.18);car(0x213348,0,1.16,.12,1.59,.56,2.38);
    car(0x1e92ff,0,1.49,.12,1.62,.14,1.79);
    for(const a of [-.86,.86])for(const d of [-1.32,1.32])car(0x161b22,a,.35,d,.29,.65,.71);
    for(const a of [-.62,.62])car(0xff6248,a,.73,2.104,.45,.18,.05);
  }
  for(const {shape,c,list} of batches.values()){
    const g=shape==='box'?new T.BoxGeometry():shape==='cone'?new T.ConeGeometry(1,1,8):new T.DodecahedronGeometry(1);
    const m=add(new T.InstancedMesh(g,material(c),list.length));
    list.forEach((matrix,i)=>m.setMatrixAt(i,matrix));
  }
  root.userData.edge = [point(0,-6),point(hw,-6)];
  return root;
}

export function createLab(canvas){
  const renderer=new T.WebGLRenderer({canvas,alpha:true,antialias:true,powerPreference:'low-power'});
  renderer.setPixelRatio(Math.min(1.6,devicePixelRatio));
  renderer.shadowMap.enabled=true;renderer.shadowMap.type=T.PCFSoftShadowMap;
  const scene=new T.Scene(),camera=new T.OrthographicCamera(-1,1,1,-1,.1,900);
  const lamp=new T.DirectionalLight(0xfff6e8,2.25);
  lamp.position.set(-70,130,58);lamp.castShadow=true;
  Object.assign(lamp.shadow.camera,{left:-74,right:74,top:75,bottom:-75,near:1,far:320});
  lamp.shadow.mapSize.set(1536,1536);lamp.shadow.bias=-.00022;lamp.shadow.normalBias=.08;
  scene.add(lamp,new T.HemisphereLight(0xf4f8ff,0xbec8da,1.86));
  const shadow=new T.Mesh(new T.PlaneGeometry(250,250),new T.ShadowMaterial({opacity:.16}));
  shadow.rotation.x=-PI/2;shadow.position.y=-16;shadow.receiveShadow=true;scene.add(shadow);
  let model,opts,signature='',yaw=.64,tilt=.65,zoom=1,frame=0;
  function draw(){
    frame=0;
    const w=canvas.clientWidth,h=canvas.clientHeight;
    if(!w||!h||!opts)return;
    const next=JSON.stringify(opts);
    if(next!==signature){
      if(model){
        scene.remove(model);
        model.traverse(m=>{m.geometry?.dispose();m.material?.dispose();if(m.isInstancedMesh)m.dispose()});
      }
      signature=next;model=landscape(opts);scene.add(model);
      shadow.visible=opts.land;
    }
    const size=renderer.getSize(new T.Vector2());
    if(size.width!==w||size.height!==h)renderer.setSize(w,h,false);
    const aspect=w/h,span=Math.max((opts.hero?161:145)/aspect,opts.hero?118:145)/zoom;
    Object.assign(camera,{left:-span*aspect/2,right:span*aspect/2,top:span/2,bottom:-span/2});
    camera.position.set(sin(yaw)*cos(tilt)*200,200*sin(tilt),cos(yaw)*cos(tilt)*200);
    camera.lookAt(0,0,0);camera.updateProjectionMatrix();
    renderer.render(scene,camera);
    if(!opts.hero){
      const [a,b]=model.userData.edge.map(p=>new T.Vector3(...p).project(camera));
      canvas.dispatchEvent(new CustomEvent('projection',{detail:{
        x:(1+b.x)*w/2,y:(1-b.y)*h/2,dx:(b.x-a.x)*w/(2*opts.width),dy:(a.y-b.y)*h/(2*opts.width)
      }}));
    }
  }
  function queue(){if(!frame)frame=requestAnimationFrame(draw)}
  function reset(){yaw=.64;tilt=.68;zoom=1;queue()}
  function scale(f){zoom=clamp(zoom*f,.72,3.6);queue()}
  let pointer;
  canvas.onpointerdown=e=>{
    if(!e.isPrimary||e.button!==0)return;
    pointer=[e.clientX,e.clientY,yaw,tilt];canvas.setPointerCapture(e.pointerId);
  };
  canvas.onpointermove=e=>{
    if(!pointer||!canvas.hasPointerCapture(e.pointerId))return;
    yaw=pointer[2]-(e.clientX-pointer[0])*.008;tilt=clamp(pointer[3]+(e.clientY-pointer[1])*.006,.14,1.55);queue();
  };
  canvas.onlostpointercapture=()=>pointer=null;
  canvas.onwheel=e=>{e.preventDefault();scale(Math.exp(clamp(-e.deltaY*.0015,-.3,.3)))};
  canvas.ondblclick=reset;
  canvas.onkeydown=e=>{
    if(e.key==='ArrowLeft')yaw-=.14;
    else if(e.key==='ArrowRight')yaw+=.14;
    else if(e.key==='ArrowUp')tilt=min(1.55,tilt+.1);
    else if(e.key==='ArrowDown')tilt=max(.14,tilt-.1);
    else if(e.key==='+'||e.key==='=')scale(1.15);
    else if(e.key==='-')scale(.87);
    else if(e.key==='Home')reset();
    else return;
    e.preventDefault();queue();
  };
  const resize=new ResizeObserver(queue);resize.observe(canvas);
  canvas.addEventListener('webglcontextrestored',queue);
  return {set(o){opts=o;queue()},reset,scale,top(){yaw=0;tilt=1.55;zoom=1.14;queue()}};
}
