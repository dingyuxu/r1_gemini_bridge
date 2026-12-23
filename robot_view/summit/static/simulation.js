import { $, openCamera, jpeg, toast, submitFrame } from './common.js';
import { setupTalk, disconnect, message } from './talk.js';
import { shortName, scanModel } from './model-list.js';
import * as planner from './planner.js';
export { mute } from './talk.js';

const viewport = $('#viewport'), video = $('#eyes');
const names = {wave:'挥手', nod:'点头', look:'转头', point_right:'指向右前方', point_at:'指向画面目标'};
const args = {look:{yaw_deg:40, pitch_deg:0}, point_right:{azimuth_deg:-42, elevation_deg:8}};
let world, loading, initial, active = false, planning = false, camera, scan, pending, motion = '', submitting = false;
let session = 0, snapshot;

function setMotion(name, label) {
  motion = name;
  if (!planning) $('#moving').textContent = label || (name ? `执行中 · ${names[name]}` : '站立待命');
  $('#halt').disabled = !name;
  for (const button of document.querySelectorAll('[data-action]')) button.disabled = !!name || !world;
}
function onFrame(frame) {
  if (!active) return;
  viewport.classList.add('ready');
  $('#yaw').textContent = `${frame.joints_deg.head_yaw.toFixed(1)}°`;
  $('#shoulder').textContent = `${frame.joints_deg.right_shoulder_pitch.toFixed(1)}°`;
  if (planning) return;
  if (motion !== frame.motion || $('#moving').textContent === '正在重连…') setMotion(frame.motion);
  $('#clock').textContent = `${frame.t.toFixed(1)} s · ${frame.rtf.toFixed(2)}×`;
}
function mark(x, y) {
  if ($('#lens').hidden) return;
  const aim = $('#aim');
  aim.hidden = false;
  aim.style.left = `${x/10}%`;
  aim.style.top = `${video.offsetHeight*y/1000}px`;
}
function describe(result) {
  const p = result.effective;
  const params = result.name === 'point_at' ? `x=${Math.round(p.x)}, y=${Math.round(p.y)}, ≈${p.distance_m} m`
    : result.name === 'look' ? `${p.yaw_deg}°, ${p.pitch_deg}°`
    : result.name === 'point_right' ? `${p.azimuth_deg}°, ${p.elevation_deg}°` : '';
  message('motion', `仿真已接收 · ${names[result.name]} · ${result.duration_s.toFixed(1)}\u00a0s\n${result.name}(${params})`);
  if (result.name === 'point_at') mark(p.x, p.y);
  world?.focus(p.target_xyz_m);
}
function openPlan(payload) {
  pending = payload;
  location.hash = 'sim/plan';
}
function taskFromChat(text) {
  if (!active || planning || !text) return false;
  const goal = text.trim().replace(/^(?:请)?(?:帮我)?(?:任务规划|规划任务|规划)[：:，,\s]*/, '');
  const item = planner.sampleFor(goal);
  if (!item && goal === text.trim()) return false;
  openPlan(camera || !item ? {goal} : {item});
  return true;
}
setupTalk(describe, taskFromChat);
for (const button of document.querySelectorAll('[data-sample]')) button.onclick = () => openPlan({item:button.dataset.sample});

async function move(name, params = {}) {
  if (!active || planning || !world || submitting || motion) return toast('请等仿真准备就绪或当前动作结束');
  const ticket = session;
  submitting = true;
  try {
    const res = await fetch('/api/sim/motion', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({name, args:params})});
    const result = await res.json();
    if (ticket !== session) return;
    if (!res.ok) return message('error', typeof result.detail === 'string' ? result.detail : '动作参数不正确');
    describe(result);
  } catch { if (ticket === session) message('error','动作发送失败，请确认仿真服务已启动'); }
  finally { submitting = false; }
}
function stopMotion() {
  if (motion || submitting) fetch('/api/sim/stop', {method:'POST',keepalive:true}).catch(() => toast('无法连接仿真服务'));
}
for (const button of document.querySelectorAll('[data-action]')) {
  const name = button.dataset.action;
  button.onclick = () => move(name,args[name]);
}
$('#halt').onclick = stopMotion;
$('#homeView').onclick = () => world?.reset();
$('#tableView').onclick = () => world?.tableView();
$('#overhead').onclick = () => world?.tableView(true);
$('#worldView').onclick = () => world?.toggle();

function closeScene() {
  camera?.abort(); camera = null;
  scan?.abort(); scan = null; snapshot=null;
  $('#scan').disabled = false;
  $('#worldView').hidden = $('#lens').hidden = $('#aim').hidden = $('#scan').hidden = true;
  $('#sceneItems').replaceChildren(); $('#sceneItems').hidden = true;
  video.hidden = true;
  $('#showCamera').ariaPressed = 'false';
  $('#showCamera span').textContent = '摄像头';
  $('#tableView').hidden = $('#overhead').hidden = false;
  world?.show(null);
}
$('#closeLens').onclick = closeScene;
$('#showCamera').onclick = async () => {
  if (camera) return closeScene();
  if (!world) return toast('请等待 R1 加载');
  const controller = camera = new AbortController();
  $('#showCamera').ariaPressed = 'true';
  $('#showCamera span').textContent = '关闭镜头';
  try {
    await openCamera(video, controller.signal);
    if (controller.signal.aborted) return;
    video.srcObject.getVideoTracks()[0].onended = closeScene;
    $('#worldView').hidden = $('#lens').hidden = $('#scan').hidden = video.hidden = false;
    $('#tableView').hidden = $('#overhead').hidden = true;
    world.show(video);
    message('tip', '点预览可让 R1 指向目标。切到「任务规划」将定格一帧，可标注桌上物品并生成三维桌面。');
  } catch {
    if (controller.signal.aborted) return;
    closeScene(); toast('未能开启摄像头，请检查 Chrome 相机权限');
  }
};
video.onclick = event => {
  const rect = video.getBoundingClientRect();
  const x = Math.round(1000*(event.clientX-rect.left)/rect.width);
  const y = Math.round(1000*(event.clientY-rect.top)/rect.height);
  mark(x,y);
  move('point_at', {x,y,distance_m:2.5});
};
$('#scan').onclick = async () => {
  if (scan || !world || !camera) return;
  const job = scan = new AbortController();
  const model = scanModel($('#talkModel').value);
  $('#scan').disabled = true;
  const items = $('#sceneItems');
  items.hidden = false;
  items.textContent = `正在用 ${shortName(model)} 分析一帧…`;
  world.boxes([]);
  try {
    const image = await jpeg(video,960);
    const data = await submitFrame(`/api/sim/scan?model=${model}`, image, job.signal);
    if (scan !== job) return;
    world.boxes(data.objects);
    items.textContent = data.objects.length ? `${shortName(model)} 估算` : '未找到清晰物体';
    snapshot = {blob:image, items:data.objects};
    const apply = document.createElement('button');
    apply.textContent = '生成三维桌面';
    apply.onclick = () => openPlan(snapshot);
    items.append(apply);
    for (const {box,label,distance_m} of data.objects) {
      const button = document.createElement('button');
      button.textContent = `${label} ≈${distance_m.toFixed(1)} m`;
      button.onclick = () => move('point_at', {x:(box[1]+box[3])/2, y:(box[0]+box[2])/2, distance_m});
      items.append(button);
    }
  } catch (error) {
    if (scan === job) { items.hidden = true; message('error',error.message); }
  } finally {
    if (scan === job) { scan = null; $('#scan').disabled = false; }
  }
};

async function build() {
  const [module,response] = await Promise.all([import('./world.js'),fetch('/api/sim/table')]);
  if (!response.ok) throw new Error('桌面场景加载失败，请刷新');
  initial = await response.json();
  const stage = await module.makeWorld(viewport, onFrame, label => setMotion('',label));
  stage.layout(initial);
  return stage;
}
export async function enter() {
  const ticket = ++session;
  const next = location.hash === '#sim/plan';
  let payload = pending;
  pending = null;
  if (planning && !next) planner.leave();
  planning = next;
  active = true;
  if (planning) {
    disconnect(); stopMotion();
    if (camera && video.readyState >= 2 && !payload?.item && !payload?.blob) {
      try { payload = {...payload,blob:await jpeg(video)}; }
      catch { toast('未取得摄像头画面，可在任务规划中重新拍摄'); }
      if (ticket !== session) return;
    }
    closeScene();
  }
  $('#plan').hidden = $('.sources').hidden = $('#planModel').parentElement.hidden = !planning;
  $('#chat').hidden = $('.quick').hidden = $('#talkModel').parentElement.hidden = planning;
  $('#moving').classList.remove('verified');
  try {
    loading ??= build();
    world = await loading;
    if (!active || ticket !== session) return;
    $('#loadScene').hidden = true;
    world.start();
    if (planning) await planner.enter(world,initial,payload);
    else { world.reset(); setMotion(motion); }
  } catch (error) {
    if (world) return toast(error.message);
    loading = null;
    $('#loadScene').hidden = false;
    $('#loadScene').textContent = error.message;
  }
}
export function leave() {
  active = false; session++;
  if (planning) planner.leave();
  disconnect(); closeScene(); stopMotion();
  world?.stop();
  viewport.classList.remove('ready');
}
export function shortcut(e) {
  if (planning) return planner.shortcut(e);
  if (e.code === 'Escape') { disconnect(); stopMotion(); closeScene(); }
}
