// Three.js 只是显示器：所有刚体的位置、姿态均由原版 R1 Simulator 提供。
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { attachRevo2Hand } from '/revo2_hand.js';
import { createTable } from './table.js';

const V = THREE.Vector3;
THREE.Object3D.DEFAULT_UP.set(0, 0, 1);

async function geometry({id}) {
  const response = await fetch(`/api/sim/mesh/${id}`);
  if (!response.ok) throw new Error('无法加载 R1 网格');
  const buffer = await response.arrayBuffer(), header = new DataView(buffer);
  if (header.getUint32(0) !== 0x4d4a4d31) throw new Error('R1 网格格式不正确'); // MJM1
  const count = header.getUint32(4, true), faces = header.getUint32(8, true);
  const Indices = header.getUint8(12) === 2 ? Uint16Array : Uint32Array;
  const mesh = new THREE.BufferGeometry();
  mesh.setAttribute('position', new THREE.BufferAttribute(new Float32Array(buffer, 16, 3*count), 3));
  mesh.setIndex(new THREE.BufferAttribute(new Indices(buffer, 16 + 12*count, 3*faces), 1));
  mesh.computeVertexNormals();
  return mesh;
}

function clear(group) {
  group.traverse(o => { o.geometry?.dispose(); o.material?.map?.dispose(); o.material?.dispose(); });
  group.clear();
}

// 相机光轴指向 +X，屏幕右方是 -Y，上方是 +Z。画面投影与估计物体只用于展示，绝不作为物理碰撞体。
const screen = new THREE.Quaternion().setFromRotationMatrix(new THREE.Matrix4().makeBasis(
  new V(0, -1, 0), new V(0, 0, 1), new V(-1, 0, 0)));

export async function makeWorld(root, onFrame, onStatus) {
  const response = await fetch('/api/sim/scene');
  if (!response.ok) throw new Error('R1 场景加载失败，请检查本地模型');
  const info = await response.json();
  const meshes = await Promise.all(info.meshes.map(geometry));
  const renderer = new THREE.WebGLRenderer({antialias:true, alpha:true});
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 1.75));
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(38, 1, .02, 60);
  const controls = new OrbitControls(camera, renderer.domElement);
  Object.assign(controls, {enableDamping:true, maxPolarAngle:1.53, minDistance:.7, maxDistance:14});
  const groups = info.bodies.map(body => { const g = new THREE.Group(); g.name = body.name; scene.add(g); return g; });
  for (const g of info.geoms) {
    if (g.group !== 1 || g.type !== 'mesh') continue;
    const color = new THREE.Color(...g.rgba.slice(0, 3));
    const mesh = new THREE.Mesh(meshes[g.mesh], new THREE.MeshStandardMaterial({color, metalness:.28, roughness:.46}));
    mesh.position.fromArray(g.pos);
    mesh.quaternion.set(g.quat[1], g.quat[2], g.quat[3], g.quat[0]);
    mesh.castShadow = mesh.receiveShadow = true;
    groups[g.body].add(mesh);
  }
  const wrist = scene.getObjectByName('right_wrist_roll_link');
  const hand = wrist && attachRevo2Hand(wrist, {initialPositions:[0,0,0,0,0,0]});
  const table = createTable(scene, camera, root, clear);
  let recorded = false, latest = info.poses;
  scene.add(new THREE.HemisphereLight(0xf3f9ff, 0xb1bddb, 1.55));
  const key = new THREE.DirectionalLight(0xfffaff, 2.25);
  key.position.set(3, -2, 5);
  key.castShadow = true;
  key.shadow.mapSize.set(1024, 1024);
  Object.assign(key.shadow.camera, {left:-2, right:2, top:2, bottom:-2, near:.5, far:15});
  key.shadow.bias = -.00065;
  const rim = new THREE.DirectionalLight(0xaacaff, 1.8);
  rim.position.set(-2, 3, 2);
  scene.add(key, rim);
  const floor = new THREE.Mesh(new THREE.PlaneGeometry(30,30), new THREE.ShadowMaterial({color:0x263460, opacity:.21}));
  floor.receiveShadow = true;
  const grid = new THREE.GridHelper(10, 40, 0x91aad0, 0x91aad0);
  grid.rotation.x = Math.PI / 2;
  grid.material.transparent = true;
  grid.material.opacity = .28;
  for (const radius of [.61, .65]) {
    const ring = new THREE.Mesh(new THREE.RingGeometry(radius-.005,radius,120), new THREE.MeshBasicMaterial({color:0x518aff, transparent:true, opacity:.43}));
    ring.position.z = .004;
    scene.add(ring);
  }
  scene.add(grid, floor);
  const projection = new THREE.Group(), objects = new THREE.Group(), aim = new THREE.Group();
  scene.add(projection, aim);
  const sensor = info.camera;
  const focalWidth = 2 * Math.tan(sensor.hfov * Math.PI / 360);
  let aspect = sensor.aspect, facingScene = false, hasImage = false;

  function reset(behind = false) {
    facingScene = behind && hasImage;
    if (facingScene) {
      // 给投影平面和前景机器人脚下都留白，避免只看到上半身。
      camera.position.set(-2.7,-2.05,1.33);
      controls.target.set(1.08,0,.86);
    } else {
      camera.position.set(1.65,-2.27,1.57);
      controls.target.set(.21,-.09,.68);
    }
    controls.update();
  }
  function tableView(top = false) {
    const [x,y,z] = tablePosition;
    if (top) {
      camera.position.set(x-.01,y,z+Math.max(.98, 1.43/camera.aspect));
      controls.target.set(x,y,z);
    } else {
      camera.position.set(1.08,-1.40,1.66);
      controls.target.set(.255,-.14,.88);
    }
    controls.update();
  }
  let tablePosition = [.49,-.12,.70];
  function show(source) {
    table.group.visible = !source;
    clear(objects); clear(projection); clear(aim);
    hasImage = Boolean(source);
    if (!source) return reset();
    const head = scene.getObjectByName('head_yaw_link');
    projection.position.fromArray(sensor.offset).applyQuaternion(head.quaternion).add(head.position);
    projection.quaternion.copy(head.quaternion);
    projection.rotateY(sensor.pitch * Math.PI / 180);
    const isVideo = source instanceof HTMLVideoElement;
    const texture = isVideo ? new THREE.VideoTexture(source) : new THREE.Texture(source);
    aspect = isVideo ? source.videoWidth / source.videoHeight : source.naturalWidth / source.naturalHeight;
    texture.colorSpace = THREE.SRGBColorSpace;
    texture.needsUpdate = true;
    const width = 2.5 * focalWidth;
    const pane = new THREE.Mesh(new THREE.PlaneGeometry(width, width / aspect),
      new THREE.MeshBasicMaterial({map:texture, transparent:true, opacity:.90}));
    pane.quaternion.copy(screen);
    pane.position.x = 2.5;
    projection.add(pane, objects);
    reset(true);
  }
  function boxes(items) {
    clear(objects);
    for (const item of items) {
      const [top, left, bottom, right] = item.box;
      const u = (left + right)/2000 - .5, v = (top + bottom)/2000 - .5;
      const position = new V(1, -u*focalWidth, -v*focalWidth/aspect).setLength(item.distance_m);
      const width = (right-left) * position.x * focalWidth / 1000;
      const height = (bottom-top) * position.x * focalWidth / (aspect * 1000);
      const geo = new THREE.BoxGeometry(Math.min(width, height)*.55, width, height);
      const box = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({color:0x00c7ac, transparent:true, opacity:.19}));
      box.position.copy(position);
      box.add(new THREE.LineSegments(new THREE.EdgesGeometry(geo), new THREE.LineBasicMaterial({color:0x008f90})));
      objects.add(box);
    }
  }
  function focus(point) {
    clear(aim);
    if (!point) return;
    const torso = scene.getObjectByName('torso_link');
    const worldPoint = new V(...point).applyQuaternion(torso.quaternion).add(torso.position);
    const marker = new THREE.Mesh(new THREE.SphereGeometry(.046,24,16), new THREE.MeshBasicMaterial({color:0x2363ff}));
    marker.position.copy(worldPoint);
    const origin = scene.getObjectByName('right_shoulder_pitch_link').position.clone();
    const line = new THREE.Line(new THREE.BufferGeometry().setFromPoints([origin,worldPoint]),
      new THREE.LineDashedMaterial({color:0x316cff, dashSize:.04, gapSize:.025}));
    line.computeLineDistances();
    aim.add(marker, line);
  }
  function pose(p) {
    groups.forEach((g, i) => {
      g.position.fromArray(p.xpos, 3*i);
      const q = p.xquat, j = 4*i;
      g.quaternion.set(q[j+1], q[j+2], q[j+3], q[j]);
    });
    onFrame(p);
  }
  function resize() {
    if (!root.clientHeight) return;
    renderer.setSize(root.clientWidth, root.clientHeight, false);
    camera.aspect = root.clientWidth / root.clientHeight;
    camera.updateProjectionMatrix();
  }
  let socket, raf, retry, running = false;
  function connect() {
    if (!running) return;
    const stream = socket = new WebSocket(`ws://${location.host}/ws/sim`);
    stream.onmessage = e => {
      if (socket !== stream) return;
      latest = JSON.parse(e.data);
      if (!recorded) pose(latest);
    };
    stream.onclose = () => {
      if (!running || stream !== socket) return;
      onStatus('正在重连…');
      retry = setTimeout(connect, 1500);
    };
  }
  function animate() {
    controls.update();
    renderer.render(scene, camera);
    table.draw();
    raf = requestAnimationFrame(animate);
  }
  root.prepend(renderer.domElement);
  new ResizeObserver(resize).observe(root);
  pose(info.poses); reset();
  return {show, boxes, focus, reset, tableView, toggle:() => reset(!facingScene),
    layout(data) {
      tablePosition = data.table.pos;
      table.load(data);
    },
    mark:table.highlight,
    replay(frame) {
      recorded = !!frame;
      const grip = frame?.grip ?? 0;
      hand?.setImmediate([620,670,730,780,790,760].map(v => grip*v));
      if (frame) table.update(frame.objects);
      pose(frame || latest);
    },
    start() {
      if (running) return;
      running = true;
      resize(); connect(); animate();
    },
    stop() {
      running = false;
      clearTimeout(retry);
      cancelAnimationFrame(raf);
      socket?.close(); socket = null;
      show(null);
    },
  };
}
