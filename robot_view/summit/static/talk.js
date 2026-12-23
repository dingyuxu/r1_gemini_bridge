import { $, icon, modelStatus, jpeg, toast } from './common.js';
import { createLive } from './live.js';
import { fillModels, shortName, scanModel } from './model-list.js';

const selector = $('#talkModel'), messages = $('#messages'), input = $('#words');
const muted = () => $('#sound').ariaPressed !== 'true';
const partial = new Map();
let config, live, recording, turn, context = [];

export function message(type, text, pending = false) {
  const bubble = partial.get(type) || document.createElement('p');
  bubble.className = type;
  bubble.textContent = text;
  if (!bubble.isConnected) messages.append(bubble);
  if (pending) partial.set(type, bubble); else partial.delete(type);
  while (messages.childElementCount > 80) messages.firstElementChild.remove();
  messages.scrollTop = messages.scrollHeight;
}

function state(text, active = false) {
  $('#state').textContent = text;
  $('.talk-state').classList.toggle('active', active);
}

function buttons() {
  const isLive = selector.value === 'live', running = !!(live || recording || turn);
  $('#speak').disabled = !config?.google;
  $('#speak').classList.toggle('on', running);
  icon($('#speak'), running ? 'stop' : 'mic');
  $('#speak span').textContent = turn ? '取消请求' : recording ? '结束并发送' : live ? '结束会话' : isLive ? '开始对话' : '录一句话';
  $('#sendWords').disabled = !!turn || !!recording;
  $('#scan').textContent = `${shortName(scanModel(selector.value))} 扫描`;
  $('#talkMode').textContent = isLive ? '实时对话' : '单轮对话';
  $('#shareHint').textContent = isLive ? '连接时发送语音或文字。开启摄像头后，Live 每秒接收一帧。' : '每次发送一条语音或文字，摄像头开启时附一帧。由 Mac 朗读回复。';
}

export function mute() { window.speechSynthesis?.cancel(); }

function speak(text) {
  if (muted() || !window.speechSynthesis) return;
  mute();
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.lang = /[\u4e00-\u9fff]/.test(text) ? 'zh-CN' : 'en-US';
  speechSynthesis.speak(utterance);
}

function base64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.split(',')[1]);
    reader.onerror = reject;
    reader.readAsDataURL(blob);
  });
}

// 单轮对话统一发送 16 kHz 单声道 WAV，不依赖浏览器原生录制容器。
async function wav(blob) {
  const decoder = new OfflineAudioContext(1, 1, 16000);
  const decoded = await decoder.decodeAudioData(await blob.arrayBuffer());
  const samples = decoded.getChannelData(0);
  const data = new DataView(new ArrayBuffer(44 + samples.length * 2));
  const tag = (offset, value) => [...value].forEach((c, i) => data.setUint8(offset+i, c.charCodeAt(0)));
  tag(0, 'RIFF'); tag(8, 'WAVEfmt '); tag(36, 'data');
  for (const [offset, value] of [[4, data.byteLength-8],[16,16],[24,16000],[28,32000],[40,data.byteLength-44]]) data.setUint32(offset, value, true);
  for (const [offset, value] of [[20,1],[22,1],[32,2],[34,16]]) data.setUint16(offset, value, true);
  samples.forEach((s, i) => data.setInt16(44 + 2*i, Math.max(-1,Math.min(1,s))*32767, true));
  return new Blob([data], {type:'audio/wav'});
}

function stopRecording(discard = false) {
  const current = recording;
  if (!current) return;
  clearTimeout(current.timer);
  if (discard || !current.recorder) recording = null;
  if (current.recorder?.state === 'recording') current.recorder.stop();
  current.stream?.getTracks().forEach(t => t.stop());
  buttons();
}

export function disconnect() {
  const hadSession = Boolean(live || turn || recording);
  turn?.abort(); turn = null;
  stopRecording(true);
  live?.stop(); live = null;
  partial.clear();
  mute();
  if (hadSession) state('会话已结束');
  buttons();
}

function resetTalk() {
  disconnect();
  context = [];
  messages.replaceChildren();
  state(config?.google ? '准备就绪' : '尚未配置 Google 模型');
  message('assistant', '你好，我是仿真 R1。你可以让我挥手打招呼，或说「把笔放到本子上」，看看我怎样完成这项任务。');
  message('tip', '下方两项桌面任务可以离线演示。打开摄像头后，切到任务规划可取用当前画面。');
}

export function setupTalk(onMotion, onTask) {
  modelStatus.then(status => {
    config = status;
    fillModels(selector, status, {live:true, initial:'live'});
    $('#provider').textContent = status.provider === 'vertex' ? 'Vertex AI' : 'Gemini API';
    resetTalk();
  }).catch(() => state('无法读取模型配置'));

  function startLive(microphone) {
    let failed = false;
    const client = createLive({model:config.live, video:$('#eyes'), muted, onEvent(event) {
      if (live !== client) return;
      const {type, text} = event;
      if (type === 'closed') {
        live = null;
        if (!failed) state(text);
        buttons();
      } else if (type === 'error') {
        failed = true;
        message('error', text); state('连接失败');
      } else if (type === 'motion') onMotion(event.motion);
      else if (type === 'status') state(text, true);
      else {
        message(type, text, event.partial);
        if (type === 'user' && !event.partial) onTask(text);
      }
    }});
    live = client;
    buttons();
    return client.start({microphone});
  }

  async function singleTurn(text, voice) {
    const request = turn = new AbortController();
    state('正在理解…', true);
    buttons();
    if (text) message('user', text);
    try {
      const picture = $('#eyes').srcObject ? await base64(await jpeg($('#eyes'), 960)) : '';
      const audio = voice ? await base64(await wav(voice)) : '';
      const res = await fetch('/api/sim/talk', {method:'POST', signal:request.signal, headers:{'Content-Type':'application/json'},
        body:JSON.stringify({model:selector.value, text, audio, picture, history:context})});
      const data = await res.json();
      if (request !== turn) return;
      if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '请检查输入长度及媒体格式');
      if (voice) {
        message('user', data.transcript || '（未识别到语音）');
        if (data.transcript && onTask(data.transcript)) return;
      }
      context.push({user:text || data.transcript, assistant:data.reply});
      context = context.slice(-6);
      message('assistant', data.reply);
      if (data.motion) onMotion(data.motion);
      speak(data.reply);
      state('准备就绪');
    } catch (err) {
      if (request.signal.aborted) return;
      message('error', err.message || '对话请求失败'); state('本轮未完成');
    } finally {
      if (turn === request) { turn = null; buttons(); }
    }
  }

  async function record() {
    mute();
    const take = recording = {chunks:[]};
    buttons(); state('请允许使用麦克风');
    try {
      const stream = await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true, channelCount:1}});
      if (take !== recording) return stream.getTracks().forEach(t => t.stop());
      take.stream = stream;
      const recorder = take.recorder = new MediaRecorder(stream);
      recorder.ondataavailable = e => take.chunks.push(e.data);
      recorder.onstop = () => {
        if (recording !== take) return;
        stream.getTracks().forEach(track => track.stop());
        clearTimeout(take.timer); recording = null;
        singleTurn('', new Blob(take.chunks, {type:recorder.mimeType}));
      };
      recorder.start();
      state('录音中，最多 25 秒', true);
      take.timer = setTimeout(() => stopRecording(), 25000);
    } catch {
      if (take !== recording) return;
      stopRecording(true); state('麦克风不可用'); toast('请检查浏览器麦克风权限，或使用文字输入');
    }
  }

  $('#speak').onclick = () => {
    if (live || turn) return disconnect();
    if (recording) return stopRecording();
    if (selector.value === 'live') startLive(true); else record();
  };
  $('#talkForm').onsubmit = async e => {
    e.preventDefault();
    const text = input.value.trim();
    if (!text || turn || recording) return;
    if (onTask(text)) { message('user', text); input.value = ''; return; }
    if (!config?.google) return toast('请先配置对话模型，或选择本地桌面任务');
    input.value = '';
    if (selector.value !== 'live') return singleTurn(text);
    if (!live && !await startLive(false)) {
      if (!input.value) input.value = text;
      return;
    }
    if (!live?.sendText(text)) { input.value = text; toast('语音会话尚未就绪'); }
  };
  selector.onchange = resetTalk;
  $('#clearTalk').onclick = resetTalk;
}
