// 外观独立于仿真；关节姿态、碰撞检查和回放仍来自同一组刚体。
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { attachRevo2Hand } from '/revo2_hand.js';
import { createTable } from './table.js';
import { applyReplayGrip, createPickup } from './pickup.js';

const V = THREE.Vector3;
// Revo2 显示模型：拇指尖、拇指根、食指、中指、无名指、小指。0 张开，1000 弯曲。
// 预备时握拳，最后一拍才将拇指扣紧或张开手指；石头也有明确的收指动作。
const readyFist = [450,500,860,860,860,860];
const handShapes = {
  rock: [720,800,1000,1000,1000,1000],
  paper: [0,0,0,0,0,0],
  scissors: [720,800,0,0,1000,1000],
};
THREE.Object3D.DEFAULT_UP.set(0, 0, 1);

async function geometry({id}, signal) {
  const response = await fetch(`/api/sim/mesh/${id}`, {signal});
  if (!response.ok) throw new Error('无法加载机器人网格');
  const buffer = await response.arrayBuffer(), header = new DataView(buffer);
  if (header.getUint32(0) !== 0x4d4a4d31) throw new Error('机器人网格格式不正确'); // MJM1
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

// Plain rounded shells replace the original head, chest and hip meshes, including
// any molded marks. Dimensions are in the local frame of each moving joint.
function shell(parent, size, center, radius, color, lit = false) {
  const g = new THREE.BoxGeometry(...size, 14, 14, 14);
  const inner = new V(...size).multiplyScalar(.5).subScalar(radius);
  const lower = inner.clone().negate();
  const p = new V(), q = new V(), vertices = g.attributes.position;
  for (let i = 0; i < vertices.count; i++) {
    p.fromBufferAttribute(vertices, i);
    q.copy(p).clamp(lower, inner);
    p.sub(q).setLength(radius).add(q);
    vertices.setXYZ(i, p.x, p.y, p.z);
  }
  g.computeVertexNormals();
  const material = lit ? new THREE.MeshBasicMaterial({color}) : new THREE.MeshStandardMaterial({color, roughness:.42, metalness:.16});
  const part = new THREE.Mesh(g, material);
  part.position.fromArray(center);
  part.castShadow = part.receiveShadow = !lit;
  parent.add(part);
}

const shells = new Map([
  ['head_yaw_link', head => {
    shell(head, [.144,.172,.14], [.012,0,-.004], .048, 0xf2f6ff);
    shell(head, [.070,.155,.095], [.061,0,-.004], .033, 0x142138);
    for (const y of [-.032,.032]) shell(head, [.009,.014,.033], [.096,y,-.003], .004, 0x7deaff, true);
  }],
  ['head_pitch_link', neck => shell(neck, [.068,.074,.103], [0,-.03155,.035], .023, 0x485877)],
  ['pelvis', hips => shell(hips, [.113,.155,.131], [.026,0,-.052], .043, 0xe7edfa)],
  ['torso_link', chest => {
    shell(chest, [.119,.135,.145], [0,0,.071], .04, 0x536381);
    shell(chest, [.148,.183,.177], [-.003,0,.164], .057, 0xf2f6ff);
    shell(chest, [.006,.055,.009], [.071,0,.176], .003, 0x477deb);
  }],
]);

export async function makeWorld(root, onFrame, onStatus, signal) {
  const response = await fetch('/api/sim/scene', {signal});
  if (!response.ok) throw new Error('机器人场景加载失败，请检查模型文件');
  const info = await response.json();
  const visible = info.geoms.filter(g => g.group === 1 && g.type === 'mesh' && !shells.has(info.bodies[g.body].name));
  const needed = new Set(visible.map(g => g.mesh));
  const meshes = await Promise.all(info.meshes.map(mesh => needed.has(mesh.id) ? geometry(mesh, signal) : null));
  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({antialias:true, alpha:true});
  } catch {
    throw new Error('无法显示机器人，请使用支持 WebGL 2 的浏览器，开启硬件加速后刷新');
  }
  const gl = renderer.getContext(), pixelRatio = Math.min(window.devicePixelRatio, 1.75);
  renderer.setPixelRatio(pixelRatio);
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(38, 1, .02, 60);
  const controls = new OrbitControls(camera, renderer.domElement);
  Object.assign(controls, {enableDamping:true, maxPolarAngle:1.53, minDistance:.7, maxDistance:14});
  const groups = info.bodies.map(body => { const g = new THREE.Group(); g.name = body.name; scene.add(g); return g; });
  for (const group of groups) shells.get(group.name)?.(group);
  for (const g of visible) {
    const color = new THREE.Color(...g.rgba.slice(0, 3));
    const mesh = new THREE.Mesh(meshes[g.mesh], new THREE.MeshStandardMaterial({color, metalness:.28, roughness:.46}));
    mesh.position.fromArray(g.pos);
    mesh.quaternion.set(g.quat[1], g.quat[2], g.quat[3], g.quat[0]);
    mesh.castShadow = mesh.receiveShadow = true;
    groups[g.body].add(mesh);
  }
  const wrist = scene.getObjectByName('right_wrist_roll_link');
  const hand = wrist && attachRevo2Hand(wrist, {initialPositions:handShapes.paper});
  // Share both the in-flight request and the decoded frames. A failed warmup is retryable.
  let handTrack;
  function loadHand() {
    handTrack ??= fetch('/api/sim/hand', {signal:AbortSignal.timeout(12000)}).then(async response => {
      if (!response.ok) throw new Error();
      const track = await response.json();
      const {frames, show_s, rest_s} = track;
      if (!(0 < show_s && show_s < rest_s && rest_s < frames.at(-1).t)) throw new Error();
      return track;
    }).catch(error => {
      handTrack = null;
      throw new Error(error.name === 'TimeoutError' ? '猜拳动作加载超时，请重试' : '无法加载猜拳动作，请检查网络后重试');
    });
    return handTrack;
  }
  if (hand) loadHand().catch(() => {});
  const table = createTable(scene, camera, root, clear);
  let recorded = false, latest = info.poses, cancelHand, handFrame, redraw = false;
  const contextError = 'WebGL 连接中断，请刷新页面重试';
  renderer.domElement.addEventListener('webglcontextlost', () => {
    cancelHand?.(new Error(contextError));
    onStatus(contextError);
  });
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
  const aim = new THREE.Group();
  scene.add(aim);

  function reset() {
    if (handFrame) return;
    camera.position.set(2.42,-1.45,1.79);
    controls.target.set(.23,-.08,.625);
    controls.update();
  }
  function tableView(top = false) {
    if (handFrame) return;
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
  function guessView() {
    if (handFrame) return;
    const [x,y,z] = tablePosition, distance = Math.max(1.61, 1.54/camera.aspect);
    controls.target.set(x-.18, y, z+.238);
    camera.position.copy(controls.target).addScaledVector(new V(.80,0,.60), distance);
    controls.update();
  }
  let tablePosition = [.49,-.12,.70];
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
  // Interpolate between measured MuJoCo poses rather than quantizing the
  // tracking input to the 25 Hz replay frames. Wrist and fingers run separately.
  const endPos = new V(), endQuat = new THREE.Quaternion();
  function handPose(a, b, mix, stamp) {
    groups.forEach((g,i) => {
      const k = 3*i, j = 4*i, qa = a.xquat, qb = b.xquat;
      g.position.fromArray(a.xpos,k).lerp(endPos.fromArray(b.xpos,k),mix);
      g.quaternion.set(qa[j+1],qa[j+2],qa[j+3],qa[j]).slerp(
        endQuat.set(qb[j+1],qb[j+2],qb[j+3],qb[j]),mix);
    });
    const angle = key => THREE.MathUtils.lerp(a.joints_deg[key], b.joints_deg[key], mix);
    onFrame({motion:'rps',t:stamp,rtf:1,joints_deg:{head_yaw:angle('head_yaw'),right_shoulder_pitch:angle('right_shoulder_pitch')}});
  }

  // During warmup and play, do not queue stale poses behind a slow GPU.
  const preview = root.querySelector('#eyes');
  let pendingDraw;
  function releaseDraw() {
    if (pendingDraw && !gl.isContextLost()) gl.deleteSync(pendingDraw);
    pendingDraw = null;
  }

  // Only take over this viewer's display. An incoming shared motion still wins.
  async function playHand(getGesture, signal, windupMs = 690, onReveal, rhythm) {
    signal?.throwIfAborted();
    if (!running || !hand) throw new Error('机器人手部尚未准备好');
    if (renderer.getContext().isContextLost()) throw new Error(contextError);
    if (recorded || cancelHand || latest.motion) throw new Error('请等当前仿真动作结束');
    return new Promise((resolve, reject) => {
      let start, target;
      const cancel = cancelHand = (error = new DOMException('猜拳已中止', 'AbortError')) => finish(error);
      const abort = () => cancel();
      function finish(error) {
        if (cancelHand !== cancel) return;
        cancelHand = handFrame = null;
        signal?.removeEventListener('abort', abort);
        if (start) {
          controls.enabled = table.group.visible = aim.visible = true;
          releaseDraw();
          renderer.shadowMap.autoUpdate = true;
          if (renderer.getPixelRatio() !== pixelRatio) renderer.setPixelRatio(pixelRatio);
          camera.position.copy(start);
          controls.target.copy(target);
          controls.update();
          hand.setImmediate(handShapes.paper);
          try { pose(latest); } catch (e) { return reject(e); }
        }
        if (error) reject(error); else resolve();
      }
      signal?.addEventListener('abort', abort, {once:true});
      loadHand().then(({frames, show_s, rest_s}) => {
        if (cancelHand !== cancel) return;
        start = camera.position.clone();
        target = controls.target.clone();
        controls.enabled = table.group.visible = aim.visible = false;
        // Avoid competing with the camera worker for a full shadow pass on every wrist update.
        renderer.shadowMap.autoUpdate = false;
        const eye = new V(), center = new V(.22,-.145,1.095), look = new V();
        const index = hand.root.getObjectByName('index'), middle = hand.root.getObjectByName('middle');
        const started = performance.now();
        let last = started, gesture, revealed = false, revealAt, foldAt, fromPose, fromShape, i = 0;
        const held = frames.findLast(f => f.t <= rest_s);
        let sampleTime = 0, previousPose = -1, height = .35, slowFrames = 0;
        const fingers = Array(6).fill(0);
        handFrame = () => {
          const now = performance.now(), dt = Math.min(100, now-last);
          last = now;
          const elapsed = now-started, measured = rhythm?.();
          if (measured != null) {
            // Lower only the 3D backing resolution during a slow camera round.
            // Keep the preview, model input and UI text at their original sizes.
            if (!gesture && dt > 60 && ++slowFrames === 2 && pixelRatio > .8) {
              renderer.setPixelRatio(.8);
              redraw = true;
            }
            // A time-based low-pass filter keeps intermediate positions on slow
            // video frames without imposing a fixed beat or queuing old waves.
            // Zero means the third downstroke landed. Draw the low pose just
            // once; don't spend the decisive frames rendering wrist jitter.
            if (measured === 0) height = 0;
            else height += (measured-height)*(1-Math.exp(-dt/38));
          }
          const raiseMs = measured == null ? windupMs : 370;
          const raise = Math.min(1, elapsed/raiseMs);
          // Keep this camera, arm and scene for the entire match. The next
          // round is already tracking during the reveal; follow an early lift.
          if (revealed && foldAt == null && (now-revealAt >= 1050 ||
              (now-revealAt >= 330 && (height > .54 || getGesture())))) foldAt = now;
          let back = foldAt == null ? 0 : THREE.MathUtils.smoothstep(now-foldAt,0,210);
          if (back === 1) {
            gesture = foldAt = undefined;
            revealed = false;
            previousPose = -1;
            back = 0;
          }
          const wristTime = measured == null ? show_s : THREE.MathUtils.lerp(1.88,1.60,height);
          if (!gesture) {
            sampleTime = measured == null ? raise*wristTime : Math.min(1.60,raise*1.60) +
              (wristTime-1.60)*THREE.MathUtils.smoothstep(raise,.7,1);
            const requested = getGesture();
            if (requested && (measured != null || raise >= 1)) {
              if (!Object.hasOwn(handShapes,requested)) throw new Error('无法识别机器人手势');
              gesture = requested;
              // Start exactly at the last displayed pose, including fractional frames.
              fromPose = {
                xpos: groups.flatMap(g => g.position.toArray()),
                xquat: groups.flatMap(({quaternion:q}) => [q.w,q.x,q.y,q.z]),
                joints_deg: frames[i].joints_deg,
              };
              fromShape = [...hand.current];
              // Start flexing on this draw even on a low-refresh display.
              revealAt = now - Math.min(32,dt);
            }
          }
          const since = gesture ? now-revealAt : 0;
          const returning = foldAt != null;
          const flash = gesture ? THREE.MathUtils.smoothstep(since,0,gesture === 'rock' ? 68 : 96) : 0;
          if (!gesture) {
            if (!redraw && raise === 1 && Math.abs(sampleTime-previousPose)<.0035) return false;
            const curl = THREE.MathUtils.smoothstep(raise,.22,.88);
            for (let k=0; k<6; k++) fingers[k] = readyFist[k]*curl;
          } else {
            if (!redraw && revealed && since > 300 && !returning && previousPose === rest_s) return false;
            for (let k=0; k<6; k++) {
              const extended = THREE.MathUtils.lerp(fromShape[k],handShapes[gesture][k],flash);
              fingers[k] = THREE.MathUtils.lerp(extended,readyFist[k],back);
            }
            sampleTime = returning ? wristTime : since >= 300 ? rest_s : show_s+.34;
          }
          hand.setImmediate(fingers);
          if (gesture === 'scissors') {
            const spread = flash*(1-back);
            index.rotation.y = -.27*spread;
            middle.rotation.y = .19*spread;
          }
          const zoom = THREE.MathUtils.smoothstep(gesture ? Math.max(raise,flash) : raise,0,1);
          const push = THREE.MathUtils.smoothstep(since,0,160)*(returning ? 1-back : 1);
          eye.set(.96-.10*push + Math.max(0,.72/camera.aspect-.7),-.24,1.16);
          camera.position.lerpVectors(start,eye,zoom);
          camera.lookAt(look.lerpVectors(target,center,zoom));
          while (i > 0 && frames[i].t > sampleTime) i--;
          while (i+1 < frames.length && frames[i+1].t <= sampleTime) i++;
          const a=frames[i], b=frames[i+1] || a;
          if (returning) {
            handPose(held,a,back,elapsed/1000);
          } else if (gesture && since < 130) {
            handPose(fromPose,a,THREE.MathUtils.smoothstep(since,0,130),elapsed/1000);
          } else {
            handPose(a,b,b===a ? 0 : (sampleTime-a.t)/(b.t-a.t),elapsed/1000);
          }
          previousPose = sampleTime;
          if (gesture && !revealed && flash === 1) {
            revealed = true;
            return onReveal; // Count only after the hand has actually been drawn.
          }
        };
      }).catch(finish);
    });
  }
  function taskView(floorY) {
    const spread = Math.max(0, -floorY-.87);
    const distance = Math.max(2.82+spread*.6, (3.1+spread*1.35)/camera.aspect);
    controls.target.set(.26,-.385-spread*.5,.59);
    camera.position.copy(controls.target).addScaledVector(new V(.81,-.48,.35),distance);
    controls.update();
  }
  function playPickup(id, signal, onPhase, destination = null) {
    const target = destination && table.transfer(id,destination);
    const item = target ? target.item : table.revealed(id);
    if (!running || !hand || !item || recorded || cancelHand || latest.motion || signal.aborted) {
      return Promise.reject(new Error('请等当前动作结束后再玩一局'));
    }
    const trip = destination && destination !== 'show' ? target : null;
    if (trip && trip.onFloor === (destination === 'floor')) {
      taskView(trip.floor.y); table.highlight(id);
      return Promise.resolve('already');
    }
    const clip = createPickup(groups, hand, item, trip);
    if (trip) taskView(trip.floor.y); else guessView();
    table.highlight(destination ? id : null);
    root.dataset.manipulation = id;
    controls.enabled = false;
    return new Promise((resolve, reject) => {
      let elapsed = 0, last = performance.now(), previous;
      const abort = () => finish();
      function finish(error, completed = false) {
        if (cancelHand !== finish) return;
        cancelHand = handFrame = null;
        signal.removeEventListener('abort', abort);
        controls.enabled = true;
        delete root.dataset.manipulation;
        clip.restore(completed);
        if (completed && trip) trip.commit();
        table.highlight(completed && trip ? id : null);
        pose(latest);
        if (error) reject(error); else resolve(completed ? 'completed' : 'stopped');
      }
      cancelHand = finish;
      signal.addEventListener('abort', abort, {once:true});
      handFrame = () => {
        const now = performance.now();
        elapsed += Math.min(.16, (now-last)/1000);
        last = now;
        if (elapsed >= clip.duration) {
          if (!clip.atTarget()) return finish(new Error('物品未到达目标位置，已恢复初始状态'));
          return finish(null,true);
        }
        let phase = clip.draw(elapsed);
        if (destination === 'show') phase = [.46,2.12,2.73,4.07].filter(t => elapsed>=t).length;
        if (previous !== phase) {
          if (destination && phase === 1) table.highlight(null);
          onPhase(destination ? phase : `${phase} · ${item.userData.label}`);
        }
        previous = phase;
      };
    });
  }
  function resize() {
    if (!root.clientWidth || !root.clientHeight) return;
    redraw = true;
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
      if (!recorded && !handFrame && !renderer.getContext().isContextLost()) pose(latest);
      if (latest.motion) cancelHand?.();
    };
    stream.onclose = () => {
      if (!running || stream !== socket) return;
      onStatus('正在重连…');
      retry = setTimeout(connect, 1500);
    };
  }
  function animate() {
    try {
      // A zero timeout leaves the main thread free to process camera callbacks.
      if (pendingDraw && gl.clientWaitSync(pendingDraw,0,0) === gl.TIMEOUT_EXPIRED) {
        raf = requestAnimationFrame(animate);
        return;
      }
      releaseDraw();
      const afterDraw = handFrame?.();
      if (!handFrame) controls.update();
      if (afterDraw !== false) {
        renderer.render(scene, camera);
        const previewing = preview?.srcObject && !latest.motion && !recorded && !handFrame;
        if (previewing || (handFrame && !table.group.visible)) {
          pendingDraw = gl.fenceSync(gl.SYNC_GPU_COMMANDS_COMPLETE,0);
        }
        table.draw();
        redraw = false;
        if (afterDraw && !renderer.getContext().isContextLost()) afterDraw();
      }
    } catch (error) {
      if (!cancelHand) throw error;
      cancelHand(error);
    }
    raf = requestAnimationFrame(animate);
  }
  root.prepend(renderer.domElement);
  new ResizeObserver(resize).observe(root);
  pose(info.poses); reset();
  return {focus, reset, tableView, guessView, playHand, playPickup, resetDesk:table.resetDesk,
    layout(data) {
      tablePosition = data.table.pos;
      table.load(data);
    },
    mark:table.highlight,
    replay(frame, id) {
      cancelHand?.();
      recorded = !!frame;
      if (frame) table.update(frame.objects);
      pose(frame || latest);
      if (hand && frame && id) applyReplayGrip(hand, frame.grip, table.replayItem(id));
      else hand?.setImmediate(handShapes.paper);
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
      releaseDraw();
      socket?.close(); socket = null;
      cancelHand?.();
      focus(null);
      reset();
    },
  };
}
