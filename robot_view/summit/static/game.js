// Counter mode: answer on the third beat, as soon as the player's hand shape is
// confirmed. Score once the matching robot hand has actually been rendered.
import { $, modelStatus, sound, toast } from './common.js';
import * as hand from './hand-input.js';
import { followRhythm, startWarmup, stopWarmup } from './rhythm.js';
import { startLog, setupLog, holdMs, resetPlayer } from './round-log.js';
import { currentPlayer, newPlayer, outcome, roundId, saveRound, setupScores } from './scoreboard.js';

const names = {rock:'石头', scissors:'剪刀', paper:'布'};
const counter = {rock:'paper', paper:'scissors', scissors:'rock'};
const outcomes = {wins:'你赢了！',losses:'这一局我赢了！',draws:'平局！'};
const sources = {manual:'手动出拳',speech:'口述出拳',camera:'镜头识别'};
const verdicts = {wins:'你赢',losses:'机器人赢',draws:'平局'};
const bar = $('#roundBar'), video = $('#eyes'), hint = $('#gameHint'), count = $('#count');
const list = $('#roundHistory');
const choices = bar.querySelectorAll('[data-gesture]');
const preview = $('#lens small');
function tracking(label) {
  if (preview.textContent !== label) preview.textContent = label;
}
const logs = new Map(), printed = new Map();
let match, round, world, report, listening = false, lastResult = null, played = 0;
let score = {wins:0,losses:0,draws:0};
modelStatus.then(status => { if (status.browser_hand) hand.warmUp(); }).catch(() => {});
setupScores();
setupLog(correct);
for (const box of [$('#logConsent'), $('#handPixels')]) {
  box.addEventListener('change', () => {
    if (!box.checked) $('#recordState').hidden = true;
  });
}

export function playing() { return !bar.hidden; }
function cameraReady() { return !!video.srcObject && video.readyState >= 2 && !video.paused; }
export function microphoneChanged(enabled) {
  listening = enabled;
  updateWarmup();
}
function updateWarmup() {
  if (listening && cameraReady() && !match) startWarmup(video);
  else stopWarmup();
}

// Recognize invitations and spoken moves even when Live answers without a tool call.
// Do not turn a question about the rules, a negation or a partial transcript into a throw.
export function intent(text) {
  const words = text.toLowerCase().replace(/^(?:你好|嗨|嘿)?(?:小?机器人|gemini|谷歌)?/, '')
    .replaceAll('剪子','剪刀').replaceAll('石頭','石头');
  if (playing() && /^(?:我们|咱们)?(?:退出|不玩了|结束|停止|别玩了|不玩|先不玩|暂停|停一下|停)(?:猜拳|石头剪刀布|游戏)?(?:了|吧)?$/.test(words)) return 'stop';
  if (playing() && /^(?:再来|再来一局|再来一次|再来一把|再玩一次|继续|开始|准备好了|出拳|again)$/.test(words)) return 'start';
  const match = /^(?:我(?:这次|这局|这一局|要|选择)?(?:出|选)(?:的是|的|一个|个)?|出)?(石头|剪刀|布|rock|paper|scissors)(?:了|吧|啊)?$/.exec(words);
  // The chant can arrive as three separate transcripts. With the camera on,
  // only an explicit “我出…” can override the hand detector.
  if (match && (words.startsWith('我') || (playing() && !cameraReady()))) return ({石头:'rock',剪刀:'scissors',布:'paper'})[match[1]] || match[1];
  const invitation = /^(?:请|可以|能不能|你能|我们|咱俩|咱们|大家|一起|跟我|和我|陪我|我要|我想|想|我跟你|跟你|和你|来吧|来|玩|一下|下|一个|一局|个|一把|再|场|一场|开始|打|进行){0,12}(?:猜拳|划拳|石头剪刀布)(?:的?游戏|对战|吧|呀|好吗|好嘛|吗|来一局|好不好|一下|一把){0,4}$/;
  if (invitation.test(words) || /^(?:let['’]?s)?(?:play)?rockpaperscissors$/.test(words)) return 'start';
  return null;
}
function buttons(busy) {
  for (const button of choices) button.disabled = busy;
  $('#again').disabled = busy;
}
function endRound() {
  const job = round;
  round = null;
  job?.capture?.abort();
  job?.log?.cancel();
  count.hidden = $('#recordState').hidden = true;
  tracking('摄像头预览');
  buttons(false);
}
function cancel() {
  endRound();
  const owner = match;
  match = null;
  owner?.abort();
}
function clearPlayer() {
  score = {wins:0,losses:0,draws:0};
  lastResult = null;
  logs.clear();
  printed.clear();
  played = 0;
  list.replaceChildren();
  resetPlayer();
}
export function leave() {
  if (playing()) clearPlayer();
  cancel();
  bar.hidden = true;
  $('.quick').hidden = false;
  updateWarmup();
}
function scoreboard() {
  $('#roundLabel').textContent = `你 ${score.wins} : ${score.losses} 机器人 · ${score.draws} 平`;
}
function describe(entry) {
  const result = outcome(entry.move,entry.robot);
  return `你出${names[entry.move]}，我出${names[entry.robot]}。${outcomes[result]}`;
}
// Every round of the current player stays on screen, newest first. The time is
// from the third downstroke to the robot's hand being drawn.
function print(entry, lag) {
  let line = printed.get(entry.id);
  if (!line) {
    line = {row:document.createElement('li'), number:++played, lag};
    printed.set(entry.id,line);
    list.prepend(line.row);
    list.scrollTop = 0;
    if (printed.size > 200) {
      const [oldest,{row}] = printed.entries().next().value;
      printed.delete(oldest);
      row.remove();
    }
  }
  const result = outcome(entry.move,entry.robot);
  line.row.dataset.outcome = result;
  line.row.textContent = `第 ${line.number} 局　你：${names[entry.move]}　机器人：${names[entry.robot]}　${verdicts[result]}` +
    `　· ${sources[entry.source]}` + (line.lag == null ? '' : ` · 反应 ${line.lag} ms`);
}
function correct(id, move) {
  const entry = logs.get(id);
  if (!entry || entry.move === move || !Object.hasOwn(names,move)) return;
  score[outcome(entry.move,entry.robot)]--;
  entry.move = move;
  score[outcome(entry.move,entry.robot)]++;
  scoreboard();
  print(entry);
  if (lastResult === id) hint.textContent = '已校正 · ' + describe(entry);
  saveRound({...entry,correction:true});
  toast('已校正本局手势和战绩');
}
function scoreShown(job) {
  if (!job || job !== round || job.revealed || !job.move) return;
  job.revealed = true;
  const {id,player,move,robot,source} = job;
  const entry = {id,player,move,robot,source};
  score[outcome(move,robot)]++;
  scoreboard();
  lastResult = id;
  const result = describe(entry);
  hint.textContent = `${sources[source]} · ${result}` + (cameraReady() ? ' 继续挥拳即可。' : ' 继续出拳即可。');
  const now = performance.now();
  hint.title = job.cue == null ? '' : `第三挥到亮手 ${Math.round(now-job.cue)} ms · ` +
    `识别确认到亮手 ${Math.round(now-job.recognized)} ms` +
    (job.firstStable == null ? '' : ` · 稳定手势首帧到亮手 ${Math.round(now-job.firstStable)} ms`);
  print(entry, job.cue == null ? null : Math.round(now-job.cue));
  buttons(false);
  sound([523,659,784]);
  saveRound(entry);
  if (job.log && source === 'camera') {
    logs.set(id,entry);
    if (logs.size > 50) logs.delete(logs.keys().next().value);
    job.log.finish({id,move,robot,cue:job.cue});
    job.log = null;
  }
  $('#recordState').hidden = true;
  report(result, `【猜拳结果】玩家出${names[move]}，机器人出${names[robot]}，${({wins:'玩家获胜',losses:'机器人获胜',draws:'平局'})[outcome(move,robot)]}。只播报，本局已自动衔接下一局。`);
  // Listen immediately, even while the robot still displays its last throw.
  if (round === job) arm(null,null,true);
}
function choose(job, move, source) {
  if (job !== round || job.move || !Object.hasOwn(names,move)) return;
  if (job.cue != null && source !== 'camera') return; // Don't replace a pending camera vote.
  if (source !== 'camera') {
    stopWarmup();
    job.log?.cancel(); job.log = null;
    $('#recordState').hidden = true;
  }
  Object.assign(job,{move,source,robot:counter[move],recognized:performance.now()});
  job.capture?.abort();
  // On camera the third beat and the verdict can share a frame: leave「布！」up
  // until the robot's hand is drawn.
  if (source !== 'camera') count.hidden = true;
  buttons(true);
  hint.textContent = `你出${names[move]}。看我的右手！`;
}
async function capture(job, freshRound) {
  if (job.move || job.capture || !cameraReady()) return;
  const reader = job.capture = new AbortController();
  const current = () => job === round && !reader.signal.aborted && job.capture === reader;
  if (!freshRound) hint.textContent = '握拳轻挥三次，第三下直接出拳，不用停。说「不玩了」退出。';
  tracking('请握拳');
  let previous = 0, started = false;
  try {
    const result = await followRhythm(video,reader.signal, sample => {
      if (!current()) return;
      job.height = sample.height;
      job.firstStable = sample.firstStable;
      if (sample.missing && !sample.ready) tracking('手移回镜头');
      else if (sample.beats === 3) tracking('亮出手势');
      else if (sample.preparing || sample.beats) tracking('正在跟手');
      else if (sample.ready) tracking('握拳就绪');
      else tracking('请握拳');
      // Never start a recorder simply because the previous round ended. An
      // actual lift is the start of the next round, including for consent.
      if (!started && (sample.armed || sample.beats)) {
        started = true;
        hint.title = '';
        hint.textContent = '跟上了，第三下直接出拳。';
        job.log = startLog();
        $('#recordState').textContent = $('#handPixels').checked ? '正在记录手部区域和骨架' : '正在记录手部骨架';
        $('#recordState').hidden = !job.log;
      } else if (started && !sample.beats && !sample.armed) {
        started = false;
        job.log?.cancel(); job.log = null;
        $('#recordState').hidden = true;
      }
      job.log?.sample(sample);
      if (sample.cue) {
        job.cue = sample.time;
        hint.textContent = '出拳！';
        buttons(true);
      }
      if (sample.beats !== previous) {
        previous = sample.beats;
        count.hidden = !previous;
        count.textContent = ['', '石头', '剪刀', '布！'][previous];
        if (previous) sound([previous === 3 ? 840 : 440]);
      }
    }, {holdMs:holdMs(), freshRound, continuous:true});
    if (!current()) return;
    if (result.move) {
      job.cue = result.cue;
      choose(job,result.move,'camera');
    } else {
      if (result.source && cameraReady()) {
        if (started) hint.textContent = '没看清，本局不计分。重新挥三次就好。';
        arm(null,null,true);
      } else {
        endRound();
        hint.textContent = '本机手势识别未就绪，请重试或点选手势。';
      }
    }
  } catch {
    if (current()) {
      endRound();
      hint.textContent = '手势识别暂不可用，本局不计分。可以点选手势。';
    }
  }
}
function arm(move, source, freshRound = false) {
  endRound();
  if (!freshRound) hint.title = '';
  const job = round = {id:roundId(),player:currentPlayer(),height:.35};
  if (move) choose(job,move,source);
  else if (cameraReady()) capture(job,freshRound);
  else if (!freshRound) hint.textContent = '开镜头后握拳上下挥三次，第三下直接出拳。也可以说「我出石头」或点选。';
}
async function start(move, source, restart=false) {
  if (!playing()) return;
  if (match) {
    if (!round || restart) arm(move,source);
    else if (move) choose(round,move,source);
    return;
  }
  // One animation owns the view until explicit exit. Round IDs, readers and
  // logs change independently so closing a reader never zooms the camera out.
  const owner = match = new AbortController();
  arm(move,source);
  try {
    await world.playHand(() => round?.robot, owner.signal, move ? 430 : 690,
      () => { if (match === owner) scoreShown(round); },
      () => round?.capture ? (round.cue == null ? round.height : 0) : null);
  } catch (error) {
    if (match === owner) hint.textContent = `${error.name === 'AbortError' ? '动作中止' : error.message}，本局不计分。`;
  } finally {
    if (match === owner) { cancel(); updateWarmup(); }
  }
}
export function cameraChanged() {
  if (!cameraReady()) {
    stopWarmup();
    if (round?.capture && !round.move) {
      endRound();
      hint.textContent = '镜头已关闭。可以说「我出布」或点选手势。';
    }
  } else if (playing() && !round?.move) start(null,null,true);
  else updateWarmup();
}
export function play(stage, move, onResult) {
  if (move === 'stop') return leave();
  world = stage; report = onResult;
  if (!playing()) {
    bar.hidden = false; $('.quick').hidden = true;
    $('#roundLabel').textContent = '石头剪刀布 · 连续反制';
  }
  if (move === 'start') start();
  else if (Object.hasOwn(names,move)) start(move, 'speech');
}
for (const button of choices) button.onclick = () => start(button.dataset.gesture, 'manual');
$('#again').onclick = () => { stopWarmup(); start(null,null,true); };
$('#nextPlayer').onclick = () => {
  cancel(); stopWarmup(); clearPlayer(); newPlayer(); scoreboard(); start();
  toast('已切换玩家，录像默认关闭');
};
$('#endGame').onclick = leave;
export function shortcut(e) {
  if (e.code === 'Space') { e.preventDefault(); $('#again').click(); }
  else if (e.code === 'Escape') leave();
  else if (/^[123]$/.test(e.key)) choices[Number(e.key)-1].click();
}
