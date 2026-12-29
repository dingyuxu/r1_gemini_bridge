export const $ = selector => document.querySelector(selector);
export const icon = (node, name) => node.querySelector('use').setAttribute('href', `icons.svg#${name}`);

// 仅表示本机配置了凭据，不代表已连通模型。
export const modelStatus = fetch('/api/status', {cache:'no-store', signal:AbortSignal.timeout(20000)})
  .then(response => {
    if (!response.ok || !response.headers.get('content-type')?.includes('application/json')) {
      throw new Error(`模型配置请求失败（HTTP ${response.status}），请确认登录状态。`);
    }
    return response.json();
  });

export function startupError(text, error) {
  console.error(text, error);
  const banner = $('#bootError');
  banner.dataset.failed = 'true';
  banner.querySelector('span').textContent = text;
  banner.hidden = false;
}

let toastTimer;
export function toast(message) {
  clearTimeout(toastTimer);
  $('#toast').textContent = message;
  $('#toast').hidden = false;
  toastTimer = setTimeout(() => { $('#toast').hidden = true; }, 3800);
}

let audio;
export function sound(frequencies) {
  if ($('#sound').ariaPressed !== 'true' || !window.AudioContext) return;
  audio ??= new AudioContext();
  if (audio.state === 'suspended') audio.resume();
  frequencies.forEach((frequency, i) => {
    const osc = audio.createOscillator(), gain = audio.createGain();
    const t = audio.currentTime + i * .10;
    osc.frequency.value = frequency;
    gain.gain.setValueAtTime(0, t);
    gain.gain.linearRampToValueAtTime(.09, t + .014);
    gain.gain.exponentialRampToValueAtTime(.0001, t + .28);
    osc.connect(gain).connect(audio.destination);
    osc.start(t);
    osc.stop(t + .30);
  });
}

// 即使权限弹窗还没关闭就切换了演示，也不要让迟到的流占用相机。
export async function openCamera(video, signal) {
  const stream = await navigator.mediaDevices.getUserMedia({ video: { width: { ideal: 1280 } }, audio: false });
  function stop() {
    stream.getTracks().forEach(track => track.stop());
    if (video.srcObject === stream) video.srcObject = null;
  }
  if (signal.aborted) return stop();
  signal.addEventListener('abort', stop, { once: true });
  video.srcObject = stream;
  await video.play();
  return stop;
}

export function jpeg(source, maxSize = 1280) {
  const w = source.videoWidth || source.naturalWidth || source.width;
  const h = source.videoHeight || source.naturalHeight || source.height;
  if (!w || !h) throw new Error('没有可用画面');
  const scale = Math.min(1, maxSize / Math.max(w, h));
  const canvas = document.createElement('canvas');
  canvas.width = Math.round(w * scale);
  canvas.height = Math.round(h * scale);
  canvas.getContext('2d').drawImage(source, 0, 0, canvas.width, canvas.height);
  return new Promise((resolve, reject) => canvas.toBlob(blob => blob ? resolve(blob) : reject(new Error('图片编码失败')), 'image/jpeg', .88));
}

export async function submitFrame(path, body, signal) {
  const response = await fetch(path, { method: 'POST', body, signal });
  const result = await response.json();
  if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : '请检查图片和任务描述');
  return result;
}
