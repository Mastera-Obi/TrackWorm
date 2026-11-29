const MAX_BYTES = 128 * 1024 * 1024;
const HEADER_BYTES = 48;
const BATCH_BYTES = 12;
const MATERIAL_COUNT = 26;
const MAGIC = [84, 87, 66, 86, 73, 69, 87];
const PHOTO_MATERIALS = {0:'grass',1:'asphalt',5:'bark',10:'asphalt-coarse',13:'foliage'};
const photoCache = new Map();
function photograph(name) {
    if (!photoCache.has(name)) photoCache.set(name,new Promise((resolve,reject)=>{
        const img=new Image();
        img.onload=()=>resolve(img);
        img.onerror=()=>{photoCache.delete(name);reject(new Error('无法读取本地纹理 '+name));};
        img.src='/assets/surfaces/'+name+'.webp';
    }));
    return photoCache.get(name);
}
const FOV = Math.PI / 4;
const TAN_HALF_FOV = Math.tan(FOV / 2);
const previewBackground = () => document.documentElement.dataset.theme === 'dark' ? [23,32,39] : [229,237,240];
const LIGHT_DIRECTION = [-0.53, 0.81, -0.25];
const FALLBACK_FACE_LIMIT = 2100;
const LEGACY_SWATCHES = {0:[162,[87,111,65]],2:[230,[220,220,205]],3:[171,[158,169,170]]};
const viewers = new WeakMap();

const VERTEX_SOURCE = `#version 300 es
layout(location=0) in vec3 position;
layout(location=1) in vec3 normal;
layout(location=2) in vec2 uv;
uniform mat4 viewProjection;
uniform vec2 heightRange;
uniform bool storedUV;
out vec3 surfaceNormal;
out vec3 worldPos;
out vec2 texUV;
out float terrainHeight;
void main() {
    gl_Position = viewProjection * vec4(position, 1.0);
    surfaceNormal = normal;
    worldPos = position;
    texUV = storedUV ? uv : position.xz/6.0;
    terrainHeight = clamp((position.y - heightRange.x) * heightRange.y, 0.0, 1.0);
}
`;

const FRAGMENT_SOURCE = `#version 300 es
precision highp float;
in vec3 surfaceNormal;
in vec3 worldPos;
in vec2 texUV;
in float terrainHeight;
uniform vec3 surfaceColor;
uniform vec3 lightDirection;
uniform int material;
uniform sampler2D diffuseTexture;
uniform sampler2D normalTexture;
uniform bool textured;
uniform bool normalMapped;
uniform bool alphaTest;
out vec4 pixel;
void main() {
    vec3 normal = normalize(surfaceNormal + vec3(0.0, 0.00001, 0.0));
    vec4 surface = textured ? texture(diffuseTexture,texUV) : vec4(surfaceColor,1.);
    if (alphaTest && surface.a<.43) discard;
    if (normalMapped) {
        vec3 p=dFdx(worldPos),q=dFdy(worldPos);
        vec2 a=dFdx(texUV),b=dFdy(texUV);
        float det=a.x*b.y-a.y*b.x;
        if (abs(det)>1e-10) {
            vec3 t=p*b.y-q*a.y;
            vec3 bdir=q*a.x-p*b.x;
            t=normalize((t-normal*dot(normal,t))*sign(det));
            vec3 bt=cross(normal,t)*sign(dot(cross(normal,t),bdir)*det);
            vec3 mapped=texture(normalTexture,texUV).rgb*2.-1.;
            normal=normalize(t*mapped.x+bt*mapped.y+normal*mapped.z);
        }
    }
    float light = alphaTest ? .68+.36*max(0.,dot(normal,lightDirection)) : 0.51 + 0.67 * max(0.0, dot(normal, lightDirection));
    float relief = (material == 0 || material == 8 || material == 9) ? mix(0.78, 1.24, terrainHeight) : 1.0;
    pixel = vec4(clamp(surface.rgb * light * relief, 0.0, 1.0), 1.0);
}
`;

function parsePreview(buffer) {
    if (buffer.byteLength < HEADER_BYTES || buffer.byteLength > MAX_BYTES) {
        throw new Error("3D 预览文件大小无效。");
    }
    const header = new DataView(buffer);
    const version = header.getUint8(7);
    if (MAGIC.some((value, i) => header.getUint8(i) !== value) || ![1,2,3].includes(version)) {
        throw new Error("3D 预览文件格式不受支持。");
    }
    const vertexCount = header.getUint32(8, true);
    const indexCount = header.getUint32(12, true);
    const batchCount = header.getUint32(16, true);
    const low = [0, 1, 2].map(i => header.getFloat32(20 + 4 * i, true));
    const high = [0, 1, 2].map(i => header.getFloat32(32 + 4 * i, true));
    const indexBytes = header.getUint32(44, true);
    const vertexOffset = HEADER_BYTES + BATCH_BYTES * batchCount;
    const stride=version>=2 ? 8 : 6;
    const indexOffset = vertexOffset + stride*4 * vertexCount;
    const end=indexOffset+indexBytes*indexCount;
    let embedded={};
    if(version===3){
        if(end+4>buffer.byteLength || end+4+header.getUint32(end,true)!==buffer.byteLength)throw new Error('工程纹理尺寸无效。');
        embedded=JSON.parse(new TextDecoder().decode(new Uint8Array(buffer,end+4)));
    }
    if (
        !vertexCount || !indexCount || indexCount % 3 || !batchCount || batchCount > MATERIAL_COUNT
        || ![2, 4].includes(indexBytes) || (indexBytes === 2 && vertexCount > 65536)
        || (version!==3 && end !== buffer.byteLength)
        || [...low, ...high].some(value => !Number.isFinite(value) || Math.abs(value) > 1e9)
        || low.some((value, i) => value > high[i])
    ) {
        throw new Error("3D 预览的网格数据无效。");
    }
    const batches = [];
    let firstIndex = 0;
    for (let i = 0; i < batchCount; i++) {
        const at = HEADER_BYTES + BATCH_BYTES * i;
        const first = header.getUint32(at, true);
        const count = header.getUint32(at + 4, true);
        const rgb = [8, 9, 10].map(offset => header.getUint8(at + offset));
        const material = header.getUint8(at + 11);
        if (first !== firstIndex || !count || count % 3 || first + count > indexCount || material >= MATERIAL_COUNT) {
            throw new Error("3D 预览材质批次无效。");
        }
        // The preceding release baked a grey swatch into these three material IDs.
        const legacy = LEGACY_SWATCHES[material];
        const color = (legacy && rgb.every(v=>v===legacy[0]) ? legacy[1] : rgb).map(v=>v/255);
        batches.push({first, count, color, material});
        firstIndex += count;
    }
    const indices = indexBytes === 2
        ? new Uint16Array(buffer, indexOffset, indexCount)
        : new Uint32Array(buffer, indexOffset, indexCount);
    if (firstIndex !== indexCount || indices.some(index => index >= vertexCount)) {
        throw new Error("3D 预览三角面引用无效。");
    }
    return {vertices: new Float32Array(buffer, vertexOffset, vertexCount * stride), indices, batches, low, high,stride,embedded};
}

const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const clamp = (value, min, max) => Math.min(max, Math.max(min, value));

function cameraBasis(yaw, pitch) {
    const x = Math.sin(yaw), z = Math.cos(yaw);
    const rise = Math.sin(pitch), flat = Math.cos(pitch);
    return {
        right: [z, 0, -x],
        up: [-x * rise, flat, -z * rise],
        back: [x * flat, rise, z * flat],
    };
}

function cameraFrame(scene, camera, width, height) {
    const aspect = width / height;
    const basis = cameraBasis(camera.yaw, camera.pitch);
    const halfAngle = Math.atan(TAN_HALF_FOV * Math.min(1, aspect));
    const framingRadius = camera.framingRadius ?? scene.radius;
    const distance = (framingRadius * 1.11) / (Math.sin(halfAngle) * camera.zoom);
    const eye = camera.target.map((value, i) => value + basis.back[i] * distance);
    const near = Math.max(framingRadius * 0.0005, distance - scene.radius * 2);
    const far = distance + scene.radius * 6;
    return {...basis, eye, near, far, distance, width, height, aspect};
}

function viewProjection(frame) {
    const {right, up, back, eye, near, far, aspect} = frame;
    const scale = 1 / TAN_HALF_FOV;
    const sx = scale / aspect;
    const sz = (far + near) / (near - far);
    const eyeZ = -dot(back, eye);
    return new Float32Array([
        sx * right[0], scale * up[0], sz * back[0], -back[0],
        sx * right[1], scale * up[1], sz * back[1], -back[1],
        sx * right[2], scale * up[2], sz * back[2], -back[2],
        -sx * dot(right, eye), -scale * dot(up, eye), sz * eyeZ + 2 * far * near / (near - far), -eyeZ,
    ]);
}

function linkProgram(gl) {
    const program = gl.createProgram();
    const shaders = [];
    try {
        for (const [kind, source] of [[gl.VERTEX_SHADER, VERTEX_SOURCE], [gl.FRAGMENT_SHADER, FRAGMENT_SOURCE]]) {
            const shader = gl.createShader(kind);
            shaders.push(shader);
            gl.shaderSource(shader, source);
            gl.compileShader(shader);
            if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
                throw new Error("3D 预览着色器编译失败。 " + gl.getShaderInfoLog(shader));
            }
            gl.attachShader(program, shader);
        }
        gl.linkProgram(program);
        if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
            throw new Error("3D 预览着色器初始化失败。 " + gl.getProgramInfoLog(program));
        }
        return program;
    } catch (error) {
        gl.deleteProgram(program);
        throw error;
    } finally {
        for (const shader of shaders) {
            gl.deleteShader(shader);
        }
    }
}

function webglPainter(gl, scene, invalidate) {
    const program = linkProgram(gl);
    const vao = gl.createVertexArray();
    const vertices = gl.createBuffer();
    const indices = gl.createBuffer();
    const uniform = {};
    for (const name of ["viewProjection", "heightRange", "surfaceColor", "lightDirection", "material","storedUV","textured","normalMapped","alphaTest","diffuseTexture","normalTexture"]) {
        uniform[name] = gl.getUniformLocation(program, name);
    }
    gl.bindVertexArray(vao);
    gl.bindBuffer(gl.ARRAY_BUFFER, vertices);
    gl.bufferData(gl.ARRAY_BUFFER, scene.vertices, gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 3, gl.FLOAT, false, scene.stride*4, 0);
    gl.enableVertexAttribArray(1);
    gl.vertexAttribPointer(1, 3, gl.FLOAT, false, scene.stride*4, 12);
    if(scene.stride===8){
        gl.enableVertexAttribArray(2);
        gl.vertexAttribPointer(2,2,gl.FLOAT,false,32,24);
    }
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, indices);
    gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, scene.indices, gl.STATIC_DRAW);
    gl.bindVertexArray(null);
    gl.bindBuffer(gl.ARRAY_BUFFER, null);
    const indexType = scene.indices.BYTES_PER_ELEMENT === 2 ? gl.UNSIGNED_SHORT : gl.UNSIGNED_INT;
    const size = gl.getParameter(gl.MAX_VIEWPORT_DIMS);
    const photos=new Map();
    let disposed=false;
    function load(name,inline){
        if(photos.has(name))return;
        photos.set(name,null);
        const source=inline?new Promise((resolve,reject)=>{
            const img=new Image();img.onload=()=>resolve(img);img.onerror=reject;img.src='data:image/png;base64,'+inline;
        }):photograph(name);
        source.then(img=>{
            if(disposed || gl.isContextLost())return;
            const texture=gl.createTexture();
            gl.bindTexture(gl.TEXTURE_2D,texture);
            gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL,true);
            gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,gl.RGBA,gl.UNSIGNED_BYTE,img);
            gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR_MIPMAP_LINEAR);
            gl.generateMipmap(gl.TEXTURE_2D);
            gl.bindTexture(gl.TEXTURE_2D,null);
            photos.set(name,texture);
            invalidate();
        }).catch(()=>{});
    }
    for(const batch of scene.batches){
        const local=scene.embedded[batch.material];
        if(local){
            load('project-'+batch.material,local.diffuse);
            if(local.normal_gl)load('project-'+batch.material+'-normal',local.normal_gl);
            continue;
        }
        const name=PHOTO_MATERIALS[batch.material];
        if(name)load(name);
        if([0,1,10].includes(batch.material))load(name+'-normal');
    }
    return {
        kind: "webgl2",
        maxSize: Math.min(size[0], size[1], gl.getParameter(gl.MAX_RENDERBUFFER_SIZE)),
        paint(frame) {
            gl.viewport(0, 0, frame.width, frame.height);
            const bg=previewBackground();
            gl.clearColor(bg[0]/255,bg[1]/255,bg[2]/255,1);
            gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
            gl.enable(gl.DEPTH_TEST);
            gl.disable(gl.CULL_FACE);
            gl.bindVertexArray(vao);
            gl.useProgram(program);
            gl.uniformMatrix4fv(uniform.viewProjection, false, viewProjection(frame));
            gl.uniform2f(uniform.heightRange, scene.low[1], 1 / Math.max(1, scene.high[1] - scene.low[1]));
            gl.uniform3fv(uniform.lightDirection, LIGHT_DIRECTION);
            gl.uniform1i(uniform.storedUV,scene.stride===8);
            gl.uniform1i(uniform.diffuseTexture,0);
            gl.uniform1i(uniform.normalTexture,1);
            for (const batch of scene.batches) {
                const local=scene.embedded[batch.material];
                const name=local ? 'project-'+batch.material : PHOTO_MATERIALS[batch.material];
                const texture=photos.get(name), normal=photos.get(name+'-normal');
                const alpha=local ? Boolean(local.alpha_test) : batch.material===13;
                if(alpha && !texture)continue;
                gl.uniform1i(uniform.textured,Boolean(texture));
                gl.uniform1i(uniform.normalMapped,Boolean(normal));
                gl.uniform1i(uniform.alphaTest,alpha);
                gl.activeTexture(gl.TEXTURE0);gl.bindTexture(gl.TEXTURE_2D,texture || null);
                gl.activeTexture(gl.TEXTURE1);gl.bindTexture(gl.TEXTURE_2D,normal || null);
                gl.uniform3fv(uniform.surfaceColor, batch.color);
                gl.uniform1i(uniform.material, batch.material);
                gl.drawElements(gl.TRIANGLES, batch.count, indexType, batch.first * scene.indices.BYTES_PER_ELEMENT);
            }
            gl.bindVertexArray(null);
            return [scene.batches.length, scene.indices.length / 3];
        },
        dispose() {
            disposed=true;
            for(const texture of photos.values())if(texture)gl.deleteTexture(texture);
            gl.useProgram(null);
            gl.deleteVertexArray(vao);
            gl.deleteBuffer(vertices);
            gl.deleteBuffer(indices);
            gl.deleteProgram(program);
        },
    };
}

function canvasPainter(canvas, scene, invalidate) {
    const ctx = canvas.getContext("2d", {alpha: false});
    if (!ctx) {
        throw new Error("浏览器无法创建 3D 预览画布。");
    }
    const faces = [];
    const textures=new Map();
    for(const batch of scene.batches){
        const local=scene.embedded[batch.material];
        const name=PHOTO_MATERIALS[batch.material];
        if(!local && (!name || batch.material===13))continue;
        const ready=img=>{
            textures.set(batch.material,{pattern:ctx.createPattern(img,'repeat'),w:img.naturalWidth,h:img.naturalHeight});
            invalidate();
        };
        if(local){
            const img=new Image();img.onload=()=>ready(img);img.src='data:image/png;base64,'+local.diffuse;
        }else photograph(name).then(ready).catch(()=>{});
    }
    let foliage;
    if(scene.batches.some(b=>b.material===13)) photograph('foliage').then(image=>{foliage=image;invalidate();}).catch(()=>{});
    const span = Math.max(1, scene.high[1] - scene.low[1]);
    for (const batch of scene.batches) {
        const count = batch.count / 3;
        if(batch.material===13 && scene.stride===8){
            const trees=Math.floor(count/40);
            const step=Math.max(1,Math.ceil(trees/450));
            for(let t=0;t<trees;t+=step){
                const first=batch.first+t*120;
                const sample=scene.indices.subarray(first,first+120);
                const points=Array.from(new Set(sample),i=>scene.vertices.subarray(i*8,i*8+8));
                const lo=[0,1,2].map(j=>Math.min(...points.map(p=>p[j]))),hi=[0,1,2].map(j=>Math.max(...points.map(p=>p[j])));
                const sx=Math.floor(points[0][6]*2),sy=Math.floor((1-points[0][7])*2);
                const anchor=[(lo[0]+hi[0])/2,lo[1],(lo[2]+hi[2])/2];
                faces.push({points:[anchor],sprite:[sx,sy,Math.max(hi[0]-lo[0],hi[2]-lo[2]),hi[1]-lo[1]],screen:new Float32Array(2),depth:0});
            }
            continue;
        }
        const samples = Math.min(count, Math.floor(FALLBACK_FACE_LIMIT / scene.batches.length));
        for (let i = 0; i < samples; i++) {
            const offset = batch.first + 3 * Math.floor(i * count / samples);
            const vertexIndices = [0, 1, 2].map(j => scene.stride * scene.indices[offset + j]);
            const points = vertexIndices.map(vertex => scene.vertices.subarray(vertex, vertex + 3));
            const normal = scene.vertices.subarray(vertexIndices[0] + 3, vertexIndices[0] + 6);
            const light = 0.51 + 0.67 * Math.max(0, dot(normal, LIGHT_DIRECTION));
            const relief = [0, 8, 9].includes(batch.material) ? 0.78 + 0.46 * ((points[0][1] - scene.low[1]) / span) : 1;
            const rgb = batch.color.map(color => Math.round(255 * clamp(color * light * relief, 0, 1)));
            const uv=vertexIndices.map(index=>scene.stride===8 ? [scene.vertices[index+6],-scene.vertices[index+7]]
                : [scene.vertices[index]/6,-scene.vertices[index+2]/6]);
            faces.push({points, color: "rgb(" + rgb.join(",") + ")", material:batch.material,uv,screen: new Float32Array(6), depth: 0});
        }
    }
    return {
        kind: "canvas2d",
        maxSize: 4096,
        paint(frame) {
            const width = frame.width, height = frame.height;
            ctx.fillStyle = 'rgb('+previewBackground().join(',')+')';
            ctx.fillRect(0, 0, width, height);
            const focal = height / (2 * TAN_HALF_FOV);
            const visible = [];
            for (const face of faces) {
                let depthSum = 0;
                let clipped = false;
                for (let i = 0; i < face.points.length; i++) {
                    const point = face.points[i];
                    const x = point[0] - frame.eye[0];
                    const y = point[1] - frame.eye[1];
                    const z = point[2] - frame.eye[2];
                    const depth = -(x * frame.back[0] + y * frame.back[1] + z * frame.back[2]);
                    if (depth <= frame.near) {
                        clipped = true;
                        break;
                    }
                    const scale = focal / depth;
                    face.screen[2 * i] = width / 2 + scale * (x * frame.right[0] + z * frame.right[2]);
                    face.screen[2 * i + 1] = height / 2 - scale * (x * frame.up[0] + y * frame.up[1] + z * frame.up[2]);
                    depthSum += depth;
                }
                if (!clipped) {
                    face.depth = depthSum/face.points.length;
                    visible.push(face);
                }
            }
            visible.sort((left, right) => right.depth - left.depth);
            for (const face of visible) {
                if(face.sprite){
                    if(!foliage)continue;
                    const [sx,sy,w,h]=face.sprite,scale=focal/face.depth,cell=foliage.width/2;
                    ctx.drawImage(foliage,sx*cell,sy*cell,cell,cell,face.screen[0]-w*scale/2,face.screen[1]-h*scale,w*scale,h*scale);
                    continue;
                }
                ctx.beginPath();
                ctx.moveTo(face.screen[0], face.screen[1]);
                ctx.lineTo(face.screen[2], face.screen[3]);
                ctx.lineTo(face.screen[4], face.screen[5]);
                ctx.closePath();
                ctx.fillStyle = face.color;
                const tex=textures.get(face.material);
                if(tex?.pattern){
                    const [[u0,v0],[u1,v1],[u2,v2]]=face.uv, [x0,y0,x1,y1,x2,y2]=face.screen;
                    const u=(u1-u0)*tex.w,v=(v1-v0)*tex.h,s=(u2-u0)*tex.w,t=(v2-v0)*tex.h,det=u*t-s*v;
                    if(Math.abs(det)>1e-6){
                        const a=((x1-x0)*t-(x2-x0)*v)/det,b=((y1-y0)*t-(y2-y0)*v)/det;
                        const c=(u*(x2-x0)-s*(x1-x0))/det,d=(u*(y2-y0)-s*(y1-y0))/det;
                        tex.pattern.setTransform({a,b,c,d,e:x0-a*u0*tex.w-c*v0*tex.h,f:y0-b*u0*tex.w-d*v0*tex.h});
                        ctx.fillStyle=tex.pattern;
                    }
                }
                ctx.fill();
            }
            return [visible.length, visible.length];
        },
        dispose() {},
    };
}

function connectCanvas(canvas, scene) {
    const gl = canvas.getContext("webgl2", {alpha: false, antialias: true, depth: true, powerPreference: "high-performance"});
    let painter = gl ? webglPainter(gl, scene, invalidate) : canvasPainter(canvas, scene, invalidate);
    scene.center = scene.low.map((value, i) => (value + scene.high[i]) / 2);
    scene.radius = Math.max(0.25, Math.hypot(...scene.high.map((value, i) => value - scene.low[i])) / 2);
    let camera, frame, pendingFrame, pointer;
    let frames = 0;
    let disposed = false;
    const initialTouchAction = canvas.style.touchAction;
    const addedTabIndex = !canvas.hasAttribute("tabindex");
    const handlers = [];
    canvas.style.touchAction = "none";
    if (addedTabIndex) canvas.tabIndex = 0;
    canvas.dataset.renderer = painter.kind;
    canvas.dataset.triangles = String(scene.indices.length / 3);
    canvas.dataset.drawnTriangles = "0";
    canvas.dataset.drawCalls = "0";
    canvas.dataset.frames = "0";

    function draw() {
        pendingFrame = undefined;
        if (disposed || gl?.isContextLost()) return;
        const {width: cssWidth, height: cssHeight} = canvas.getBoundingClientRect();
        if (cssWidth < 1 || cssHeight < 1) return;
        const ratio = Math.min(
            2, window.devicePixelRatio || 1,
            Math.sqrt(4_000_000 / (cssWidth * cssHeight)),
            painter.maxSize / Math.max(cssWidth, cssHeight)
        );
        const width = Math.max(1, Math.floor(cssWidth * ratio));
        const height = Math.max(1, Math.floor(cssHeight * ratio));
        if (canvas.width !== width) canvas.width = width;
        if (canvas.height !== height) canvas.height = height;
        frame = cameraFrame(scene, camera, width, height);
        const [calls, drawn] = painter.paint(frame);
        canvas.dataset.drawCalls = String(calls);
        canvas.dataset.drawnTriangles = String(drawn);
        canvas.dataset.frames = String(++frames);
    }

    function invalidate() {
        if (pendingFrame === undefined && !disposed) {
            pendingFrame = requestAnimationFrame(draw);
        }
    }

    function reset() {
        camera = {yaw: -0.72, pitch: 0.80, zoom: 1, target: scene.center.slice()};
        delete canvas.dataset.focusPlant;
        invalidate();
    }

    function focusPlant(x, z, height, crownRadius, elevation) {
        if (![x, z, height, crownRadius].every(Number.isFinite) || height <= 0 || crownRadius <= 0) return false;
        const trunks = scene.batches.find(batch => batch.material === 5);
        if (!trunks && !Number.isFinite(elevation)) return false;
        let base = Number.isFinite(elevation) ? elevation : Infinity;
        const threshold = Math.max(.75, height * .045);
        for (let i = trunks?.first || 0; !Number.isFinite(elevation) && trunks && i < trunks.first + trunks.count; i++) {
            const offset = scene.indices[i] * scene.stride;
            if (Math.abs(scene.vertices[offset] - x) > threshold || Math.abs(scene.vertices[offset + 2] - z) > threshold) continue;
            base = Math.min(base, scene.vertices[offset + 1]);
        }
        if (!Number.isFinite(base)) return false;
        camera = {yaw: -.76, pitch: .29, zoom: 1, framingRadius: Math.max(height * .72, crownRadius * 1.25, 1),
            target: [x, base + height * .48, z]};
        canvas.dataset.focusPlant = 'true';
        invalidate();
        return true;
    }

    function zoomBy(factor) {
        camera.zoom = clamp(camera.zoom * factor, 0.22, 22);
        invalidate();
    }

    function move(dx, dy, pan) {
        if (pan) {
            const {right, up} = cameraBasis(camera.yaw, camera.pitch);
            const pixels = Math.max(1, canvas.clientHeight);
            const distance = frame ? frame.distance : scene.radius * 3;
            const perPixel = 2 * distance * TAN_HALF_FOV / pixels;
            for (let i = 0; i < 3; i++) {
                camera.target[i] += (-dx * right[i] + dy * up[i]) * perPixel;
            }
        } else {
            camera.yaw -= dx * 0.008;
            camera.pitch = clamp(camera.pitch + dy * 0.008, 0.035, Math.PI / 2 - 0.012);
        }
        invalidate();
    }

    function listen(target, event, callback, options) {
        target.addEventListener(event, callback, options);
        handlers.push(() => target.removeEventListener(event, callback, options));
    }

    listen(canvas, "pointerdown", event => {
        if (pointer || event.button > 2) return;
        pointer = {id: event.pointerId, x: event.clientX, y: event.clientY, pan: event.button !== 0};
        canvas.setPointerCapture(event.pointerId);
        canvas.focus({preventScroll: true});
        event.preventDefault();
    });
    listen(canvas, "pointermove", event => {
        if (pointer?.id !== event.pointerId) return;
        move(event.clientX - pointer.x, event.clientY - pointer.y, pointer.pan || event.shiftKey);
        pointer.x = event.clientX;
        pointer.y = event.clientY;
    });
    function finishPointer(event) {
        if (pointer?.id === event.pointerId) pointer = undefined;
    }
    for (const event of ["pointerup", "pointercancel", "lostpointercapture"]) {
        listen(canvas, event, finishPointer);
    }
    listen(canvas, "wheel", event => {
        const units = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? canvas.clientHeight : 1;
        zoomBy(Math.exp(clamp(-event.deltaY * units * 0.0015, -1.3, 1.3)));
        event.preventDefault();
    }, {passive: false});
    listen(canvas, "contextmenu", event => event.preventDefault());
    listen(canvas, "dblclick", reset);
    listen(canvas, "keydown", event => {
        const directions = {ArrowLeft: [-22, 0], ArrowRight: [22, 0], ArrowUp: [0, -22], ArrowDown: [0, 22]};
        const direction = directions[event.key];
        if (direction) move(...direction, event.shiftKey);
        else if (event.key === "+" || event.key === "=") zoomBy(1.22);
        else if (event.key === "-") zoomBy(1 / 1.22);
        else if (event.key === "Home" || event.key === "0") reset();
        else return;
        event.preventDefault();
    });
    listen(window, "resize", invalidate);
    if (gl) {
        listen(canvas, "webglcontextlost", event => {
            event.preventDefault();
            canvas.dataset.previewStatus = "context-lost";
        });
        listen(canvas, "webglcontextrestored", () => {
            try {
                painter = webglPainter(gl, scene, invalidate);
                canvas.dataset.previewStatus = "ready";
                invalidate();
            } catch {
                canvas.dataset.previewStatus = "error";
            }
        });
    }
    const observer = new ResizeObserver(invalidate);
    const themeObserver = new MutationObserver(invalidate);
    themeObserver.observe(document.documentElement, {attributes: true, attributeFilter: ["data-theme"]});
    observer.observe(canvas);
    reset();
    return {
        renderer: painter.kind,
        reset,
        focusPlant,
        dispose() {
            disposed = true;
            if (pendingFrame !== undefined) cancelAnimationFrame(pendingFrame);
            if (pointer && canvas.hasPointerCapture(pointer.id)) canvas.releasePointerCapture(pointer.id);
            observer.disconnect();
            themeObserver.disconnect();
            for (const remove of handlers) remove();
            painter.dispose();
            canvas.style.touchAction = initialTouchAction;
            if (addedTabIndex) canvas.removeAttribute("tabindex");
        },
    };
}

export async function showPreview(canvas, url) {
    viewers.get(canvas)?.dispose();
    const abort = new AbortController();
    let handle;
    const session = {
        reset() { handle?.reset(); },
        focusPlant(x,z,height,radius,y) { return handle?.focusPlant(x,z,height,radius,y) || false; },
        get renderer() { return handle?.renderer; },
        dispose() {
            abort.abort();
            handle?.dispose();
            handle = undefined;
            if (viewers.get(canvas) === session) {
                viewers.delete(canvas);
                canvas.dataset.previewStatus = "disposed";
            }
        },
    };
    viewers.set(canvas, session);
    canvas.dataset.previewStatus = "loading";
    try {
        const response = await fetch(url, {signal: abort.signal, cache: "no-store"});
        if (!response.ok) {
            throw new Error("无法读取 3D 预览。 HTTP " + response.status);
        }
        if (Number(response.headers.get("content-length")) > MAX_BYTES) {
            throw new Error("3D 预览文件超过浏览器加载上限。");
        }
        const buffer = await response.arrayBuffer();
        abort.signal.throwIfAborted();
        handle = connectCanvas(canvas, parsePreview(buffer));
        canvas.dataset.previewStatus = "ready";
        return session;
    } catch (error) {
        if (viewers.get(canvas) === session) {
            viewers.delete(canvas);
            canvas.dataset.previewStatus = "error";
        }
        throw error;
    }
}
