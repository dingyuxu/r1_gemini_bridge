import { $, openCamera, jpeg, toast, submitFrame, startupError } from './common.js';
import { setupTalk, disconnect, message, gameResult } from './talk.js';
import { selectedModel } from './model-list.js';
import * as game from './game.js';
import * as planner from './planner.js';
import { runDeskTask, stopDeskTask } from './desk-task.js';
export { mute } from './talk.js';

const viewport = $('#viewport'), video = $('#eyes');
const names = {rps:'猜拳', wave:'挥手', nod:'点头', look:'转头', point_right:'指向右前方', point_at:'指向画面目标'};
const args = {look:{yaw_deg:40, pitch_deg:0}, point_right:{azimuth_deg:-42, elevation_deg:8}};
let world, loading, initial, active = false, planning = false, camera, scan, motion = '', submitting = false;
let session = 0, snapshot, activityVersion = 0;
const card = $('#plan'), messages = $('#messages');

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
  resetActivities();
  const p = result.effective;
  const params = result.name === 'point_at' ? `x=${Math.round(p.x)}, y=${Math.round(p.y)}, ≈${p.distance_m} m`
    : result.name === 'look' ? `${p.yaw_deg}°, ${p.pitch_deg}°`
    : result.name === 'point_right' ? `${p.azimuth_deg}°, ${p.elevation_deg}°` : '';
  message('motion', `仿真已接收 · ${names[result.name]} · ${result.duration_s.toFixed(1)}\u00a0s\n${result.name}(${params})`);
  if (result.name === 'point_at') mark(p.x, p.y);
  world?.focus(p.target_xyz_m);
}
function endPlan() {
  if (!planning) return;
  const history = document.createElement('p');
  history.className = 'history';
  history.textContent = planner.summary();
  if (history.textContent) messages.append(history);
  card.hidden = true; // Keep transport, form and source controls mounted for planner.leave().
  planning = false;
  planner.leave();
  $('#moving').classList.remove('verified');
  world?.reset();
  setMotion(motion);
}
let deskRound = false, pickup;
function endGuess() {
  pickup?.abort();
  pickup = null;
  if (!deskRound) return;
  deskRound = false;
  world?.mark(null);
  world?.reset();
}
function resetActivities() {
  activityVersion++;
  stopDeskTask();
  game.leave();
  endPlan();
  endGuess();
}
async function onGuess(event) {
  if (!event) return endGuess();
  if (event.pickup) {
    if (!world || !active || !deskRound || pickup) return;
    const job = pickup = new AbortController();
    try {
      await world.playPickup(event.pickup, job.signal, label => setMotion('pickup',label));
    } catch (error) {
      if (pickup === job) toast(error.message);
    } finally {
      if (pickup === job) endGuess();
    }
    return;
  }
  if (!event.desk) return resetActivities();
  if (pickup) endGuess();
  stopDeskTask();
  const version = ++activityVersion;
  game.leave();
  endPlan();
  deskRound = true;
  if (!world) {
    try { await loading; } catch { return; }
  }
  if (!active || !deskRound || version !== activityVersion || !world) return;
  world.focus(null);
  if (event.game === 'ready') world.resetDesk();
  if (event.game === 'ready' || event.desk.target) world.guessView();
  world.mark(event.desk.target);
}
$('#endPlan').onclick = endPlan;

async function activity(payload, report) {
  if (!active || !payload) return;
  const version = ++activityVersion;
  if (payload.kind === 'desk_stop') {
    if (planning) endPlan();
    return stopDeskTask();
  }
  if (!world) {
    try { await loading; } catch {
      if (payload.id) report?.(payload.id,'failed');
      return;
    }
    if (version !== activityVersion || !world) {
      if (payload.id) report?.(payload.id,'stopped');
      return;
    }
  }
  stopDeskTask();
  endPlan();
  endGuess();
  world.mark(null);
  if (payload.kind === 'desk') {
    game.leave();
    world.focus(null);
    return runDeskTask(payload, world, message, setMotion, report);
  }
  if (payload.kind === 'rps') {
    $('#aim').hidden = true;
    world.focus(null);
    game.play(world, payload.move, gameResult);
    return;
  }
  if (payload.kind !== 'plan') return;
  game.leave();
  // The server routes Live commands to validated item IDs. A camera preview
  // never changes the source; uploaded photos remain on the custom path.
  const item = payload.item;
  // Ordinary plans belong to the conversation, not the simulator. Do not replace
  // the live view, manufacture a replay or discard the text on the next turn.
  if (payload.steps?.length && !item) {
    const lines = payload.steps.map((step, index) => `${index+1}. ${step}`);
    message('history', [payload.goal, ...lines].join('\n'));
    return;
  }
  // The preview stays live while the table animates.
  world.focus(null);
  planning = true;
  card.hidden = false;
  try {
    const preparation = planner.enter(world, initial, payload, status => {
      if (payload.id) report?.(payload.id,status);
    });
    await preparation;
    if (version === activityVersion && item && !payload.preview) planner.startVerified();
  } catch (error) {
    if (version === activityVersion) {
      if (payload.id) report?.(payload.id,'failed');
      message('error', error.message);
    }
  }
}

// Text shortcuts work without an online model; Live routes speech through its tools.
function localText(text, fallback, rpsOnly = false, nativeGame = false) {
  if (!active || !text) return false;
  const compact = text.replace(/[，。！？、,.!?\s]/g,'');
  const goal = text.trim().replace(/^(?:请)?(?:帮我)?(?:任务规划|规划任务|规划)[：:，,\s]*/, '');
  const item = planner.sampleFor(goal);
  const move = game.intent(compact);
  let action;
  if (item) action = {kind:'plan', item, preview:/^(?:请)?(?:帮我)?(?:任务规划|规划任务|规划)/.test(compact)};
  else if (move && !nativeGame) action = {kind:'rps', move};
  if (!action || (rpsOnly && action.kind !== 'rps')) return false;
  if (!fallback) {
    message('user',text);
    if (action.move === 'start') {
      message('assistant', video.srcObject ? '好！握拳轻轻上下挥三次，第三下直接出拳。接着挥就能继续，说「不玩了」退出。' : '好！告诉我「我出石头」，或者打开摄像头，一起出拳。');
    }
    if (action.move === 'stop') message('assistant','好，我们继续聊。');
  }
  activity(action);
  return action.move || true;
}
setupTalk({onMotion:describe, onActivity:activity, onText:localText, onGuess, reset:resetActivities,
  voiceCamera() {
    // Only release the stream acquired for this voice session. Do not toggle a
    // manually opened preview or close a new one after a delayed permission prompt.
    if (camera || !active) return;
    const controller = new AbortController();
    startCamera(controller, true);
    return () => { if (camera === controller) closeScene(); };
  },
});

async function move(name, params = {}) {
  resetActivities();
  if (!active || !world || submitting || motion) return toast('请等仿真准备就绪或当前动作结束');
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
  if ((motion && motion !== 'rps' && motion !== 'pickup') || submitting) fetch('/api/sim/stop', {method:'POST',keepalive:true}).catch(() => toast('无法连接仿真服务'));
}
for (const button of document.querySelectorAll('[data-action]')) {
  const name = button.dataset.action;
  button.onclick = () => move(name,args[name]);
}
$('#halt').onclick = () => { resetActivities(); stopMotion(); };
$('#homeView').onclick = () => world?.reset();
$('#tableView').onclick = () => world?.tableView();
$('#overhead').onclick = () => world?.tableView(true);

function closeScene() {
  camera?.abort(); camera = null;
  game.cameraChanged();
  scan?.abort(); scan = null; snapshot=null;
  $('#scan').ariaBusy = 'false';
  $('#scan').disabled = !selectedModel()?.enabled;
  $('#lens').hidden = $('#aim').hidden = $('#scan').hidden = true;
  $('#sceneItems').replaceChildren(); $('#sceneItems').hidden = true;
  video.hidden = true;
  $('#showCamera').ariaPressed = 'false';
  $('#showCamera span').textContent = '摄像头';
  world?.focus(null);
}
$('#talkModel').addEventListener('change', () => {
  scan?.abort(); scan = null; snapshot = null;
  $('#scan').ariaBusy = 'false';
  $('#scan').disabled = !selectedModel()?.enabled;
  $('#sceneItems').replaceChildren(); $('#sceneItems').hidden = true;
});
$('#closeLens').onclick = closeScene;
$('#showCamera').onclick = () => {
  if (camera) return closeScene();
  if (!world) return toast('请等待机器人加载');
  startCamera(new AbortController(), false);
};
async function startCamera(controller, automatic) {
  camera = controller;
  $('#showCamera').ariaPressed = 'true';
  $('#showCamera span').textContent = '关闭镜头';
  try {
    await openCamera(video, controller.signal);
    if (controller.signal.aborted) return;
    video.srcObject.getVideoTracks()[0].onended = () => { if (camera === controller) closeScene(); };
    $('#lens').hidden = $('#scan').hidden = video.hidden = false;
    game.cameraChanged();
    if (!game.playing() && !automatic) message('tip', '点左下角画面可指向目标。说「石头剪刀布」，握拳上下挥三次。');
  } catch {
    if (controller.signal.aborted) return;
    closeScene();
    toast(automatic ? '未能开启摄像头，仍可用语音对话。' : '未能开启摄像头，请检查浏览器相机权限');
  }
}
video.onclick = event => {
  if (game.playing()) return;
  const rect = video.getBoundingClientRect();
  const x = Math.round(1000*(event.clientX-rect.left)/rect.width);
  const y = Math.round(1000*(event.clientY-rect.top)/rect.height);
  mark(x,y);
  move('point_at', {x,y,distance_m:2.5});
};
$('#scan').onclick = async () => {
  if (scan || !world || !camera) return;
  const selected = selectedModel();
  if (!selected?.enabled) return toast('请选择可用的实时模型');
  const job = scan = new AbortController();
  const model = selected.key;
  $('#scan').ariaBusy = 'true';
  $('#scan').disabled = true;
  const items = $('#sceneItems');
  items.hidden = false;
  items.textContent = `正在用 ${selected.label} 分析一帧…`;
  try {
    const image = await jpeg(video,960);
    const data = await submitFrame(`/api/sim/scan?model=${model}`, image, job.signal);
    if (scan !== job) return;
    items.textContent = data.objects.length ? `${selected.label} 估算` : '未找到清晰物体';
    snapshot = {blob:image, items:data.objects};
    const apply = document.createElement('button');
    apply.textContent = '生成三维桌面';
    apply.onclick = () => activity({kind:'plan',...snapshot});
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
    if (scan === job) {
      scan = null; $('#scan').ariaBusy = 'false';
      $('#scan').disabled = !selectedModel()?.enabled;
    }
  }
};

async function build() {
  const signal = AbortSignal.timeout(60000);
  const moduleTimeout = new Promise((_, reject) => {
    signal.addEventListener('abort', () => reject(signal.reason), {once:true});
  });
  const [module,response] = await Promise.all([
    Promise.race([import('./world.js'), moduleTimeout]), fetch('/api/sim/table', {signal}),
  ]);
  if (!response.ok) throw new Error('桌面场景加载失败，请刷新');
  initial = await response.json();
  const stage = await module.makeWorld(viewport, onFrame, label => setMotion('',label), signal);
  stage.layout(initial);
  return stage;
}
export async function enter(requested) {
  const ticket = ++session;
  active = true;
  try {
    loading ??= build();
    world = await loading;
    if (!active || ticket !== session) return;
    $('#loadScene').hidden = true;
    world.start();
    setMotion(motion);
    if (requested === '#game') activity({kind:'rps',move:'start'});
    if (requested === '#plan' || requested === '#sim/plan') activity({kind:'plan',item:'pen'});
  } catch (error) {
    loading = null;
    if (!active || ticket !== session) return;
    $('#loadScene').hidden = false;
    $('#loadScene').textContent = error.name === 'TimeoutError' ? '机器人场景加载超时' : error.message;
    startupError('机器人场景未能载入。请检查网络和浏览器 WebGL 支持。', error);
  }
}
export function leave() {
  active = false; session++;
  disconnect(); closeScene(); stopMotion();
  world?.stop();
  viewport.classList.remove('ready');
}
export function shortcut(e) {
  if (game.playing()) return game.shortcut(e);
  if (planning) {
    if (e.code === 'Escape') endPlan(); else planner.shortcut(e);
    return;
  }
  if (e.code === 'Escape') { disconnect(); stopMotion(); closeScene(); }
}
