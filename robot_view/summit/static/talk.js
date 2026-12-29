import { $, icon, modelStatus, toast, startupError } from './common.js';
import { createLive } from './live.js';
import { microphoneChanged } from './game.js';
import { recentSwing } from './rhythm.js';
import { setupLocation, showSources } from './local-context.js';
import { fillModels, selectedModel } from './model-list.js';

const selector = $('#talkModel'), messages = $('#messages'), input = $('#words');
const muted = () => $('#sound').ariaPressed !== 'true';
const partial = new Map();
let live, onEnd, releaseVoiceCamera, testing = false;
const readText = $('#readText');

export function gameResult(result, feedback) {
  message('round', result);
  if (live && feedback) live.sendText(feedback, {feedback:true});
  else if (!live) readER(result);
}

export function message(type, text, pending = false) {
  const bubble = partial.get(type) || document.createElement('p');
  bubble.className = type;
  bubble.textContent = text;
  if (!bubble.isConnected) messages.append(bubble);
  if (pending) partial.set(type, bubble); else partial.delete(type);
  while (messages.childElementCount > 80) messages.querySelector(':scope > p').remove();
  messages.scrollTop = messages.scrollHeight;
  return bubble;
}

function guessing(stage, desk) {
  $('#guessStatus').hidden = !stage;
  $('#examples').hidden = !!stage;
  if (!stage) return;
  const labels = {ready:'默选物品', q1:'第 1 / 3 问', q2:'第 2 / 3 问', q3:'第 3 / 3 问', guess:'揭晓答案', verdict:'猜对了吗？'};
  const hint = desk && stage !== 'verdict' ? `${desk.remaining} 件` : '三问猜物';
  $('#guessStage').textContent = `${hint} · ${labels[stage]}`;
  const yes = $('#guessYes'), no = $('#guessNo');
  yes.dataset.prompt = yes.textContent = ({ready:'准备好了', guess:'继续', verdict:'猜对了'})[stage] || '是的';
  no.dataset.prompt = no.textContent = stage === 'verdict' ? '猜错了' : '不是';
  no.hidden = ['ready','guess'].includes(stage);
}

function state(text, active = false) {
  $('#state').textContent = text;
  $('.talk-state').classList.toggle('active', active);
}

function buttons() {
  const model = selectedModel();
  microphoneChanged(!!live?.hasMic());
  $('#addMic').hidden = !live?.canAddMic();
  $('#speak').disabled = !model?.enabled;
  $('#live1Test').hidden = !model?.demoOnly || !model.enabled || !!live;
  $('#sendWords').disabled = testing || (!!model?.demoOnly && !model.enabled);
  $('#words').disabled = $('#sendWords').disabled;
  $('#speak').classList.toggle('on', !!live);
  icon($('#speak'), live ? 'stop' : 'mic');
  $('#speak span').textContent = testing ? '结束试音' : live ? '结束会话' : '开始对话';
  $('#scan').textContent = '扫描场景';
  $('#scan').disabled = !model?.enabled || $('#scan').ariaBusy === 'true';
  $('#talkMode').textContent = '实时对话';
  $('#provider').textContent = ({vertex:'Vertex AI', apikey:'Gemini API', proxy:'ER 代理'})[model?.provider] || '';
  $('#readOption').hidden = model?.output !== 'TEXT' || !window.speechSynthesis;
  const voice = !model?.enabled ? '' : model.output === 'TEXT' ? 'ER 仅返回文字。' : 'Live 原生语音。';
  $('#shareHint').textContent = voice + (live ? '开镜头时每秒向模型发送一帧，可随时关闭。' :
    '开始对话将启用麦克风和摄像头，每秒向模型发送一帧。');
}

export function mute() { window.speechSynthesis?.cancel(); }

readText.onchange = () => { if (!readText.checked) mute(); };

function readER(text) {
  if (selectedModel()?.output !== 'TEXT' || !readText.checked || muted() || !window.speechSynthesis) return;
  mute();
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.lang = /[\u4e00-\u9fff]/.test(text) ? 'zh-CN' : 'en-US';
  speechSynthesis.speak(utterance);
}

export function disconnect() {
  const hadSession = !!live;
  const previous = live;
  live = null; testing = false; previous?.stop();
  releaseVoiceCamera?.(); releaseVoiceCamera = null;
  onEnd?.();
  guessing(null);
  partial.clear();
  mute();
  if (hadSession) state('会话已结束');
  buttons();
}

function resetTalk() {
  disconnect();
  messages.replaceChildren();
  const stream = selectedModel();
  if (stream?.demoOnly) {
    state(stream.enabled ? 'Live 1 · 等待试音或对话' : 'Live 1 · 尚未接入');
    $('#examples').hidden = !stream.enabled;
    if (!stream.enabled) {
      message('error', stream.reason + ' 本页不会切换到其他模型。');
      return;
    }
    message('tip', '仅使用 gemini-live-1。点击「试音」发送一句测试文字，或直接开始对话。收到模型音频后会显示「已收到原生语音」。');
    return;
  }
  const checkOnConnect = stream?.key === 'live1' && stream.provider === 'vertex';
  const ready = checkOnConnect ? `Live 1 · ${stream.location} · 连接时验证可用性` : '准备就绪';
  state(stream?.enabled ? ready : '尚未配置实时模型，仍可使用仿真和猜拳');
  message('assistant', '你好，我是 Gemini！从桌上默选一件物品，我用三个问题来猜。也可以和我猜拳，或者让我帮你规划任务。');
  message('tip', '试着说「把篮球放到地上」，再说「把它放回桌上」。桌面操作和猜物都不用开摄像头。');
}

export function setupTalk({onMotion, onActivity, onText, onGuess, reset, voiceCamera}) {
  onEnd = reset;
  const localContext = setupLocation(clearPrevious => {
    if (live && clearPrevious) {
      disconnect(); // 关闭位置或撤销设备定位时，丢弃模型已收到的旧位置。
      state('位置已更新，已结束旧会话');
    } else live?.updateLocation();
  });
  modelStatus.then(status => {
    fillModels(status);
    resetTalk();
  }).catch(error => {
    selector.replaceChildren(new Option('模型配置未加载', ''));
    selector.disabled = true;
    state('无法读取模型配置');
    startupError('模型配置加载失败。请检查登录状态后重新加载。', error);
  });

  function startLive(microphone, onFailure, soundCheck = false) {
    const model = selectedModel();
    if (!model?.enabled) return Promise.resolve(false);
    let failed = false, heard = '', typed = false, handled = false, earlyMove = null, reply = '';
    let answer;
    function clearTurn() {
      answer = null;
      heard = ''; typed = false; reply = ''; handled = false; earlyMove = null;
    }
    let heardAudio = false;
    const client = createLive({model:model.key, muted, soundCheck,
      video:soundCheck ? null : $('#eyes'), localContext:soundCheck ? null : localContext, onEvent(event) {
      if (live !== client) return;
      const {type, text} = event;
      if (type === 'native_audio') {
        heardAudio = true;
        if (model.key === 'live1') state('Live 1 · 已收到原生语音', true);
      } else if (type === 'activate_camera') {
        if (microphone && model.key === 'live1') releaseVoiceCamera = voiceCamera();
      } else if (type === 'closed') {
        live = null;
        testing = false;
        releaseVoiceCamera?.(); releaseVoiceCamera = null;
        onGuess(null);
        guessing(null);
        partial.clear();
        mute();
        if (!failed) state(soundCheck && heardAudio ? 'Live 1 · 已收到原生语音' : text);
        buttons();
      } else if (type === 'reconnecting') {
        // A new model session, not a new chat. Keep the bubbles, playback and devices.
        // A forced close has no turn_end: don't act on an unfinished transcript.
        clearTurn();
        partial.clear();
        if (model.demoOnly) state('Live 1 · 正在续连');
      } else if (type === 'error') {
        failed = true;
        if (event.draft && !input.value) input.value = event.draft;
        message('error', text); state('连接失败');
      } else if (type === 'game') {
        handled = true;
        onGuess(event);
        guessing(event.game, event.desk);
      } else if (type === 'activity') {
        handled = true;
        guessing(null);
        const spokenChant = event.activity.kind === 'rps' && earlyMove === 'start' && $('#eyes').srcObject;
        if (!spokenChant && (event.activity.kind !== 'rps' || event.activity.move !== earlyMove)) {
          onActivity(event.activity, event.taskStatus);
        }
      } else if (type === 'motion') {
        handled = true;
        onMotion(event.motion);
      } else if (type === 'turn_end' || type === 'interrupted') {
        if (type === 'turn_end' && event.grounding) {
          showSources(answer || message('assistant', ''), event.grounding);
          messages.scrollTop = messages.scrollHeight;
        }
        // Local backup for unambiguous requests only when the model did not send a tool.
        if (type === 'turn_end' && heard && !handled && $('#guessStatus').hidden) onText(heard, true);
        if (type === 'interrupted') mute();
        else if (reply && model.output === 'TEXT') readER(reply);
        clearTurn();
      } else if (type === 'status') { state(text, true); buttons(); }
      else {
        const bubble = message(type, text, event.partial);
        if (type === 'assistant') answer = bubble;
        if (model.output === 'TEXT') {
          if (type === 'assistant' && !event.partial) reply += text;
          if (type === 'user') mute();
        }
        // A spoken chant starts tracking before the model tool round trip. Never
        // interpret an individual syllable of the chant as the player's move.
        if (type === 'user' && !event.typed && !handled && $('#guessStatus').hidden && $('#eyes').srcObject) {
          const chant = (typed ? text : heard+text).replace(/[，。！？、,.!?\s]/g,'').replaceAll('石頭','石头');
          // Start on the first word only when the camera already saw a fist rise.
          if (/^石头剪[刀子]布?$/.test(chant) || (chant === '石头' && recentSwing())) {
            earlyMove = onText('石头剪刀布', true, true);
            if (earlyMove) handled = true;
          }
        }
        if (type === 'user' && !event.partial) {
          // A typed message and a voice transcript can arrive in one Live turn.
          // Do not splice them together into an unrecognizable invitation.
          heard = event.typed || typed ? text : heard + text;
          typed = !!event.typed;
          // Act on a complete, unambiguous command before the Live tool round-trip.
          // Never act on partial speech, or count the matching tool event twice.
          if (event.finalInput && !handled && $('#guessStatus').hidden) {
            earlyMove = onText(heard, true, true);
            if (earlyMove) handled = true;
          }
        }
      }
    }});
    live = client;
    testing = soundCheck;
    if (microphone && model.key !== 'live1') releaseVoiceCamera = voiceCamera();
    buttons();
    return client.start({microphone}).then(ready => {
      if (!ready && failed && !live && selectedModel() === model && onFailure?.()) return 'local';
      return ready;
    });
  }

  $('#addMic').onclick = async () => {
    const client = live;
    if (!client?.canAddMic()) return;
    $('#addMic').disabled = true;
    try { await client.addMic(); }
    catch { if (client === live) state('麦克风不可用，仍可输入文字'); }
    finally { $('#addMic').disabled = false; buttons(); }
  };
  $('#live1Test').onclick = () => {
    const model = selectedModel();
    if (live || !model?.demoOnly || !model.enabled) return;
    if (muted()) return toast('请先开启右上角的声音');
    startLive(false, undefined, true);
  };
  $('#speak').onclick = () => {
    if (live) return disconnect();
    startLive(true);
  };
  $('#talkForm').onsubmit = async e => {
    e.preventDefault();
    const text = input.value.trim();
    if (!text || testing) return;
    // An online voice model handles invitations and spoken moves as well as
    // camera/button result announcements. Keep silent/offline shortcuts local.
    const model = selectedModel();
    const nativeGame = model?.enabled && model.output === 'AUDIO' && !muted();
    if (model?.demoOnly && !model.enabled) return toast(model.reason);
    if (!live && !model?.demoOnly && onText(text, false, false, nativeGame)) { input.value = ''; return; }
    if (!selectedModel()?.enabled) return toast('未配置实时模型，可试试猜拳或内置桌面任务');
    input.value = '';
    if (!live) {
      const started = await startLive(false, () => !model.demoOnly && nativeGame && onText(text, false, true));
      if (started === 'local') return;
      if (!started) {
        if (!input.value) input.value = text;
        return;
      }
    }
    if (!live?.sendText(text)) { input.value = text; toast('语音会话尚未就绪'); }
  };
  for (const button of document.querySelectorAll('[data-prompt]')) {
    button.onclick = () => {
      input.value = button.dataset.prompt;
      $('#talkForm').requestSubmit();
    };
  }
  selector.onchange = resetTalk;
  $('#clearTalk').onclick = resetTalk;
}
