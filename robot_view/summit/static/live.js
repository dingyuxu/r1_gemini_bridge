import { jpeg } from './common.js';

// WebSocket：上行文本为用户消息，二进制为 A + PCM16/16k 或 V + JPEG；下行 JSON 事件或 PCM16/24k。
export function createLive({ model, onEvent, video, muted = () => false }) {
  let active;

  function finishTurn(run, roles = ['user', 'assistant']) {
    for (const role of roles) {
      if (run[role]) onEvent({ type: role, text: run[role], partial: false });
      run[role] = '';
    }
  }

  function interrupt(run) {
    for (const node of run.playing) {
      node.stop();
      node.disconnect();
    }
    run.playing.clear();
    run.next = 0;
  }

  function play(run, data) {
    if (!data.byteLength || data.byteLength % 2) return;
    const ctx = run.context, pcm = new DataView(data);
    const buffer = ctx.createBuffer(1, data.byteLength / 2, 24000);
    const output = buffer.getChannelData(0);
    for (let i = 0; i < output.length; i++) output[i] = pcm.getInt16(i * 2, true) / 32768;
    const node = ctx.createBufferSource();
    node.buffer = buffer;
    node.connect(run.gain);
    node.onended = () => { run.playing.delete(node); node.disconnect(); };
    run.playing.add(node);
    // 首包留少量网络抖动余量，之后按样本时长无缝排队，插话时可立即清空。
    if (run.next < ctx.currentTime) run.next = ctx.currentTime + .04;
    node.start(run.next);
    run.next += buffer.duration;
  }

  function close(run, error) {
    if (run !== active) return;
    active = undefined;
    run.resolve(false); // 包括正在等待浏览器授权、SDK 握手时主动离开页面
    clearTimeout(run.timeout);
    clearInterval(run.camera);
    clearInterval(run.volume);
    if (run.socket) {
      run.socket.onmessage = run.socket.onerror = run.socket.onclose = null;
      run.socket.close();
    }
    run.input?.disconnect();
    run.processor?.port.close();
    run.processor?.disconnect();
    run.mic?.getTracks().forEach(track => track.stop());
    interrupt(run);
    run.gain?.disconnect();
    run.context?.close().catch(() => {});
    finishTurn(run);
    if (error) onEvent({ type: 'error', text: error });
    onEvent({ type: 'closed', text: '语音对话已结束' });
  }

  function cameraStream() {
    const stream = video?.srcObject;
    if (!stream || video.readyState < 2 || video.paused) return;
    if (stream.getVideoTracks().some(track => track.enabled && !track.muted && track.readyState === 'live')) return stream;
  }

  async function frame(run) {
    if (active !== run || run.capturing || run.socket.readyState !== WebSocket.OPEN) return;
    const stream = cameraStream();
    if (!stream) {
      if (run.sentFrame) run.socket.send(new Blob(['V']));
      run.sentFrame = false;
      return;
    }
    if (run.socket.bufferedAmount > 32000) return;
    run.capturing = true;
    try {
      const image = await jpeg(video, 768);
      // 编码期间也可能切换页面、关闭摄像头或重开一条不同的流。
      if (run === active && stream === cameraStream() && run.socket.readyState === WebSocket.OPEN) {
        run.socket.send(new Blob(['V', image]));
        run.sentFrame = true;
      }
    } catch {
      if (run === active && stream === cameraStream()) onEvent({ type: 'status', text: '画面暂时不可用，仍可继续对话' });
    } finally {
      run.capturing = false;
    }
  }

  async function receive(run, data) {
    if (run !== active) return;
    if (data instanceof ArrayBuffer) return play(run, data);
    const event = JSON.parse(data);
    switch (event.type) {
      case 'ready':
        await frame(run);
        if (run !== active) return;
        clearTimeout(run.timeout);
        run.ready = true;
        run.camera = setInterval(() => frame(run), 1000);
        onEvent({ type: 'status', text: run.mic ? '正在聆听' : '已连接，输入文字开始对话' });
        run.resolve(true);
        break;
      case 'transcript': {
        const role = event.role;
        run[role] += event.text;
        if (run[role]) onEvent({ type: role, text: run[role], partial: !event.finished });
        if (event.finished) run[role] = '';
        break;
      }
      case 'interrupted':
        interrupt(run);
        finishTurn(run);
        break;
      case 'turn_end': finishTurn(run); break;
      case 'status': case 'motion': onEvent(event); break;
      case 'error': close(run, event.text); break;
    }
  }

  async function begin(run, microphone) {
    if (!window.AudioContext || (microphone && !navigator.mediaDevices?.getUserMedia)) {
      return close(run, '无法启用音频，请使用本机 localhost 页面和支持 Web Audio 的浏览器');
    }
    const ctx = run.context = new AudioContext({ latencyHint: 'interactive' });
    await ctx.resume();
    if (run !== active) return;
    run.gain = ctx.createGain();
    run.gain.connect(ctx.destination);
    const volume = () => { run.gain.gain.value = muted() ? 0 : 1; };
    volume();
    run.volume = setInterval(volume, 50);
    if (microphone) {
      onEvent({ type: 'status', text: '请允许浏览器使用麦克风' });
      await ctx.audioWorklet.addModule(new URL('./microphone.js', import.meta.url));
      if (run !== active) return;
      const mic = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 }, video: false,
      });
      if (run !== active) return mic.getTracks().forEach(track => track.stop());
      run.mic = mic;
      mic.getAudioTracks()[0].onended = () => close(run, '麦克风已断开，请检查设备后重新开始');
      run.input = ctx.createMediaStreamSource(mic);
      run.processor = new AudioWorkletNode(ctx, 'summit-mic', { channelCount: 1, channelCountMode: 'explicit' });
      run.processor.onprocessorerror = () => close(run, '麦克风音频处理失败，请重新开始');
      run.processor.port.onmessage = ({ data }) => {
        const ws = run.socket;
        if (run === active && run.ready && ws.readyState === WebSocket.OPEN && ws.bufferedAmount < 128000) ws.send(data);
      };
      run.input.connect(run.processor);
      run.processor.connect(ctx.destination);
    }
    onEvent({ type: 'status', text: '正在连接 Gemini Live…' });
    const url = new URL('/ws/live', location.href);
    url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    url.searchParams.set('model', model);
    const socket = run.socket = new WebSocket(url);
    socket.binaryType = 'arraybuffer';
    socket.onmessage = ({ data }) => receive(run, data).catch(() => close(run, '无法处理语音数据，请重新连接'));
    socket.onerror = () => close(run, '无法连接语音服务，请检查展台服务和所选模型');
    socket.onclose = () => close(run, '语音连接已断开，请重新开始对话');
    run.timeout = setTimeout(() => close(run, '连接 Gemini Live 超时，请检查网络后重试'), 25000);
  }

  async function start({ microphone = true } = {}) {
    if (active) return active.started;
    const run = active = { playing: new Set(), next: 0, user: '', assistant: '' };
    run.started = new Promise(resolve => { run.resolve = resolve; });
    begin(run, microphone).catch(() => close(run, microphone
      ? '无法启用音频，请检查麦克风设备和浏览器授权，或改用文字输入'
      : '无法启用语音播放，请检查浏览器音频设置'));
    return run.started;
  }

  function sendText(text) {
    text = text.trim();
    if (!text || text.length > 1000 || !active?.ready || active.socket.readyState !== WebSocket.OPEN) return false;
    // 开着麦克风打字时，先收束语音气泡，避免文字覆盖部分转写。
    finishTurn(active, ['user']);
    if (active.sentFrame && !cameraStream()) frame(active);
    active.socket.send(text);
    onEvent({ type: 'user', text, partial: false });
    return true;
  }

  function stop() {
    if (active) close(active);
  }

  return { start, stop, sendText };
}
