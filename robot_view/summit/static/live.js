import { jpeg } from './common.js';

// 上行文本为用户消息；二进制 A + PCM16/16k、V + JPEG、L + 会话位置 JSON。
export function createLive({ model, onEvent, video, localContext, muted = () => false, soundCheck = false }) {
  let active;
  // One run owns the media, queued playback and chat. Each link owns one SDK session.
  const current = (run, link) => run === active && run.link === link;
  const renewalError = '语音续连失败，请重新开始对话';
  const maxAudioPackets = 75, maxQueuedTexts = 4;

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
    node.onended = () => {
      run.playing.delete(node);
      node.disconnect();
      if (soundCheck && run.turnEnded && !run.playing.size) close(run);
    };
    run.playing.add(node);
    // 首包留少量网络抖动余量，之后按样本时长无缝排队，插话时可立即清空。
    // Start each utterance with a small jitter buffer; never time-stretch the Live voice.
    if (!run.next || run.next < ctx.currentTime) run.next = ctx.currentTime + .085;
    node.start(run.next);
    run.next += buffer.duration;
  }

  function detach(run) {
    const link = run.link;
    if (!link) return;
    run.link = null;
    clearTimeout(link.timeout);
    clearInterval(link.camera);
    const ws = link.socket;
    ws.onmessage = ws.onerror = ws.onclose = null;
    ws.close();
  }

  function close(run, error) {
    if (run !== active) return;
    active = undefined;
    run.resolve(false); // 包括正在等待浏览器授权、SDK 握手时主动离开页面
    detach(run);
    clearInterval(run.volume);
    clearTimeout(run.checkTimeout);
    run.input?.disconnect();
    run.processor?.port.close();
    run.processor?.disconnect();
    run.mic?.getTracks().forEach(track => track.stop());
    interrupt(run);
    run.gain?.disconnect();
    run.context?.close().catch(() => {});
    finishTurn(run);
    if (error) {
      const draft = run.queue.filter(entry => entry.text && !entry.feedback).map(entry => entry.text).join(' ');
      onEvent({ type: 'error', text: error, draft });
    }
    run.queue.length = 0;
    onEvent({ type: 'closed', text: '语音对话已结束' });
  }

  function cameraStream() {
    const stream = video?.srcObject;
    if (!stream || video.readyState < 2 || video.paused) return;
    if (stream.getVideoTracks().some(track => track.enabled && !track.muted && track.readyState === 'live')) return stream;
  }

  async function frame(run, link) {
    if (!current(run, link) || link.capturing || link.socket.readyState !== WebSocket.OPEN) return;
    const stream = cameraStream();
    if (!stream) {
      if (link.sentFrame) link.socket.send(new Blob(['V']));
      link.sentFrame = false;
      return;
    }
    if (link.socket.bufferedAmount > 32000) return;
    link.capturing = true;
    try {
      const image = await jpeg(video, 768);
      // 编码期间也可能切换页面、关闭摄像头或重开一条不同的流。
      if (current(run, link) && stream === cameraStream() && link.socket.readyState === WebSocket.OPEN) {
        link.socket.send(new Blob(['V', image]));
        link.sentFrame = true;
      }
    } catch {
      if (current(run, link) && stream === cameraStream()) onEvent({ type: 'status', text: '画面暂时不可用，仍可继续对话' });
    } finally {
      link.capturing = false;
    }
  }

  function updateLocation() {
    const link = active?.link;
    if (localContext && link?.connected && link.socket.readyState === WebSocket.OPEN) {
      link.socket.send(new Blob(['L', JSON.stringify(localContext())]));
    }
  }

  function renew(run, link) {
    if (!current(run, link)) return;
    detach(run); // Invalidate pending JPEG callbacks and racing error/close events first.
    finishTurn(run);
    onEvent({type:'reconnecting'});
    if (active === run) connect(run, true);
  }

  async function receive(run, link, data) {
    if (!current(run, link)) return;
    if (data instanceof ArrayBuffer) {
      if (model === 'live1' && (!link.connected || !data.byteLength || data.byteLength % 2)) return;
      play(run,data);
      if (model === 'live1' && !link.heardAudio) {
        link.heardAudio = true;
        onEvent({type:'native_audio', model:'gemini-live-1'});
      }
      return;
    }
    const event = JSON.parse(data);
    switch (event.type) {
      case 'ready':
        if (link.connected) return;
        if (model === 'live1' && event.model !== 'gemini-live-1') {
          return close(run, '服务端未确认 gemini-live-1，未开启演示设备。');
        }
        link.connected = true;
        if (run.deferredMic) {
          // The upstream handshake has succeeded. Reuse this exact socket;
          // there is no extra probe, model switch or second media request on renewal.
          run.deferredMic = false;
          clearTimeout(link.timeout);
          onEvent({type:'activate_camera'});
          try { await addMic(); }
          catch { return close(run, '麦克风不可用，请检查浏览器授权或改用文字输入'); }
          if (!current(run, link)) return;
        }
        updateLocation();
        await frame(run, link);
        if (!current(run, link) || link.socket.readyState !== WebSocket.OPEN) return;
        clearTimeout(link.timeout);
        link.ready = true;
        link.camera = setInterval(() => frame(run, link), 1000);
        // Only new inputs captured during this handshake. Never replay a previous command.
        for (const entry of run.queue.splice(0)) {
          if (entry instanceof ArrayBuffer) link.socket.send(entry);
          else sendText(entry.text, entry);
        }
        if (soundCheck) {
          onEvent({type:'status', text:'Live 1 · 等待原生语音…'});
          run.checkTimeout = setTimeout(() => close(run, 'Live 1 试音未完成，请检查模型服务。'), 20000);
          sendText('请只用普通话说一句：你好，现场演示准备好了。');
        } else {
          onEvent({ type: 'status', text: run.mic ? '正在聆听' : '已连接，输入文字开始对话' });
        }
        run.resolve(true);
        break;
      case 'go_away':
        // Do not cut off a turn based on a wall clock. If idle, the server close
        // is the handoff boundary instead. A duplicate notice is harmless.
        link.goAway = true;
        break;
      case 'transcript': {
        const role = event.role;
        run[role] += event.text;
        if (run[role]) onEvent({type:role, text:run[role], partial:!event.finished, finalInput:!!event.finished});
        if (event.finished) run[role] = '';
        break;
      }
      case 'interrupted':
        interrupt(run);
        finishTurn(run);
        onEvent(event);
        break;
      case 'turn_end':
        finishTurn(run);
        onEvent(event);
        if (soundCheck) {
          if (!link.heardAudio) return close(run, 'Live 1 未返回原生音频，试音未通过。');
          run.turnEnded = true;
          if (!run.playing.size) close(run);
        } else if (link.goAway) renew(run, link);
        break;
      case 'game': case 'activity':
        finishTurn(run, ['user']);
        // A task ID is local to this socket. Never acknowledge it on its successor.
        onEvent({...event, taskStatus:(id,status) => {
          if (current(run, link) && link.ready && link.socket.readyState === WebSocket.OPEN) {
            link.socket.send(new Blob(['D', JSON.stringify({id,status})]));
          }
        }});
        break;
      case 'status': case 'motion': onEvent(event); break;
      case 'error':
        close(run, link.renewing && !link.ready ? `${renewalError}：${event.text}` : event.text);
        break;
    }
  }

  // A text-only Live session can accept audio later, without losing the question history.
  async function addMic() {
    const run = active, ctx = run.context;
    if (run.mic) return;
    onEvent({ type: 'status', text: '请允许浏览器使用麦克风' });
    await ctx.audioWorklet.addModule(new URL('./microphone.js', import.meta.url));
    if (run !== active) return;
    const mic = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 }, video: false,
    });
    if (run !== active) return mic.getTracks().forEach(track => track.stop());
    try {
      run.input = ctx.createMediaStreamSource(mic);
      run.processor = new AudioWorkletNode(ctx, 'summit-mic', { channelCount: 1, channelCountMode: 'explicit' });
      run.input.connect(run.processor);
      run.processor.connect(ctx.destination);
    } catch (error) {
      mic.getTracks().forEach(track => track.stop());
      run.input?.disconnect(); run.processor?.disconnect();
      throw error;
    }
    run.mic = mic;
    mic.getAudioTracks()[0].onended = () => close(run, '麦克风已断开，请检查设备后重新开始');
    run.processor.onprocessorerror = () => close(run, '麦克风音频处理失败，请重新开始');
    run.processor.port.onmessage = ({ data }) => {
      if (run !== active) return;
      const link = run.link;
      if (link?.renewing && !link.ready) {
        // 40 ms packets: retain at most the last three seconds of speech in memory.
        if (run.queue.length >= maxAudioPackets) {
          const oldest = run.queue.findIndex(entry => entry instanceof ArrayBuffer);
          if (oldest >= 0) run.queue.splice(oldest, 1);
        }
        run.queue.push(data);
      } else if (link?.ready && link.socket.readyState === WebSocket.OPEN && link.socket.bufferedAmount < 128000) {
        link.socket.send(data);
      }
    };
    if (run.link?.ready) onEvent({type:'status', text:'正在聆听'});
  }

  async function begin(run, microphone) {
    if (!window.AudioContext || (microphone && !navigator.mediaDevices?.getUserMedia)) {
      return close(run, '请使用支持 Web Audio 的浏览器，在 HTTPS 或 localhost 页面中授权麦克风');
    }
    const ctx = run.context = new AudioContext({ latencyHint: 'interactive' });
    await ctx.resume();
    if (run !== active) return;
    run.gain = ctx.createGain();
    run.gain.connect(ctx.destination);
    const volume = () => { run.gain.gain.value = muted() ? 0 : 1; };
    volume();
    run.volume = setInterval(volume, 50);
    run.deferredMic = microphone && model === 'live1';
    if (microphone && !run.deferredMic) await addMic();
    if (run !== active) return;
    onEvent({ type: 'status', text: '正在连接 Gemini Live…' });
    connect(run, false);
  }

  function connect(run, renewing) {
    const url = new URL('/ws/live', location.href);
    url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    url.searchParams.set('model', model);
    let socket;
    try { socket = new WebSocket(url); }
    catch { return close(run, renewing ? renewalError : '无法连接语音服务，请检查网络'); }
    const link = run.link = {socket, renewing, goAway:false, ready:false};
    function disconnected(reason) {
      if (!current(run, link)) return;
      if (!soundCheck && link.goAway && link.connected) return renew(run, link);
      close(run, renewing && !link.ready ? renewalError : reason);
    }
    socket.binaryType = 'arraybuffer';
    socket.onmessage = ({ data }) => receive(run, link, data).catch(() => {
      if (current(run, link)) close(run, '无法处理语音数据，请重新连接');
    });
    socket.onerror = () => disconnected('无法连接语音服务，请检查展台服务和所选模型');
    socket.onclose = () => disconnected('语音连接已断开，请重新开始对话');
    link.timeout = setTimeout(() => disconnected('连接 Gemini Live 超时，请检查网络后重试'), 25000);
  }

  async function start({ microphone = true } = {}) {
    if (active) return active.started;
    const run = active = { playing: new Set(), next: 0, user: '', assistant: '', queue:[] };
    run.started = new Promise(resolve => { run.resolve = resolve; });
    begin(run, microphone).catch(() => close(run, microphone
      ? '无法启用音频，请检查麦克风设备和浏览器授权，或改用文字输入'
      : '无法启用语音播放，请检查浏览器音频设置'));
    return run.started;
  }

  function sendText(text, {feedback = false} = {}) {
    text = text.trim();
    const link = active?.link;
    if (!text || text.length > 1000 || !link) return false;
    if (link.renewing && !link.ready) {
      if (active.queue.filter(e => e.text).length >= maxQueuedTexts) return false;
      active.queue.push({text,feedback});
      return true;
    }
    if (!link.ready || link.socket.readyState !== WebSocket.OPEN) return false;
    // 开着麦克风打字时，先收束语音气泡，避免文字覆盖部分转写。
    finishTurn(active, ['user']);
    if (link.sentFrame && !cameraStream()) frame(active, link);
    link.socket.send(text);
    if (!feedback) onEvent({type:'user', text, partial:false, finalInput:true, typed:true});
    return true;
  }

  function stop() {
    if (active) close(active);
  }

  return { start, stop, sendText, addMic, updateLocation, hasMic:() => !!active?.mic,
    canAddMic:() => !soundCheck && active?.link?.ready && !active.mic };
}
