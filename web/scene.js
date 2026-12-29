import * as THREE from './vendor/three.module.min.js';
import { STLLoader } from './vendor/STLLoader.js';

const modelURL = new URL('./models/desktop_g/desktop_g.xml', import.meta.url);
const numbers = value => value.trim().split(/\s+/).map(Number);
const vector = value => new THREE.Vector3(...numbers(value));
let assets;

// Local browsers occasionally reset a large mesh transfer. Retry the request
// instead of failing the whole scene; a rejected cache is cleared for recovery.
async function attempt(task, tries = 3) {
  let lastError;
  for (let i = 0; i < tries; i++) {
    try { return await task(); }
    catch (error) {
      lastError = error;
      if (i + 1 < tries) await new Promise(resolve => setTimeout(resolve, 250 * (i + 1)));
    }
  }
  throw lastError;
}

function modelAssets() {
  assets ??= loadModel().catch(error => { assets = null; throw error; });
  return assets;
}

async function loadModel() {
  const modelText = await attempt(async () => {
    const reply = await fetch(modelURL);
    if (!reply.ok) throw Error('无法读取模型文件');
    // A transfer can still fail after the response headers arrive.
    return reply.text();
  });
  const xml = new DOMParser().parseFromString(modelText, 'application/xml');
  const base = xml.querySelector('worldbody > body[name="left_arm_base_link"]');
  if (!base) throw Error('模型缺少单臂基座');
  const meshDirectory = xml.querySelector('compiler').getAttribute('meshdir');
  const loader = new STLLoader();
  const visuals = new Set([...base.querySelectorAll('geom[group="1"]')].map(g => g.getAttribute('mesh')));
  const geometries = new Map(await Promise.all([...visuals].map(async name => {
    const filename = xml.querySelector('asset > mesh[name="' + name + '"]').getAttribute('file');
    const geometry = await attempt(() => loader.loadAsync(new URL(meshDirectory + '/' + filename, modelURL).href));
    return [name, geometry];
  })));
  return {xml, base, geometries};
}

// The pinned MJCF uses hinge joints at each body's origin, in metres and radians.
function makeRig({xml, base, geometries}) {
  const joints = new Map(), materials = new Map();
  function addBody(body) {
    const node = new THREE.Group();
    node.name = body.getAttribute('name');
    node.position.copy(vector(body.getAttribute('pos') || '0 0 0'));
    for (const element of body.children) {
      if (element.tagName === 'joint') {
        joints.set(element.getAttribute('name'), {node, axis:vector(element.getAttribute('axis'))});
      } else if (element.tagName === 'body') {
        node.add(addBody(element));
      } else if (element.tagName === 'geom' && element.getAttribute('group') === '1') {
        const rgba = element.getAttribute('rgba');
        if (!materials.has(rgba)) {
          const [r,g,b] = numbers(rgba);
          materials.set(rgba, new THREE.MeshStandardMaterial({
            color:new THREE.Color().setRGB(r,g,b,THREE.SRGBColorSpace), metalness:.24, roughness:.53,
          }));
        }
        node.add(new THREE.Mesh(geometries.get(element.getAttribute('mesh')), materials.get(rgba)));
      }
    }
    return node;
  }
  const arm = addBody(base);
  const axes = Array.from({length:6}, (_,i) => joints.get('left_arm_joint' + (i+1)));
  const motor = joints.get('left_arm_gripper');
  const fingers = [...xml.querySelectorAll('equality > joint[joint2="left_arm_gripper"]')].map(eq => ({
    joint:joints.get(eq.getAttribute('joint1')), coefficients:numbers(eq.getAttribute('polycoef')),
  }));
  function rotate(joint, position) { joint.node.quaternion.setFromAxisAngle(joint.axis, position); }
  function pose(q, grip) {
    axes.forEach((joint, i) => rotate(joint, q[i]));
    motor.node.visible = Number.isFinite(grip);
    for (const {joint} of fingers) joint.node.visible = motor.node.visible;
    if (!motor.node.visible) return;
    rotate(motor, grip);
    for (const {joint, coefficients:[offset, gain]} of fingers) rotate(joint, offset + gain*grip);
  }
  return {arm, pose};
}

function addLighting(scene) {
  const sky = new THREE.HemisphereLight(0xffffff, 0x929a9d, 1.8);
  sky.position.set(0,0,1);
  scene.add(sky);
  for (const [x,y,z,p] of [[.4,-.8,1.1,2.2],[-.7,.6,.75,1.25]]) {
    const light = new THREE.DirectionalLight(0xfffcf8,p);
    light.position.set(x,y,z);
    scene.add(light);
  }
}

export async function createScene(canvas) {
  const model = await modelAssets();
  const rig = makeRig(model);
  const renderer = new THREE.WebGLRenderer({canvas, antialias:true, alpha:true});
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.75));
  renderer.setClearColor(0xe9efec, 0);
  const scene = new THREE.Scene();
  scene.add(rig.arm);
  addLighting(scene);
  const floor = new THREE.GridHelper(2,40,0xb7c4be,0xd0dad5);
  floor.rotation.x = Math.PI/2;
  floor.position.z = -.003;
  scene.add(floor);
  const camera = new THREE.OrthographicCamera(-1,1,1,-1,.01,5);
  camera.up.set(0,0,1);
  camera.position.set(.45,-1.45,.71);
  camera.lookAt(.012,0,.18);
  camera.updateMatrixWorld();
  function rigMeshes(arm) {
    const meshes = [];
    arm.traverse(part => {
      if (part.isMesh) { part.geometry.computeBoundingBox(); meshes.push(part); }
    });
    return meshes;
  }
  const meshes = rigMeshes(rig.arm);
  let rightRig, rightMeshes;
  const viewMatrix = new THREE.Matrix4(), bounds = new THREE.Box3();
  let previous = [];
  return function draw(q, grip=0, rightPosition = null) {
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (!w || !h) return;
    const ratio = renderer.getPixelRatio();
    const resized = canvas.width !== Math.floor(w*ratio) || canvas.height !== Math.floor(h*ratio);
    const position = rightPosition ? [...q, grip, ...rightPosition] : [...q, grip];
    if (!resized && position.length === previous.length &&
        position.every((value, i) => value === previous[i])) return;
    if (resized) renderer.setSize(w,h,false);
    if (rightPosition && !rightRig) {
      rightRig = makeRig(model);
      rightRig.arm.position.y = -.30;
      scene.add(rightRig.arm);
      rightMeshes = rigMeshes(rightRig.arm);
    }
    rig.arm.position.y = rightPosition ? .30 : 0;
    rig.pose(q,grip);
    rig.arm.updateMatrixWorld(true);
    if (rightRig) rightRig.arm.visible = Boolean(rightPosition);
    if (rightPosition) {
      rightRig.pose(rightPosition.slice(0, 6), rightPosition[6]);
      rightRig.arm.updateMatrixWorld(true);
    }
    const aspect = w/h;
    let half = Math.max(.257,.36/aspect);
    // Keep a steady view around the base; allow space for fully extended poses.
    for (const mesh of rightPosition ? [...meshes, ...rightMeshes] : meshes) {
      viewMatrix.multiplyMatrices(camera.matrixWorldInverse, mesh.matrixWorld);
      bounds.copy(mesh.geometry.boundingBox).applyMatrix4(viewMatrix);
      const x = Math.max(Math.abs(bounds.min.x), Math.abs(bounds.max.x));
      const y = Math.max(Math.abs(bounds.min.y), Math.abs(bounds.max.y));
      half = Math.max(half, x/(.94*aspect), y/.94);
    }
    camera.left = -half*aspect; camera.right = half*aspect;
    camera.top = half; camera.bottom = -half;
    camera.updateProjectionMatrix();
    renderer.render(scene,camera);
    previous = position;
  };
}

// All four preview images share this workspace and the single-arm MJCF meshes.
// The wrist transforms are illustrative, using the same mount as the offline demo.
function createPreviewWorld(model) {
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0xe7ebf0);
  addLighting(scene);
  const left = makeRig(model);
  const right = makeRig(model);
  left.arm.position.y = .30;
  right.arm.position.y = -.30;
  scene.add(left.arm, right.arm);

  const geometries = new Set();
  const materials = new Set();
  const add = (geometry, color, x, y, z) => {
    const material = new THREE.MeshStandardMaterial({color, roughness:.83});
    const mesh = new THREE.Mesh(geometry, material);
    geometries.add(geometry);
    mesh.position.set(x,y,z);
    scene.add(mesh);
    return mesh;
  };
  const box = (x,y,z,w,d,h,color) => add(new THREE.BoxGeometry(w,d,h),color,x,y,z);
  const cylinder = (x,y,z,r,h,color) => {
    const mesh = add(new THREE.CylinderGeometry(r,r,h,40),color,x,y,z);
    mesh.rotation.x = Math.PI/2;
    return mesh;
  };
  box(.24,0,-.030,2.35,2.2,.050,0xcbd3db);
  const grid = new THREE.GridHelper(2.1,42,0xb5bfc9,0xc2cbd3);
  grid.rotation.x = Math.PI/2;
  grid.position.set(.24,0,-.004);
  scene.add(grid);
  geometries.add(grid.geometry);
  box(.57,0,.001,.62,.87,.010,0x62777c);
  box(.57,0,.008,.60,.85,.005,0xa9c0ba);
  for (const x of [.304,.834]) {
    for (const y of [-.389,.389]) {
      const signX = x < .57 ? 1 : -1;
      const signY = y < 0 ? 1 : -1;
      box(x+signX*.015,y,.011,.034,.004,.002,0x697f7c);
      box(x,y+signY*.015,.011,.004,.034,.002,0x697f7c);
    }
  }
  for (const x of [.40,.48,.56,.64,.72]) box(x,0,.011,.034,.004,.002,0xe1e4d9);
  box(.59,.19,.046,.085,.070,.071,0xc66e4b).rotation.z = -.25;
  cylinder(.65,-.17,.044,.045,.068,0x458d9a);
  const ring = add(new THREE.TorusGeometry(.053,.007,10,48),0xe6b35f,.73,.11,.018);
  ring.rotation.x = .02;
  box(.52,-.27,.029,.07,.046,.036,0xe5c48f).rotation.z = .21;

  function wristCamera(rig) {
    const camera = new THREE.PerspectiveCamera(62,1,.01,4);
    camera.position.set(.105,0,.054);
    camera.up.set(.48,0,.88).normalize();
    camera.lookAt(.105+.88,0,.054-.48);
    rig.arm.getObjectByName('left_arm_link6').add(camera);
    return camera;
  }
  function externalCamera(position,target,fov) {
    const camera = new THREE.PerspectiveCamera(fov,1,.02,8);
    camera.up.set(0,0,1);
    camera.position.set(...position);
    camera.lookAt(...target);
    return camera;
  }
  const cameras = {
    left:wristCamera(left),
    head:externalCamera([-.47,0,1.04],[.38,0,.13],50),
    right:wristCamera(right),
    pose:externalCamera([1.16,-1.35,.83],[.28,0,.16],42),
  };
  scene.traverse(object => {
    if (object.material) {
      for (const m of [].concat(object.material)) materials.add(m);
    }
  });
  function pose(time) {
    for (const [rig,direction,phase] of [[left,-1,0],[right,1,1.6]]) {
      const wave = Math.sin(time*.48+phase), sway = Math.sin(time*.32+phase);
      rig.pose([direction*(.15+.07*sway),1.06+.14*wave,-1.35+.07*sway,
                .73-.08*wave,direction*.05*wave,.035*sway],.43+.19*wave);
    }
  }
  function dispose() {
    // STL geometries are cached across single-arm, preview and replay renderers.
    geometries.forEach(geometry => geometry.dispose());
    materials.forEach(material => material.dispose());
  }
  return {scene,cameras,pose,dispose};
}

export async function createDualPreview(canvases) {
  const model = await modelAssets();
  const panels = ['left','head','right','pose'].map(id => ({
    id, canvas:canvases[id], context:canvases[id].getContext('2d', {alpha:false}),
  }));
  if (panels.some(panel => !panel.context)) throw Error('2D canvas unavailable');
  const renderer = new THREE.WebGLRenderer({antialias:true, powerPreference:'low-power'});
  const world = createPreviewWorld(model);
  const verticalFovs = {left:62,head:50,right:62,pose:42};
  let active = false, disposed = false, frame = 0, lastFrame = -Infinity;
  const epoch = performance.now();
  function render(now) {
    if (disposed || !active || document.hidden) return;
    if (now - lastFrame >= 1000/12) {
      lastFrame = now;
      let width = 0, height = 0;
      for (const panel of panels) {
        const w = panel.canvas.clientWidth, h = panel.canvas.clientHeight;
        const scale = Math.min(window.devicePixelRatio || 1,1.5,1040/Math.max(w,h,1));
        panel.w = Math.round(w*scale);
        panel.h = Math.round(h*scale);
        width = Math.max(width,panel.w);
        height = Math.max(height,panel.h);
      }
      if (width && height) {
        if (renderer.domElement.width !== width || renderer.domElement.height !== height) {
          renderer.setSize(width,height,false);
        }
        world.pose((now-epoch)/1000);
        for (const {id,canvas,context,w,h} of panels) {
          if (!w || !h) continue;
          if (canvas.width !== w || canvas.height !== h) { canvas.width=w; canvas.height=h; }
          const camera = world.cameras[id];
          camera.aspect = w/h;
          // Preserve the workspace horizontally in narrow tiles as well.
          camera.fov = THREE.MathUtils.radToDeg(2*Math.atan(
            Math.tan(THREE.MathUtils.degToRad(verticalFovs[id]/2))*Math.max(1,1.34/camera.aspect)));
          camera.updateProjectionMatrix();
          renderer.setViewport(0,0,w,h);
          renderer.render(world.scene,camera);
          context.drawImage(renderer.domElement,0,height-h,w,h,0,0,w,h);
        }
      }
    }
    frame = requestAnimationFrame(render);
  }
  function reschedule() {
    cancelAnimationFrame(frame);
    if (active && !document.hidden && !disposed) frame = requestAnimationFrame(render);
  }
  function start() { active = true; lastFrame = -Infinity; reschedule(); }
  function stop() { active = false; reschedule(); }
  function dispose() {
    if (disposed) return;
    disposed = true;
    stop();
    document.removeEventListener('visibilitychange',reschedule);
    world.dispose();
    renderer.dispose();
    renderer.forceContextLoss();
  }
  document.addEventListener('visibilitychange',reschedule);
  start();
  return {start,stop,dispose};
}
