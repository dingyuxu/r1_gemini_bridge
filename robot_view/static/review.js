// R1 动作审核页面
//
// 每 0.4 s 轮询 /api/actions，刷新审核开关、计划列表和当前计划的发送进度。
// 选中一个计划时，从 /api/actions/<编号> 读出完整计划（服务端直接读计划文件），画出：
//   - 头俯仰 / 头偏航的目标角和权重随时间的曲线（按阶段 enable / move / hold / release 分段着色）
//   - 逐帧表格：点一行，右边显示这一帧要发送的完整 LowCmd_（mode_pr、mode_machine、35 个 motor_cmd、reserve、crc）
// "确认发送" / "拒绝" / "中止" 分别调用 approve / reject / abort。
const $ = (s) => document.querySelector(s);
const STATUS = { pending: '待审核', sending: '发送中', done: '已完成', rejected: '已拒绝', aborted: '已中止', failed: '失败' };
const PHASE_COLOR = { enable: '#3a3f4b', move: '#1d2c4a', hold: '#1f3a33', release: '#3a2f1d' };
const deg = (r) => (r * 180) / Math.PI;
const f1 = (v) => (v >= 0 ? '+' : '') + v.toFixed(1);
const S = { status: null, selected: null, plan: null, summary: null, selFrame: 0, lastSent: -1 };

async function api(path, opts) {
  const res = await fetch(path, opts);
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.detail || `HTTP ${res.status}`);
  return body;
}
const post = (path, data) => api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data || {}) });
const badge = (st) => `<span class="badge s-${st}">${STATUS[st] || st}</span>`;
function msg(el, text, ok) { el.textContent = text; el.className = 'msg ' + (ok ? 'ok' : 'err'); }

// ---------------------------------------------------------------- look 限位
// 上下限来自后端 /api/actions 的 look_limits（= actions/config.py 的软限位），对称：-lim ~ +lim。
// 这里只做标注和提醒；超出的值照样能提交，规划时会被截到限位并在计划里写警告（look.py）
function renderLookLimits(lims) {
  if (!lims) return;
  for (const [id, key, neg, pos] of [['yaw', 'yaw_deg', '向右', '向左'], ['pitch', 'pitch_deg', '抬头', '低头']]) {
    const lim = lims[key], input = $('#' + id), label = $('#' + id + '-lim');
    input.min = -lim; input.max = lim;
    const v = parseFloat(input.value);
    const over = Number.isFinite(v) && Math.abs(v) > lim;
    label.textContent = `范围：${f1(-lim)}°（${neg}）~ ${f1(lim)}°（${pos}）` + (over ? `，当前值超出，会被截到 ${f1(Math.sign(v) * lim)}°` : '');
    label.className = 'lim' + (over ? ' over' : '');
  }
}
for (const id of ['yaw', 'pitch']) $('#' + id).addEventListener('input', () => renderLookLimits(S.status && S.status.look_limits));

// ---------------------------------------------------------------- 轮询
async function poll() {
  try {
    S.status = await api('/api/actions');
  } catch (e) {
    $('#sending-chip').textContent = '⚠ 连不上服务：' + e.message;
    return;
  }
  const st = S.status;
  $('#review').checked = st.review;
  $('#plan-dir').textContent = st.plan_dir;
  const chip = $('#target-chip');
  chip.textContent = `发送目标：${st.target}`;
  chip.className = 'badge ' + (st.real_robot ? 's-failed' : st.can_send ? 's-sending' : 's-rejected');
  chip.title = st.can_send ? '' : '这个模式下可以生成、存盘、查看计划，但不会发送任何报文';
  $('#real-banner').hidden = !st.real_robot;
  renderLookLimits(st.look_limits);
  const sp = st.sending != null ? st.plans.find((p) => p.id === st.sending) : null;
  $('#sending-chip').textContent = sp ? `▶ 发送中 #${sp.id}：${sp.sent}/${sp.n_frames} 帧` : '空闲';
  renderList();
  if (S.selected != null) {
    S.summary = st.plans.find((p) => p.id === S.selected) || S.summary;
    renderStatus();
  }
}

function renderList() {
  const plans = S.status.plans;
  if (!plans.length) { $('#plans').innerHTML = '<div class="muted">还没有计划</div>'; return; }
  $('#plans').innerHTML = plans.map((p) => `
    <div class="row ${p.id === S.selected ? 'sel' : ''}" data-id="${p.id}">
      <div>#${p.id} ${p.action} · yaw ${f1(p.effective.yaw_deg)}° pitch ${f1(p.effective.pitch_deg)}° ${badge(p.status)}</div>
      <div class="muted mono">${p.created.slice(11)} · ${p.n_frames} 帧 · ${p.duration_s} s${p.warnings.length ? ` · <span style="color:var(--warn)">${p.warnings.length} 条警告</span>` : ''}</div>
    </div>`).join('');
  document.querySelectorAll('#plans .row').forEach((el) => el.onclick = () => select(Number(el.dataset.id)));
}

// ---------------------------------------------------------------- 计划详情
async function select(id) {
  S.selected = id;
  S.lastSent = -1;
  try {
    const r = await api(`/api/actions/${id}`);
    S.plan = r.plan;
    S.summary = r.summary;
  } catch (e) {
    $('#detail').innerHTML = `<div class="err">读取计划 #${id} 失败：${e.message}</div>`;
    return;
  }
  S.selFrame = 0;
  renderDetail();
  renderStatus();
  if (S.status) renderList();
}

function renderDetail() {
  const p = S.plan, s = S.summary;
  const sq = p.start_q, tq = p.target_q;
  const otherSame = (f) => Object.keys(sq).every((k) => k === '29' || k === '30' || Math.abs(f.msg.motor_cmd[Number(k)].q - sq[k]) < 1e-6);
  const rows = p.frames.map((f) => `
    <tr data-seq="${f.seq}"><td>${f.seq}</td><td>${f.t.toFixed(2)}</td><td class="l">${f.phase}</td><td>${f.msg.mode_pr}</td>
    <td>${f1(deg(f.msg.motor_cmd[29].q))}</td><td>${f1(deg(f.msg.motor_cmd[30].q))}</td>
    <td class="l">${otherSame(f) ? '<span class="muted">= 起始</span>' : '<span class="err">有变化</span>'}</td></tr>`).join('');
  $('#detail').innerHTML = `
    <h2>计划 #${p.id} · ${p.action} <span id="d-badge"></span></h2>
    <div class="kv">
      <div>请求参数</div><div class="mono">${JSON.stringify(p.request)}</div>
      <div>实际生效</div><div class="mono">yaw ${f1(p.effective.yaw_deg)}°，pitch ${f1(p.effective.pitch_deg)}°，move ${p.effective.move_s} s，hold ${p.effective.hold_s} s，release ${p.effective.release_s} s</div>
      <div>头俯仰 29</div><div class="mono">${f1(deg(sq['29']))}° → ${f1(deg(tq['29']))}°</div>
      <div>头偏航 30</div><div class="mono">${f1(deg(sq['30']))}° → ${f1(deg(tq['30']))}°</div>
      <div>起始姿势来源</div><div>${p.start_pose_source || '—'}</div>
      <div>报文</div><div class="mono">${p.n_frames} 帧 · ${p.frame_hz} Hz · 共 ${p.duration_s} s · 每帧 13 个关节</div>
      <div>计划文件</div><div class="mono">${s.file}</div>
      <div>发送记录</div><div class="mono">${s.sent_file}<span class="muted">（发送后生成：每行一条实际发出的 LowCmd_）</span></div>
      <div>sha256</div><div class="mono">${s.sha256.slice(0, 16)}…（发送前会重新核对）</div>
    </div>
    ${p.warnings.length ? `<ul class="warnings">${p.warnings.map((w) => `<li>${w}</li>`).join('')}</ul>` : ''}
    <div class="actions">
      <button class="go" id="approve">确认无误，开始发送</button>
      <button id="reject">拒绝</button>
      <button class="danger" id="abort" title="不再发计划剩下的帧，改为 1 s 内把权重线性降到 0（平滑交还运控）">中止（1 s 平滑释放）</button>
      <progress id="prog" max="${p.n_frames}" value="0"></progress><span class="mono" id="prog-text"></span>
    </div>
    <div class="msg" id="d-msg"></div>
    <div class="legend"><span style="color:#4f8cff">━ 头俯仰 q（°）</span><span style="color:#37c5a3">━ 头偏航 q（°）</span>
      <span style="color:#f5a524">┅ 权重 mode_pr/100（右轴 0–1）</span><span class="muted">│ 白线 = 选中帧，蓝线 = 已发送到</span></div>
    <canvas id="chart"></canvas>
    <div id="detail-grid" style="margin-top:10px">
      <div id="frames-wrap"><table>
        <thead><tr><th>seq</th><th>t (s)</th><th class="l">阶段</th><th>mode_pr</th><th>头俯仰 q°</th><th>头偏航 q°</th><th class="l">其余 11 关节</th></tr></thead>
        <tbody id="frames">${rows}</tbody></table></div>
      <div><div class="muted" style="margin-bottom:6px">第 <span id="f-seq"></span> 帧要发送的 LowCmd_（q 的单位是弧度；// 后是注释，不属于报文，注释里的度数是换算值）</div><pre id="frame-json"></pre></div>
    </div>`;
  $('#approve').onclick = async () => { try { await post(`/api/actions/${p.id}/approve`); msg($('#d-msg'), '已开始发送', true); } catch (e) { msg($('#d-msg'), e.message); } poll(); };
  $('#reject').onclick = async () => { try { await post(`/api/actions/${p.id}/reject`); msg($('#d-msg'), '已拒绝', true); } catch (e) { msg($('#d-msg'), e.message); } poll(); };
  $('#abort').onclick = async () => { await post('/api/actions/abort'); msg($('#d-msg'), '已请求中止', true); poll(); };
  document.querySelectorAll('#frames tr').forEach((tr) => tr.onclick = () => showFrame(Number(tr.dataset.seq)));
  showFrame(0);
}

function renderStatus() {
  const s = S.summary;
  if (!s || !S.plan || !$('#d-badge')) return;
  $('#d-badge').innerHTML = badge(s.status) + (s.error ? ` <span class="err">${s.error}</span>` : '');
  const canSend = !S.status || S.status.can_send;
  $('#approve').disabled = !canSend || s.status !== 'pending' || (S.status && S.status.sending != null);
  $('#approve').title = canSend ? '' : `发送目标未启用（${S.status.target}）：只能查看，不能发送`;
  $('#approve').textContent = S.status && S.status.real_robot ? '确认无误，发送到真机' : '确认无误，开始发送';
  $('#reject').disabled = s.status !== 'pending';
  $('#abort').disabled = s.status !== 'sending';
  $('#prog').value = s.sent;
  $('#prog-text').textContent = `已发送 ${s.sent}/${s.n_frames} 帧` + (s.release_frames ? ` + 平滑释放 ${s.release_frames} 帧` : '');
  if (s.sent !== S.lastSent) {           // 已发送的行变灰
    document.querySelectorAll('#frames tr').forEach((tr) => tr.classList.toggle('sent', Number(tr.dataset.seq) < s.sent));
    S.lastSent = s.sent;
    drawChart();
  }
}

function showFrame(seq) {
  S.selFrame = seq;
  const f = S.plan.frames[seq];
  const m = f.msg;
  // 注释里给 13 个上半身关节补上换算成度的 q（报文里是弧度，不变）
  const sgn = (v) => (Math.abs(v) < 0.005 ? ' 0.00' : (v > 0 ? '+' : '−') + Math.abs(v).toFixed(2));
  const lines = m.motor_cmd.map((c, k) => {
    const name = S.plan.joints[String(k)];
    const note = name ? `${name.padEnd(22)} q = ${sgn(deg(c.q))}°` : '（arm_sdk 不用，接收端忽略）';
    return `      ${JSON.stringify(c)},`.padEnd(96) + `// [${String(k).padStart(2)}] ${note}`;
  });
  lines[lines.length - 1] = lines[lines.length - 1].replace('},', '} ');
  $('#frame-json').textContent =
    `// seq ${f.seq} · t ${f.t} s · ${f.phase}（这一行不属于报文）\n` +
    `{\n  "mode_pr": ${m.mode_pr},\n  "mode_machine": ${m.mode_machine},\n  "motor_cmd": [\n${lines.join('\n')}\n  ],\n` +
    `  "reserve": ${JSON.stringify(m.reserve)},\n  "crc": ${m.crc}\n}`;
  $('#f-seq').textContent = seq;
  document.querySelectorAll('#frames tr.sel').forEach((tr) => tr.classList.remove('sel'));
  const tr = document.querySelector(`#frames tr[data-seq="${seq}"]`);
  if (tr) tr.classList.add('sel');
  drawChart();
}

// ---------------------------------------------------------------- 曲线
function drawChart() {
  const cv = $('#chart');
  if (!cv || !S.plan) return;
  const dpr = window.devicePixelRatio || 1, W = cv.clientWidth, H = cv.clientHeight;
  cv.width = W * dpr; cv.height = H * dpr;
  const ctx = cv.getContext('2d');
  ctx.scale(dpr, dpr);
  const fr = S.plan.frames, n = fr.length, pad = { l: 40, r: 34, t: 16, b: 18 };
  const pitch = fr.map((f) => deg(f.msg.motor_cmd[29].q)), yaw = fr.map((f) => deg(f.msg.motor_cmd[30].q));
  let lo = Math.min(0, ...pitch, ...yaw), hi = Math.max(0, ...pitch, ...yaw);
  if (hi - lo < 10) { hi += 5; lo -= 5; }
  const X = (i) => pad.l + (W - pad.l - pad.r) * i / Math.max(1, n - 1);
  const Y = (v) => pad.t + (H - pad.t - pad.b) * (1 - (v - lo) / (hi - lo));
  const YW = (w) => pad.t + (H - pad.t - pad.b) * (1 - w);
  // 阶段底色 + 名称
  let start = 0;
  for (let i = 1; i <= n; i++) {
    if (i === n || fr[i].phase !== fr[start].phase) {
      ctx.fillStyle = PHASE_COLOR[fr[start].phase] || '#222';
      ctx.fillRect(X(start), pad.t, Math.max(2, X(i - 1) - X(start)), H - pad.t - pad.b);
      ctx.fillStyle = '#8b93a7'; ctx.font = '11px sans-serif';
      ctx.fillText(fr[start].phase, X(start) + 3, pad.t - 4);
      start = i;
    }
  }
  // 坐标轴刻度
  ctx.fillStyle = '#8b93a7'; ctx.font = '11px sans-serif';
  [lo, 0, hi].forEach((v) => { ctx.fillText(v.toFixed(0) + '°', 4, Y(v) + 4); ctx.strokeStyle = '#2a2f3a'; ctx.beginPath(); ctx.moveTo(pad.l, Y(v)); ctx.lineTo(W - pad.r, Y(v)); ctx.stroke(); });
  ctx.fillText('1', W - pad.r + 6, YW(1) + 4); ctx.fillText('0', W - pad.r + 6, YW(0) + 4);
  ctx.fillText(`${S.plan.duration_s} s`, W - pad.r - 30, H - 4);
  const line = (vals, ymap, color, dash) => {
    ctx.strokeStyle = color; ctx.lineWidth = 2; ctx.setLineDash(dash || []);
    ctx.beginPath(); vals.forEach((v, i) => (i ? ctx.lineTo(X(i), ymap(v)) : ctx.moveTo(X(i), ymap(v)))); ctx.stroke();
    ctx.setLineDash([]);
  };
  line(fr.map((f) => f.msg.mode_pr / 100), YW, '#f5a524', [4, 3]);
  line(pitch, Y, '#4f8cff');
  line(yaw, Y, '#37c5a3');
  const vline = (i, color) => { ctx.strokeStyle = color; ctx.lineWidth = 1; ctx.beginPath(); ctx.moveTo(X(i), pad.t); ctx.lineTo(X(i), H - pad.b); ctx.stroke(); };
  if (S.summary && S.summary.sent > 0) vline(Math.min(n - 1, S.summary.sent - 1), '#4f8cff');
  vline(S.selFrame, '#ffffff');
}
window.addEventListener('resize', drawChart);

// ---------------------------------------------------------------- 顶部控件
$('#review').onchange = async (e) => { try { await post('/api/actions/review', { enabled: e.target.checked }); } catch (err) { alert(err.message); } poll(); };
$('#create').onclick = async () => {
  const body = { yaw_deg: $('#yaw').value, pitch_deg: $('#pitch').value, move_s: $('#move').value, hold_s: $('#hold').value };
  try {
    const p = await post('/api/actions/look', body);
    msg($('#create-msg'), `已生成计划 #${p.id}（${STATUS[p.status]}）${p.warnings.length ? '，有警告，请看详情' : ''}`, true);
    await poll();
    await select(p.id);
  } catch (e) {
    msg($('#create-msg'), '生成失败：' + e.message);
    poll();
  }
};

poll();
setInterval(poll, 400);
