// R1 robot_view 前端
//
// 1. GET /api/scene       body / 几何体 / 网格清单 + 当前一帧各 body 的世界位姿 + 模式
// 2. GET /api/mesh/<i>    每个网格的顶点和三角形（二进制，格式见 robot_view/scene_export.py）
// 3. 每个 body 建一个 THREE.Group，几何体按"相对 body 的偏移"挂进去
// 4. WS /ws               服务每秒推约 30 帧 {t, rtf, xpos, xquat}；每次渲染把各 Group 放到最新一帧的位姿上。
//    浏览器不做运动学，位姿全由 MuJoCo 算好给过来（仿真模式下是物理线程 mj_step 的结果）
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { attachRevo2Hand } from '/static/revo2_hand.js';

THREE.Object3D.DEFAULT_UP.set(0, 0, 1); // MuJoCo 是 Z 轴朝上（three.js 默认 Y 朝上）

const $ = (s) => document.querySelector(s);

// ---------------------------------------------------------------- three.js 基础：渲染器、相机、灯光
const viewport = $('#viewport');
const renderer = new THREE.WebGLRenderer({ antialias: true });
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;
viewport.prepend(renderer.domElement);

const scene3 = new THREE.Scene();
scene3.background = new THREE.Color(0x1a2230);

const camera = new THREE.PerspectiveCamera(45, 1, 0.02, 200);
camera.position.set(2.2, -2.2, 1.5);                 // 右前方斜上看
const controls = new OrbitControls(camera, renderer.domElement);
controls.target.set(0, 0, 0.75);                     // 盯着骨盆附近（站立时骨盆离地约 0.74 m）
controls.enableDamping = true;

scene3.add(new THREE.HemisphereLight(0xdfe8ff, 0x303a48, 0.9));
const sun = new THREE.DirectionalLight(0xffffff, 2.2);
sun.position.set(3, -2.5, 6);
sun.castShadow = true;
sun.shadow.mapSize.set(2048, 2048);
Object.assign(sun.shadow.camera, { near: 0.5, far: 20, left: -3, right: 3, top: 3, bottom: -3 });
sun.shadow.bias = -0.0005;
scene3.add(sun);

function resize() {
  const w = viewport.clientWidth, h = viewport.clientHeight;
  renderer.setSize(w, h, false);
  camera.aspect = w / h;
  camera.updateProjectionMatrix();
}
window.addEventListener('resize', resize);
resize();

// ---------------------------------------------------------------- 几何体
const quatMj = (q) => new THREE.Quaternion(q[1], q[2], q[3], q[0]); // MuJoCo (w,x,y,z) → three (x,y,z,w)

function parseMesh(buf) {
  const dv = new DataView(buf);
  const magic = String.fromCharCode(dv.getUint8(0), dv.getUint8(1), dv.getUint8(2), dv.getUint8(3));
  if (magic !== 'MJM1') throw new Error('网格数据格式不对: ' + magic);
  const nvert = dv.getUint32(4, true), nface = dv.getUint32(8, true), idxBytes = dv.getUint8(12);
  const verts = new Float32Array(buf, 16, nvert * 3);
  const off = 16 + nvert * 12;
  const faces = idxBytes === 2 ? new Uint16Array(buf, off, nface * 3) : new Uint32Array(buf, off, nface * 3);
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(verts, 3));
  g.setIndex(new THREE.BufferAttribute(faces, 1));
  g.computeVertexNormals();
  return g;
}

function checkerTexture() {                          // 地板棋盘格，1 m 一格
  const px = 64, cv = document.createElement('canvas');
  cv.width = cv.height = 2 * px;
  const ctx = cv.getContext('2d');
  for (let i = 0; i < 2; i++) for (let j = 0; j < 2; j++) {
    ctx.fillStyle = (i + j) % 2 ? '#3b4f66' : '#2a3b50';
    ctx.fillRect(i * px, j * px, px, px);
  }
  const tex = new THREE.CanvasTexture(cv);
  tex.wrapS = tex.wrapT = THREE.RepeatWrapping;
  tex.magFilter = THREE.NearestFilter;
  return tex;
}

// 非网格的基本形状。MuJoCo 的 size 是"半尺寸"，three.js 要全尺寸，所以多处乘 2
function primitiveGeometry(g) {
  const s = g.size;
  switch (g.type) {
    case 'sphere': return new THREE.SphereGeometry(s[0], 24, 16);
    case 'box': return new THREE.BoxGeometry(2 * s[0], 2 * s[1], 2 * s[2]);
    case 'capsule': { const geo = new THREE.CapsuleGeometry(s[0], 2 * s[1], 8, 24); geo.rotateX(Math.PI / 2); return geo; }
    case 'cylinder': { const geo = new THREE.CylinderGeometry(s[0], s[0], 2 * s[1], 32); geo.rotateX(Math.PI / 2); return geo; }
    case 'ellipsoid': { const geo = new THREE.SphereGeometry(1, 24, 16); geo.scale(s[0], s[1], s[2]); return geo; }
    case 'plane': { const sx = s[0] > 0 ? 2 * s[0] : 40, sy = s[1] > 0 ? 2 * s[1] : 40; return new THREE.PlaneGeometry(sx, sy); }
    default: return null;
  }
}

// ---------------------------------------------------------------- 建场景
async function buildScene() {
  const info = await (await fetch('/api/scene')).json();

  // 网格（42 个，并行下载）
  let done = 0;
  const geos = await Promise.all(info.meshes.map(async (m) => {
    const res = await fetch(`/api/mesh/${m.id}`);
    if (!res.ok) throw new Error(`网格 ${m.id} 下载失败 (${res.status})`);
    const g = parseMesh(await res.arrayBuffer());
    $('#info').textContent = `正在下载网格 ${++done}/${info.meshes.length}…`;
    return g;
  }));

  // 每个 body 一个 Group（body 0 = world）
  const groups = info.bodies.map((b) => { const grp = new THREE.Group(); grp.name = b.name; scene3.add(grp); return grp; });

  // 几何体：只画显示用的（group 1）和挂在 world 上的（地板）；碰撞体（group 0）不画
  let shown = 0;
  for (const g of info.geoms) {
    const onWorld = g.body === 0;
    if (!(g.group === 1 || onWorld)) continue;
    const geo = g.type === 'mesh' ? geos[g.mesh] : primitiveGeometry(g);
    if (!geo) continue;
    const mat = g.type === 'plane'
      ? new THREE.MeshStandardMaterial({ map: (() => { const t = checkerTexture(); t.repeat.set(20, 20); return t; })(), roughness: 0.9 })
      : new THREE.MeshStandardMaterial({ color: new THREE.Color(g.rgba[0], g.rgba[1], g.rgba[2]), roughness: 0.55, metalness: 0.15, flatShading: true });
    const mesh = new THREE.Mesh(geo, mat);
    mesh.position.fromArray(g.pos);               // 相对所在 body
    mesh.quaternion.copy(quatMj(g.quat));
    mesh.castShadow = g.type !== 'plane';
    mesh.receiveShadow = true;
    groups[g.body].add(mesh);
    shown++;
  }

  // 右手腕装上 Revo 2 灵巧手渲染（增量叠加，不影响 R1 原有渲染、仿真或真机动作）
  const rightWrist = groups.find((grp) => grp.name === 'right_wrist_roll_link');
  S.hand = rightWrist ? attachRevo2Hand(rightWrist, { initialPositions: info.poses?.hand?.positions || [0, 0, 0, 0, 0, 0] }) : null;

  // 先用 /api/scene 里带的那一帧摆好，页面一打开就有东西；之后由 WebSocket 推来的帧不断更新
  S.groups = groups;
  S.info = info;
  S.latest = info.poses;
  S.label = `${info.model} · 画了 ${shown} 个几何体`;
  window.__robotView = { bodies: info.nbody, meshes: geos.length, shown, mode: info.mode, handMounted: !!S.hand };   // 给自动检查用
}

// ---------------------------------------------------------------- 每帧位姿
const S = { groups: null, info: null, latest: null, hand: null, camOn: false, label: '', frames: 0, ws: 'connecting' };
const MODE_TEXT = { sim: '本地仿真', twin: '数字孪生（真机实测）' };
const HAND_LABEL = { rock: '✊ 石头', scissors: '✌️ 剪刀', paper: '✋ 布', ready: '预备' };

$('#cam-mirror').onchange = (e) => $('#cam-img').classList.toggle('mirror', e.target.checked);

function syncCameraBox(hand) {
  const want = !!(hand && hand.camera);
  if (want !== S.camOn) {
    S.camOn = want;
    $('#cam-box').hidden = !want;
    $('#cam-img').src = want ? `/api/hand/camera.mjpeg?t=${Date.now()}` : '';
  }
  if (want) {
    const g = HAND_LABEL[hand.gesture] || hand.gesture || '—';
    const txt = hand.human
      ? `你出 ${HAND_LABEL[hand.human] || hand.human} → 我出 ${g}${hand.latency_ms != null ? ` (${hand.latency_ms} ms)` : ''}`
      : `摄像头 · 当前：${g}`;
    $('#cam-status').textContent = txt;
  }
}

// 把每个 body 的 Group 放到 MuJoCo 算好的世界位姿上。浏览器不做运动学
function applyPoses(p) {
  const { xpos, xquat } = p;
  S.groups.forEach((grp, b) => {
    grp.position.set(xpos[3 * b], xpos[3 * b + 1], xpos[3 * b + 2]);
    grp.quaternion.set(xquat[4 * b + 1], xquat[4 * b + 2], xquat[4 * b + 3], xquat[4 * b]); // (w,x,y,z) → (x,y,z,w)
  });
  if (S.hand && p.hand?.positions) S.hand.setTarget(p.hand.positions, p.hand.speed || 1000);
}

function connect() {
  const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`);
  ws.onopen = () => { S.ws = 'ok'; };
  ws.onmessage = (ev) => { S.latest = JSON.parse(ev.data); S.frames++; };
  ws.onclose = () => { S.ws = 'closed'; setTimeout(connect, 1000); };   // 服务重启后自动重连
}

function updateLabel() {
  const p = S.latest;
  const parts = [MODE_TEXT[S.info.mode] || S.info.mode, S.label];
  if (S.info.mode === 'sim') {
    parts.push(`仿真时间 ${p.t.toFixed(1)} s · 实时率 ${p.rtf.toFixed(2)}`);
    if (p.arm_w > 0) parts.push(`arm_sdk 权重 ${p.arm_w.toFixed(2)}（正在执行动作）`);
  }
  if (S.info.mode === 'twin') {
    parts.push(p.connected ? `rt/lowstate ${p.lowstate_hz.toFixed(0)} Hz`
      : `⚠ 没收到新的 rt/lowstate（${p.lowstate_age == null ? '从没收到' : p.lowstate_age.toFixed(1) + ' s'}），画面不是真机当前姿态`);
    if (p.arm_w > 0) parts.push(`已发到真机的 arm_sdk 权重 ${p.arm_w.toFixed(2)}`);
  }
  if (p.hand) {
    const g = HAND_LABEL[p.hand.gesture] || p.hand.gesture || '自定义';
    const src = p.hand.connected ? 'Revo 2 真手' : 'Revo 2 仿真';
    parts.push(`${src}：${g}`);
    syncCameraBox(p.hand);
  }
  if (S.ws !== 'ok') parts.push('⚠ 与服务断开，重连中…');
  $('#info').textContent = parts.join(' · ');
  window.__robotView.frames = S.frames;
  window.__robotView.t = p.t;
}

let prevT = performance.now();
function animate(now = performance.now()) {
  requestAnimationFrame(animate);
  const dt = Math.min(0.05, Math.max(0, (now - prevT) / 1000));
  prevT = now;
  if (S.latest) applyPoses(S.latest);
  if (S.hand) S.hand.step(dt);
  controls.update();
  renderer.render(scene3, camera);
}

buildScene().then(() => {
  $('#review-link').hidden = false;   // 两种模式都有审核页面（孪生模式下只能查看，不能发送）
  connect();
  animate();
  setInterval(updateLabel, 250);
}).catch((e) => {
  $('#info').textContent = '加载失败: ' + e.message;
  console.error(e);
});
