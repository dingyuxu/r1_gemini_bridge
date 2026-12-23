import { $, icon, sound, openCamera, jpeg, submitFrame, toast, modelStatus } from './common.js';
import { fillModels, shortName } from './model-list.js';

const moves = ['rock', 'scissors', 'paper'];
const names = {rock: '石头', scissors: '剪刀', paper: '布'};
// 与 rps_game.py 的 BEATS 一致：确认玩家出拳后，机器人出克制它的手势。
const counter = {rock: 'paper', scissors: 'rock', paper: 'scissors'};
const arena = $('#arena'), start = $('#start');
const video = $('#camera'), skeleton = $('#skeleton');
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
const selector = $('#gameModel');
const hints = {
  get cloud() { return `在 GO 时出拳，每局仅发送一张画面给 ${selector.selectedOptions[0].text}`; },
  local: '在 GO 时出拳，画面仅在本机用 MediaPipe 识别',
  manual: '点击手势，或按 1、2、3 出拳',
};
const modes = document.querySelectorAll('[data-mode]');
let mode = 'cloud', round = 0, active, configured;
for (const move of moves) new Image().src = `art/bot-${move}.webp`;

function buttons(busy, again = false) {
  const manual = mode === 'manual';
  selector.disabled = busy || !configured;
  selector.parentElement.hidden = mode !== 'cloud';
  start.hidden = manual;
  $('#choices').hidden = !manual;
  for (const button of $('#choices').children) button.disabled = busy;
  start.classList.toggle('cancel', busy);
  icon(start, busy ? 'close' : 'play');
  $('#start span').textContent = busy ? '取消对战' : again ? '再来一局' : '开始对战';
  $('#start kbd').textContent = busy ? 'Esc' : 'Space';
}

function hands(human, robot) {
  $('#you').src = `art/you-${human}.webp`;
  $('#bot').src = `art/bot-${robot}.webp`;
  $('#you').alt = `玩家的${names[human]}`;
  $('#bot').alt = `机器人的${names[robot]}`;
}

function cancel() {
  active?.abort();
  active = null;
  skeleton.getContext('2d').clearRect(0, 0, skeleton.width, skeleton.height);
  $('.preview').hidden = $('#count').hidden = true;
  $('.clash img').hidden = false;
  arena.classList.remove('filming', 'playing');
}

function idle() {
  cancel();
  arena.classList.remove('result');
  $('#humanThrow').hidden = $('#botThrow').hidden = $('#outcome').hidden = true;
  $('#round').textContent = `ROUND ${String(round + 1).padStart(2, '0')}`;
  hands('rock', counter.rock);
  buttons(false, round > 0);
  $('#action').hidden = true;
  $('#gameHint').textContent = hints[mode];
}

function reset() {
  round = 0;
  $('#theirs').textContent = '0';
  idle();
}

function setMode(next) {
  if (next === 'cloud' && !configured) return toast('请先配置模型凭据并重启服务');
  mode = next;
  for (const button of modes) button.ariaPressed = String(button.dataset.mode === mode);
  idle();
}

function showResult(human, decision = null) {
  if (!moves.includes(human)) return idle();
  cancel();
  const robot = decision?.robot_gesture === counter[human] ? decision.robot_gesture : counter[human];
  hands(human, robot);
  round++;
  $('#theirs').textContent = round;
  $('#humanThrow').textContent = names[human];
  $('#botThrow').textContent = names[robot];
  $('#humanThrow').hidden = $('#botThrow').hidden = $('#outcome').hidden = false;
  arena.classList.add('result');
  buttons(false, true);
  const source = decision ? `${shortName(selector.value)} ${decision.corrected ? '识别 · 规则修正' : '识别与决策'}`
    : (mode === 'manual' ? '手动出拳' : '本地 MediaPipe');
  $('#gameHint').textContent = `${source}　·　玩家出${names[human]} → 机器人出${names[robot]}`;
  if (decision) {
    $('#action').textContent = `${decision.action}()`;
    $('#action').hidden = false;
  }
  sound([523, 659, 784, 1047]);
}

function draw(points) {
  const ctx = skeleton.getContext('2d');
  const {width, height} = skeleton;
  ctx.clearRect(0, 0, width, height);
  if (points.length !== 21) return;
  ctx.lineWidth = 4;
  ctx.lineJoin = 'round';
  ctx.strokeStyle = '#42ffd4';
  ctx.fillStyle = '#fff';
  ctx.beginPath();
  for (const finger of [[0,1,2,3,4],[0,5,6,7,8],[5,9,10,11,12],[9,13,14,15,16],[13,17,18,19,20],[0,17]]) {
    finger.forEach((index, i) => {
      const [x, y] = points[index];
      if (i) ctx.lineTo(x * width, y * height); else ctx.moveTo(x * width, y * height);
    });
  }
  ctx.stroke();
  for (const [x, y] of points) {
    ctx.beginPath();
    ctx.arc(x * width, y * height, 5, 0, 2 * Math.PI);
    ctx.fill();
  }
}

async function observe(signal) {
  const frame = await jpeg(video, 640);
  const result = await submitFrame('/api/gesture', frame, signal);
  signal.throwIfAborted();
  draw(result.landmarks);
  return result.gesture;
}

async function playCloud(signal, stopCamera) {
  const model = selector.value, label = shortName(model);
  // 定格可见画面立即关闭相机；只发送这一帧，不把 MediaPipe 的判断作为提示。
  skeleton.getContext('2d').drawImage(video, 0, 0);
  stopCamera();
  $('#count').textContent = '…';
  $('#gameHint').textContent = `已定格 · ${label} 正在识别手势并选择反制动作…`;
  const frame = await jpeg(skeleton, 960);
  signal.throwIfAborted();
  let decision;
  try {
    decision = await submitFrame(`/api/rps/${model}`, frame, signal);
  } catch (error) {
    signal.throwIfAborted();
    // 用同一帧在 Mac 上尝试一次，后续回合保持本地模式，直到用户主动切换。
    const reason = error instanceof TypeError ? `${label} 请求失败` : error.message;
    $('#gameHint').textContent = `${label} 不可用，正在本机识别同一张画面…`;
    let result;
    try {
      result = await submitFrame('/api/gesture', frame, signal);
    } catch {
      signal.throwIfAborted();
      setMode('manual');
      $('#gameHint').textContent = `${reason}。本地识别也不可用，已切换到手动出拳`;
      return;
    }
    signal.throwIfAborted();
    setMode('local');
    toast(`${reason}。已切换到本地识别`);
    if (result.gesture) return showResult(result.gesture);
    $('#gameHint').textContent = '本机也没看清手势，本局不计分，请重新出拳';
    return;
  }
  signal.throwIfAborted();
  if (decision.human_gesture === 'unknown') {
    idle();
    $('#gameHint').textContent = `${label} 没看清手势，本局不计分。请在画面中央只展示一只手`;
    return;
  }
  showResult(decision.human_gesture, decision);
}

async function playCamera(signal) {
  const useCloud = mode === 'cloud';
  $('#gameHint').textContent = `请允许使用摄像头 · ${hints[mode]}`;
  const stopCamera = await openCamera(video, signal);
  signal.throwIfAborted();
  skeleton.width = video.videoWidth;
  skeleton.height = video.videoHeight;
  draw([]);
  arena.classList.add('filming');
  $('.preview').classList.toggle('single', useCloud);
  $('.preview').hidden = false;
  if (!useCloud) {
    $('#gameHint').textContent = '正在准备本地手势识别，请将一只手放入画面';
    await observe(signal); // 等模型加载完成再开始倒计时
  }
  $('#gameHint').textContent = '准备好，在 GO 时出拳并保持手势';
  $('.clash img').hidden = true;
  $('#count').hidden = false;
  let previous, candidate, since;
  const go = performance.now() + 3000;
  while (!signal.aborted && performance.now() < go + 4500) {
    const time = performance.now();
    const count = Math.max(0, Math.ceil((go - time) / 1000));
    if (count !== previous) {
      previous = count;
      $('#count').classList.toggle('go', !count);
      $('#count').textContent = count || 'GO!';
      sound([count ? 440 : 880]);
      if (!count) $('#gameHint').textContent = '现在出拳！保持手势，直到识别成功';
    }
    if (useCloud) {
      if (time >= go + 650) return playCloud(signal, stopCamera);
      await wait(40);
      continue;
    }
    const move = await observe(signal);
    if (time >= go && move) {
      if (candidate !== move) { since = time; candidate = move; }
      if (time - since >= (move === 'rock' ? 300 : 130)) return showResult(move);
    } else candidate = null;
    await wait(55);
  }
  if (!signal.aborted) {
    idle();
    $('#gameHint').textContent = '没看清这次出拳，请把手放在画面中央再试一次，或切换到手动出拳';
  }
}

async function play(move) {
  if (active) return;
  idle();
  active = new AbortController();
  const {signal} = active;
  hands('rock', 'rock');
  arena.classList.add('playing');
  buttons(true);
  sound([392]);
  if (move) {
    $('#gameHint').textContent = '出拳！';
    await wait(520);
    if (!signal.aborted) showResult(move);
    return;
  }
  try {
    await playCamera(signal);
  } catch (error) {
    if (signal.aborted) return;
    const message = mode === 'local' && video.srcObject ? '手势识别不可用，请检查本地模型' : '摄像头不可用，请检查浏览器权限';
    setMode('manual');
    $('#gameHint').textContent = `${message}。已切换到手动出拳`;
  }
}

selector.onchange = idle;
modelStatus.then(status => {
  configured = fillModels(selector, status, {er2:true, initial:'er2'});
  if (mode === 'cloud') setMode(configured ? 'cloud' : 'local');
}).catch(() => { if (mode === 'cloud') setMode('local'); });
for (const button of modes) button.onclick = () => setMode(button.dataset.mode);
$('#reset').onclick = () => { reset(); toast('比分已重置'); };
start.onclick = () => active ? idle() : play();
for (const button of $('#choices').children) button.onclick = () => play(button.dataset.gesture);

export function leave() { if (active) idle(); }
export function shortcut(event) {
  if (event.code === 'Escape') leave();
  if (event.code === 'Space' && mode !== 'manual') {
    event.preventDefault();
    if (!active) play();
  }
  if (mode === 'manual' && ['1', '2', '3'].includes(event.key)) play(moves[Number(event.key) - 1]);
}
