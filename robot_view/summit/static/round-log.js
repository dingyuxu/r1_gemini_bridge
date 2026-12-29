// Local opt-in only. The recorder receives a synthetic canvas stream, never camera or audio tracks.
const names = {rock:'石头', scissors:'剪刀', paper:'布'};
const day = 24*60*60*1000, maxRounds = 50, maxBytes = 2*1024*1024;
const pending = new Set();
let consent, handPixels, summary, tools, db, onCorrection, expiry, replay;
let pixelConsent = false;
let optedIn = false, player = new Set(), mine = [], timings = [], total = 0;

// Browsers can restore a checkbox on history navigation. Restored form state
// is not permission: also require a change event for this player.
function enabled() { return optedIn && consent.checked && !consent.disabled; }
function maskEnabled() { return pixelConsent && handPixels.checked && !handPixels.disabled; }

// Use the time of the second consecutive matching detection, not the predicted
// outcome of the round. Missing hands interrupt a streak. No label, no training.
function stableAt({label, samples}) {
  if (!label) return;
  for (let i=1; i<samples.length; i++) {
    const prev = samples[i-1], curr = samples[i];
    // Calibration is stricter than gameplay: never learn from a render stall.
    if (prev.ms >= 0 && curr.ms > prev.ms && curr.ms-prev.ms <= 250 &&
        prev.move === label && curr.move === label) {
      return Math.max(120, Math.min(600, curr.ms));
    }
  }
}

export function holdMs() {
  if (!enabled()) return;
  const valid = timings.filter(t => t.until > Date.now());
  if (valid.length) return Math.round(valid.reduce((sum,t) => sum+t.ms, 0)/valid.length);
}

function node(tag, text) {
  const el = document.createElement(tag);
  if (text) el.textContent = text;
  return el;
}
function button(title, action) {
  return Object.assign(node('button', title), {type:'button', onclick:action});
}
function render(selected) {
  if (replay) {
    URL.revokeObjectURL(replay.src);
    replay.removeAttribute('src');
    replay.load();
    replay = null;
  }
  tools.replaceChildren();
  const hold = holdMs();
  summary.textContent = consent.disabled ? '记录不可用' : !enabled() ? '未记录' :
    hold ? `已开启 · ${hold} ms` : '已开启 · 默认时机';
  const info = node('p', `本机 ${total}/${maxRounds} 局 · 24 小时内 · 仅回放本次参与的记录`);
  tools.append(info);
  if (hold) tools.append(node('p', `已按 ${timings.length} 局人工标注校准 · 第三次挥拳后平均 ${hold} ms`));
  if (mine.length) {
    const round = mine.find(r => r.id === selected) || mine[0];
    const picker = node('select');
    picker.setAttribute('aria-label', '选择回放局次');
    for (const [i,r] of mine.entries()) {
      const mode = r.masked ? '手部遮罩' : '骨架';
      const option = node('option', `第 ${mine.length-i} 局 · ${mode} · 识别${names[r.move]} · 机器人出${names[r.robot]}`);
      option.value = r.id; option.selected = round === r;
      picker.append(option);
    }
    picker.onchange = () => render(picker.value);
    replay = Object.assign(node('video'), {src:URL.createObjectURL(round.clip), controls:true, playsInline:true, preload:'metadata'});
    replay.setAttribute('aria-label', '手部动作回放');
    const download = node('a', '下载本局视频');
    download.href = replay.src;
    download.download = `hand-${round.created}.${round.clip.type.startsWith('video/mp4') ? 'mp4' : 'webm'}`;
    tools.append(picker, replay, download);
    const status = round.label ? `已标注：${names[round.label]}${stableAt(round) ? '' : '（稳定帧不足，不用于校准）'}` : '请确认你实际出的手势，用于校准时机：';
    tools.append(node('p', status));
    for (const [label,name] of Object.entries(names)) {
      const save = button(`我出${name}`, () => {
        if (player.has(round.id)) update({correct:round.id, label});
      });
      save.disabled = label === round.label;
      tools.append(save);
    }
  }
  if (db) tools.append(button('清除全部本机记录与校准', () => {
    if (!confirm('清除本浏览器内所有玩家的猜拳视频、标注和时机校准？已下载的文件不受影响。')) return;
    resetPlayer();
    update({clear:true});
  }));
}

function unavailable() {
  consent.disabled = true;
  resetPlayer();
  summary.textContent = '本机记录不可用，请检查浏览器支持及存储空间';
}

// Read, prune and write atomically, including when two booth tabs are open.
// Keep only aggregate timing evidence across players, never expose old replays.
function update({add, correct, label, clear} = {}) {
  const owner = player;
  try {
    const tx = db.transaction('rounds', 'readwrite');
    const store = tx.objectStore('rounds');
    const request = store.getAll();
    let kept, changed;
    request.onsuccess = () => {
      const rows = request.result;
      if (clear) store.clear();
      if (add) { rows.push(add); store.add(add); }
      const now = Date.now();
      rows.sort((a,b) => b.created-a.created);
      kept = [];
      for (const row of rows) {
        if (clear) break;
        if (row.created <= now-day || row.created > now || kept.length >= maxRounds) {
          store.delete(row.id);
          continue;
        }
        if (correct === row.id && owner === player && row.label !== label) {
          row.label = label;
          store.put(row);
          changed = true;
        }
        kept.push(row);
      }
    };
    tx.onabort = unavailable;
    tx.oncomplete = () => {
      if (add && owner === player) player.add(add.id);
      timings = kept.map(r => ({ms:stableAt(r), until:r.created+day})).filter(t => t.ms);
      total = kept.length;
      mine = kept.filter(r => player.has(r.id));
      for (const id of player) if (!mine.some(r => r.id === id)) player.delete(id);
      clearTimeout(expiry);
      if (kept.length) expiry = setTimeout(() => update(), Math.max(1, kept.at(-1).created+day-Date.now()));
      render(correct);
      if (changed && player.has(correct)) onCorrection?.(correct, label);
    };
    return tx;
  } catch { unavailable(); }
}

export function resetPlayer() {
  if (!consent) return;
  optedIn = consent.checked = false;
  pixelConsent = handPixels.checked = false;
  handPixels.disabled = true;
  for (const capture of pending) capture.cancel();
  player = new Set();
  mine = [];
  render();
}

export function setupLog(callback) {
  consent = document.querySelector('#logConsent');
  handPixels = document.querySelector('#handPixels');
  summary = document.querySelector('#logSummary');
  tools = document.querySelector('#logTools');
  onCorrection = callback;
  consent.disabled = true;
  resetPlayer();
  consent.onchange = () => {
    if (!consent.checked || consent.disabled) return resetPlayer();
    optedIn = true;
    handPixels.disabled = false;
    render();
  };
  handPixels.onchange = () => {
    pixelConsent = enabled() && !handPixels.disabled && handPixels.checked;
    if (!pixelConsent) {
      handPixels.checked = false;
      for (const capture of pending) capture.cancel();
    }
  };
  window.addEventListener('pagehide', resetPlayer);
  try {
    const open = indexedDB.open('summit-hand-motion', 1);
    open.onupgradeneeded = () => open.result.createObjectStore('rounds', {keyPath:'id'});
    open.onerror = unavailable;
    open.onsuccess = () => {
      db = open.result;
      consent.disabled = !globalThis.MediaRecorder || !node('canvas').captureStream;
      update();
    };
  } catch { unavailable(); }
}

// Clip BEFORE copying any camera pixels. A moving hand can leave the mask;
// discard stale or implausible detections rather than expanding the crop.
function drawMask(ctx, video, points, time) {
  const age = performance.now()-time;
  if (age < 0 || age > 80 || video.readyState < 2 || video.paused ||
      !video.videoWidth || !video.videoHeight ||
      points.some(([x,y]) => x<0 || x>1 || y<0 || y>1)) return false;
  const xy = points.map(([x,y]) => [x*480, y*360]);
  const palm = Math.hypot(xy[0][0]-xy[9][0], xy[0][1]-xy[9][1]);
  if (palm < 12 || palm > 120) return false;
  const outline = [0,1,5,9,13,17].map(i => xy[i]);
  const area = outline.reduce((sum,[x,y],i) => sum + x*outline.at(i-1)[1]-y*outline.at(i-1)[0],0);
  if (Math.abs(area) < .2*palm*palm) return false;
  if (area > 0) outline.reverse(); // Same winding as the finger capsules.
  const radius = Math.min(10, palm*.09);
  const xs = xy.map(p => p[0]), ys = xy.map(p => p[1]);
  const x = Math.max(0, Math.min(...xs)-radius), y = Math.max(0, Math.min(...ys)-radius);
  const w = Math.min(480, Math.max(...xs)+radius)-x, h = Math.min(360, Math.max(...ys)+radius)-y;
  if (w > 270 || h > 270) return false;
  ctx.save();
  try {
    ctx.beginPath();
    ctx.moveTo(...outline[0]);
    for (const point of outline.slice(1)) ctx.lineTo(...point);
    ctx.closePath();
    for (let i=1; i<21; i++) {
      if (i%4 === 1) continue;
      const [a,b] = xy[i-1], [c,d] = xy[i];
      if (Math.hypot(c-a,d-b) > palm*.8) return false;
      const angle = Math.atan2(d-b,c-a) + Math.PI/2;
      ctx.moveTo(a+radius*Math.cos(angle), b+radius*Math.sin(angle));
      ctx.arc(a,b,radius,angle,angle+Math.PI);
      ctx.arc(c,d,radius,angle+Math.PI,angle+2*Math.PI);
      ctx.closePath();
    }
    ctx.clip();
    const sx = video.videoWidth/480, sy = video.videoHeight/360;
    ctx.drawImage(video, x*sx,y*sy,w*sx,h*sy, x,y,w,h);
    return true;
  } catch { return false; } finally { ctx.restore(); }
}

function draw(ctx, points, beats, cue, move, video, time) {
  ctx.fillStyle = '#102037'; ctx.fillRect(0,0,480,360);
  const masked = !!(points && video && drawMask(ctx,video,points,time));
  ctx.fillStyle = '#fff'; ctx.font = '18px sans-serif';
  ctx.fillText(`${cue ? '出拳' : `${beats}/3`} · ${names[move] || '—'}`, 16, 28);
  if (masked || !points) return masked;
  ctx.strokeStyle = '#63e7cf'; ctx.lineWidth = 4;
  ctx.beginPath();
  for (let i=1; i<21; i++) {
    const [x,y] = points[i], [px,py] = points[i%4 === 1 ? 0 : i-1];
    ctx.moveTo(480*px,360*py); ctx.lineTo(480*x,360*y);
  }
  ctx.stroke();
  for (const [x,y] of points) {
    ctx.beginPath(); ctx.arc(480*x,360*y,4,0,Math.PI*2); ctx.fill();
  }
}

export function startLog() {
  if (!enabled() || !update()) return null;
  const camera = maskEnabled() ? document.querySelector('#eyes') : null;
  const source = camera?.srcObject;
  const permitted = () => enabled() && (!camera || (maskEnabled() && source && camera.srcObject === source));
  let stream, recorder, timeout, result, tx, masked = false;
  const chunks = [], frames = [];
  function stop() {
    if (recorder && recorder.state !== 'inactive') recorder.stop();
    stream?.getTracks().forEach(track => track.stop());
    stream = null;
    ctx?.clearRect(0,0,480,360);
  }
  function cancel() {
    if (!pending.delete(log)) return;
    clearTimeout(timeout);
    stop();
    if (tx) {
      tx.onabort = null;
      try { tx.abort(); } catch { /* Already committed. */ }
    }
  }
  const log = {
    cancel,
    sample({points, move, time, beats, cue}) {
      if (!pending.has(log) || result || !Number.isFinite(time)) return;
      if (!permitted()) return cancel();
      const visible = points?.length === 21 && points.every(p => Number.isFinite(p?.[0]) && Number.isFinite(p?.[1]));
      const gesture = visible && Object.hasOwn(names,move) ? move : null;
      if (frames.length >= 1500) return cancel();
      frames.push({time, move:gesture, visible});
      if (draw(ctx, visible ? points : null, beats, cue, gesture, camera, time)) masked = true;
    },
    finish({id, move, robot, cue}) {
      if (result || !pending.has(log)) return;
      if (!permitted() || !id || !Number.isFinite(cue) || !frames.some(f => f.visible) ||
          !Object.hasOwn(names,move) || !Object.hasOwn(names,robot)) return cancel();
      const samples = frames.map(f => ({ms:Math.round(f.time-cue), move:f.move}));
      result = {id, move, robot, masked, created:Date.now(), samples};
      stop();
    },
  };
  let ctx;
  pending.add(log);
  try {
    const canvas = node('canvas');
    canvas.width = 480; canvas.height = 360;
    ctx = canvas.getContext('2d');
    stream = canvas.captureStream(20);
    recorder = new MediaRecorder(stream, {videoBitsPerSecond:350000});
    recorder.ondataavailable = e => { if (pending.has(log)) chunks.push(e.data); };
    recorder.onerror = () => { if (pending.has(log)) unavailable(); };
    recorder.onstop = () => {
      if (!pending.has(log) || !result || !permitted()) return cancel();
      const clip = new Blob(chunks, {type:recorder.mimeType || chunks[0]?.type});
      if (!clip.size || clip.size > maxBytes) return unavailable();
      tx = update({add:{...result, clip}});
      tx?.addEventListener('complete', () => {
        clearTimeout(timeout);
        pending.delete(log);
      });
    };
    recorder.start();
    draw(ctx, null, 0, false, null);
    timeout = setTimeout(cancel, 22000);
    return log;
  } catch { unavailable(); return null; }
}
