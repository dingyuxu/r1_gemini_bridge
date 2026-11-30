// R1 动作审核页面
//
// 启动时读一次 /api/tools，按每个动作（tool）的参数表自动生成表单（参数名、方向说明、范围、默认值），以后加 tool 不用改这里。
// 每 0.4 s 轮询 /api/actions，刷新审核开关、计划列表和当前计划的发送进度。
// 选中一个计划时，从 /api/actions/<编号> 读出完整计划（服务端直接读计划文件），画出：
//   - 动作段列表（每段的目标角、实际时长、帧范围）
//   - 实际在动的关节的目标角和权重随时间的曲线（按阶段 enable / move / hold / release 分段着色）
//   - 自碰撞检查：每帧手臂和身体其它部位的最小间隙曲线（红虚线 = 要求的最小间隙）、最危险的一处
//   - 发送之后：从 /api/actions/<编号>/sent 读发送记录里的实测关节角，在曲线上用同色虚线叠加（指令 vs 实测），并显示跟踪误差
//   - 逐帧表格：点一行，右边显示这一帧要发送的完整 LowCmd_（mode_pr、mode_machine、35 个 motor_cmd、reserve、crc）
// "确认发送" / "拒绝" / "中止" 分别调用 approve / reject / abort。
const $ = (s) => document.querySelector(s);
const STATUS = { pending: '待审核', sending: '发送中', done: '已完成', rejected: '已拒绝', aborted: '已中止', failed: '失败' };
const PHASE_COLOR = { enable: '#3a3f4b', move: '#1d2c4a', hold: '#1f3a33', release: '#3a2f1d' };
const LINE_COLORS = ['#4f8cff', '#37c5a3', '#e86bd1', '#9ccc65', '#ff8a65', '#4dd0e1', '#ffd54f', '#b39ddb'];
const deg = (r) => (r * 180) / Math.PI;
const f1 = (v) => (v >= 0 ? '+' : '') + v.toFixed(1);
const S = { status: null, tools: [], selected: null, plan: null, summary: null, selFrame: 0, lastSent: -1, moving: [],
            sent: null, sentKey: null };   // sent = 发送记录里的实测数据；sentKey = 读的是哪个计划的哪个状态

async function api(path, opts) {
  const res = await fetch(path, opts);
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.detail || `HTTP ${res.status}`);
  return body;
}
const post = (path, data) => api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data || {}) });
const badge = (st) => `<span class="badge s-${st}">${STATUS[st] || st}</span>`;
function msg(el, text, ok) { el.textContent = text; el.className = 'msg ' + (ok ? 'ok' : 'err'); }
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

// 参数值的显示：*_deg 带 °，*_s 带 s，字符串（如关节名）原样
function fmtParam(k, v) {
  if (typeof v === 'string') return v;
  if (typeof v !== 'number') return `${k}=${JSON.stringify(v)}`;
  if (k.endsWith('_deg')) return `${k.slice(0, -4)} ${f1(v)}°`;
  if (k.endsWith('_s')) return `${k.slice(0, -2)} ${v} s`;
  return `${k}=${v}`;
}
const fmtParams = (obj, skipTimes) => Object.entries(obj || {}).filter(([k]) => !(skipTimes && k.endsWith('_s'))).map(([k, v]) => fmtParam(k, v)).join('，');

// ---------------------------------------------------------------- 动作表单（按 /api/tools 的参数表生成）
const tool = () => S.tools.find((t) => t.name === $('#tool').value);

function renderToolForm() {
  const t = tool();
  if (!t) return;
  $('#tool-desc').textContent = (t.debug ? '【调试，不给 LLM】' : '') + t.description;
  $('#tool-form').innerHTML = t.params.map((p) => p.kind === 'choice' ? `
    <label class="f">${esc(p.name)}
      <select id="p-${esc(p.name)}">${p.choices.map((c) => `<option value="${esc(c)}" ${c === p.default ? 'selected' : ''}>${esc(c)}</option>`).join('')}</select>
      <small>${esc(p.hint || p.description)}<br><span class="lim" id="lim-${esc(p.name)}"></span></small>
    </label>` : `
    <label class="f">${esc(p.name)}
      <input type="number" id="p-${esc(p.name)}" step="${p.step}" min="${p.minimum}" max="${p.maximum}"
             value="${p.default ?? 0}" placeholder="${p.required ? '必填' : ''}">
      <small>${esc(p.hint || p.description)}<br><span class="lim" id="lim-${esc(p.name)}"></span></small>
    </label>`).join('');
  for (const p of t.params) $(`#p-${p.name}`).addEventListener(p.kind === 'choice' ? 'change' : 'input', renderRanges);
  renderRanges();
}

// 范围提示：clamp 的参数超出时提示会被截到哪；reject 的参数超出时提示会被拒绝；选项参数显示选中项的说明
function renderRanges() {
  const t = tool();
  if (!t) return;
  for (const p of t.params) {
    const el = $(`#p-${p.name}`), label = $(`#lim-${p.name}`);
    if (p.kind === 'choice') {
      label.textContent = p.choice_hints[p.choices.indexOf(el.value)] || '';
      label.className = 'lim';
      continue;
    }
    const v = parseFloat(el.value);
    const over = Number.isFinite(v) && (v < p.minimum || v > p.maximum);
    let text = `范围：${p.minimum} ~ ${p.maximum}${p.unit}` + (p.required ? '，必填' : `，默认 ${p.default}${p.unit}`);
    if (over) text += p.out_of_range === 'clamp' ? `；当前值超出，会被截到 ${Math.min(Math.max(v, p.minimum), p.maximum)}${p.unit}` : '；当前值超出，会被拒绝';
    label.textContent = text;
    label.className = 'lim' + (over ? ' over' : '');
  }
}

function renderToolSelect(keep) {
  $('#tool').innerHTML = S.tools.map((t) => `<option value="${esc(t.name)}">${esc(t.name)}${t.debug ? '（调试，不给 LLM）' : ''}</option>`).join('');
  if (keep && S.tools.some((t) => t.name === keep)) $('#tool').value = keep;
  $('#tool').onchange = renderToolForm;
  renderToolForm();
}

async function loadTools() {
  try {
    S.tools = (await api('/api/tools')).ui;
  } catch (e) {
    $('#tool-form').innerHTML = `<div class="err">读取动作列表失败：${esc(e.message)}</div>`;
    return;
  }
  renderToolSelect();
}

// 页面只在打开时读一次动作列表；robot_view 改过代码重启后，旧页面的表单可能多 / 少参数。
// 生成计划前重新读一次，参数表变了就刷新表单、提示再点一次（不直接用旧表单发，免得被后端拒绝或用错默认值）
async function toolsChanged() {
  let fresh;
  try {
    fresh = (await api('/api/tools')).ui;
  } catch (e) {
    return false;                               // 读不到就照常发，后端会给出原因
  }
  if (JSON.stringify(fresh) === JSON.stringify(S.tools)) return false;
  const keep = $('#tool').value;
  S.tools = fresh;
  renderToolSelect(keep);
  return true;
}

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
      <div>#${p.id} ${esc(p.action)} · ${esc(fmtParams(p.effective, true))} ${badge(p.status)}</div>
      <div class="muted mono">${p.created.slice(11)} · ${p.n_frames} 帧 · ${p.duration_s} s${p.min_clearance_cm != null ? ` · 间隙 ≥ ${p.min_clearance_cm} cm` : ''}${p.warnings.length ? ` · <span style="color:var(--warn)">${p.warnings.length} 条警告</span>` : ''}</div>
    </div>`).join('');
  document.querySelectorAll('#plans .row').forEach((el) => el.onclick = () => select(Number(el.dataset.id)));
}

// ---------------------------------------------------------------- 计划详情
async function select(id) {
  S.selected = id;
  S.lastSent = -1;
  S.sent = null;
  S.sentKey = null;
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

// 实际在动的关节：任何一帧的目标角和起始姿势差 > 1e-6 rad 的槽位（look = 头的两个关节）
function movingSlots(p) {
  return Object.keys(p.start_q).map(Number)
    .filter((s) => p.frames.some((f) => Math.abs(f.msg.motor_cmd[s].q - p.start_q[String(s)]) > 1e-6));
}

function renderDetail() {
  const p = S.plan, s = S.summary;
  const sq = p.start_q, tq = p.target_q;
  const mv = S.moving = movingSlots(p);
  const jn = (k) => p.joints[String(k)] || String(k);
  const nOther = Object.keys(sq).length - mv.length;
  const otherSame = (f) => Object.keys(sq).every((k) => mv.includes(Number(k)) || Math.abs(f.msg.motor_cmd[Number(k)].q - sq[k]) < 1e-6);
  const col = p.collision;                 // 自碰撞检查报告；null = 没做（离线脚本生成的计划）
  const rows = p.frames.map((f) => `
    <tr data-seq="${f.seq}"><td>${f.seq}</td><td>${f.t.toFixed(2)}</td><td class="l">${f.phase}</td><td>${f.msg.mode_pr}</td>
    ${mv.map((k) => `<td>${f1(deg(f.msg.motor_cmd[k].q))}</td>`).join('')}
    ${col ? `<td>${col.per_frame_cm[f.seq] >= 10 ? '≥ 10' : col.per_frame_cm[f.seq].toFixed(1)}</td>` : ''}
    <td class="l">${otherSame(f) ? '<span class="muted">= 起始</span>' : '<span class="err">有变化</span>'}</td></tr>`).join('');
  const segs = (p.segments || []).map((g, i) => `<div class="mono">${i + 1}. ${esc(g.label || '')} → ${esc(Object.entries(g.targets_deg).map(([k, v]) => `${k} ${f1(v)}°`).join('，'))}
      · move ${g.move_s} s · hold ${g.hold_s} s · 帧 ${g.frames[0]}–${g.frames[1]}</div>`).join('');
  $('#detail').innerHTML = `
    <h2>计划 #${p.id} · ${esc(p.action)} <span id="d-badge"></span></h2>
    <div class="kv">
      <div>请求参数</div><div class="mono">${esc(JSON.stringify(p.request))}</div>
      <div>实际生效</div><div class="mono">${esc(fmtParams(p.effective))}</div>
      ${segs ? `<div>动作段</div><div>${segs}</div>` : ''}
      ${mv.map((k) => `<div>${esc(jn(k))} ${k}</div><div class="mono">${f1(deg(sq[String(k)]))}° → ${f1(deg(tq[String(k)]))}°（最后一段终点）</div>`).join('')}
      <div>自碰撞检查</div><div>${col ? `<span class="mono">最小间隙 ${col.worst.clearance_cm} cm（${esc(col.worst.pair.join(' ↔ '))}，${esc(col.worst.where)}），要求 ≥ ${col.min_clearance_cm} cm</span>
        <div class="muted">起始姿态最小间隙 ${col.start_min_cm} cm · 查了 ${col.pairs_checked} 对部件 · ${esc(col.abort_paths_note)}${col.abort_paths_checked ? `（${col.abort_paths_checked} 条）` : ''}</div>` : '<span class="err">没做</span>'}</div>
      <div>跟踪误差</div><div id="d-track" class="mono muted">发送后显示（指令和实测差多少度）</div>
      <div>起始姿势来源</div><div>${p.start_pose_source || '—'}</div>
      <div>报文</div><div class="mono">${p.n_frames} 帧 · ${p.frame_hz} Hz · 共 ${p.duration_s} s · 每帧 13 个关节（其中 ${mv.length} 个在动）</div>
      <div>计划文件</div><div class="mono">${s.file}</div>
      <div>发送记录</div><div class="mono">${s.sent_file}<span class="muted">（发送后生成：每行一条实际发出的 LowCmd_）</span></div>
      <div>sha256</div><div class="mono">${s.sha256.slice(0, 16)}…（发送前会重新核对）</div>
    </div>
    ${p.warnings.length ? `<ul class="warnings">${p.warnings.map((w) => `<li>${esc(w)}</li>`).join('')}</ul>` : ''}
    <div class="actions">
      <button class="go" id="approve">确认无误，开始发送</button>
      <button id="reject">拒绝</button>
      <button class="danger" id="abort" title="不再发计划剩下的帧，改为 1 s 内把权重线性降到 0（平滑交还运控）">中止（1 s 平滑释放）</button>
      <progress id="prog" max="${p.n_frames}" value="0"></progress><span class="mono" id="prog-text"></span>
    </div>
    <div class="msg" id="d-msg"></div>
    <div class="legend">${mv.map((k, i) => `<span style="color:${LINE_COLORS[i % LINE_COLORS.length]}">━ ${esc(jn(k))} q（°）</span>`).join('')}
      <span style="color:#f5a524">┅ 权重 mode_pr/100（右轴 0–1）</span><span class="muted">│ 同色细虚线 = 实测（发送后才有）│ 白线 = 选中帧，蓝线 = 已发送到</span></div>
    <canvas id="chart"></canvas>
    ${col ? `<div class="legend" style="margin-top:6px"><span style="color:#ef5350">━ 手臂和身体其它部位的最小间隙（cm，10 cm 以上不细算）</span><span style="color:#ef5350">┅ 要求 ≥ ${col.min_clearance_cm} cm</span></div>
    <canvas id="chart2" style="height:90px"></canvas>` : ''}
    <div id="detail-grid" style="margin-top:10px">
      <div id="frames-wrap"><table>
        <thead><tr><th>seq</th><th>t (s)</th><th class="l">阶段</th><th>mode_pr</th>${mv.map((k) => `<th>${esc(jn(k))} q°</th>`).join('')}${col ? '<th>间隙 cm</th>' : ''}<th class="l">其余 ${nOther} 关节</th></tr></thead>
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
  // 发送结束（完成 / 中止 / 失败）后读一次实测数据
  const key = `${s.id}:${s.status}`;
  if (['done', 'aborted', 'failed'].includes(s.status) && S.sentKey !== key) {
    S.sentKey = key;
    loadSent(s.id);
  }
  if (s.sent !== S.lastSent) {           // 已发送的行变灰
    document.querySelectorAll('#frames tr').forEach((tr) => tr.classList.toggle('sent', Number(tr.dataset.seq) < s.sent));
    S.lastSent = s.sent;
    drawChart();
  }
}

async function loadSent(id) {
  try {
    const r = await api(`/api/actions/${id}/sent`);
    if (S.selected !== id) return;
    S.sent = r;
    const tr = r.tracking;
    $('#d-track').innerHTML = tr ? Object.entries(tr).map(([n, t]) =>
      `${esc(n)}：停稳后差 ${t.end_err_deg == null ? '—' : f1(t.end_err_deg) + '°'}，全程最大 ${t.max_err_deg == null ? '—' : t.max_err_deg + '°'}`).join('<br>')
      + '<div class="muted">停稳后 = 最后一个 hold 帧时指令 − 实测（正 = 还没转到）；全程最大含 move 阶段的延迟，偏大正常</div>'
      : (r.rows.length ? '发送记录里没有实测角度（旧版本发送的计划）' : '还没有发送记录');
    drawChart();
  } catch (e) {
    $('#d-track').textContent = '读取发送记录失败：' + e.message;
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
  const series = S.moving.map((k) => fr.map((f) => deg(f.msg.motor_cmd[k].q)));
  let lo = Math.min(0, ...series.flat()), hi = Math.max(0, ...series.flat());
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
  series.forEach((vals, i) => line(vals, Y, LINE_COLORS[i % LINE_COLORS.length]));
  // 实测（发送记录里的 measured_q，只画计划帧那部分）：同色细虚线
  if (S.sent && S.sent.rows.length) {
    const rows = S.sent.rows.filter((r) => r.source === 'plan' && r.measured_q);
    S.moving.forEach((k, i) => {
      ctx.strokeStyle = LINE_COLORS[i % LINE_COLORS.length]; ctx.lineWidth = 1.2; ctx.setLineDash([3, 3]);
      ctx.beginPath();
      rows.forEach((r, j) => { const x = X(r.seq), y = Y(deg(r.measured_q[String(k)])); j ? ctx.lineTo(x, y) : ctx.moveTo(x, y); });
      ctx.stroke(); ctx.setLineDash([]);
    });
  }
  const vline = (i, color) => { ctx.strokeStyle = color; ctx.lineWidth = 1; ctx.beginPath(); ctx.moveTo(X(i), pad.t); ctx.lineTo(X(i), H - pad.b); ctx.stroke(); };
  if (S.summary && S.summary.sent > 0) vline(Math.min(n - 1, S.summary.sent - 1), '#4f8cff');
  vline(S.selFrame, '#ffffff');
  drawClearance();
}
window.addEventListener('resize', drawChart);

// 自碰撞间隙曲线：每帧的最小间隙（cm），红虚线 = 要求的最小间隙
function drawClearance() {
  const cv = $('#chart2'), col = S.plan && S.plan.collision;
  if (!cv || !col) return;
  const dpr = window.devicePixelRatio || 1, W = cv.clientWidth, H = cv.clientHeight;
  cv.width = W * dpr; cv.height = H * dpr;
  const ctx = cv.getContext('2d');
  ctx.scale(dpr, dpr);
  const v = col.per_frame_cm, n = v.length, pad = { l: 40, r: 34, t: 8, b: 14 };
  const lo = Math.min(0, ...v), hi = Math.max(10, ...v);
  const X = (i) => pad.l + (W - pad.l - pad.r) * i / Math.max(1, n - 1);
  const Y = (c) => pad.t + (H - pad.t - pad.b) * (1 - (c - lo) / (hi - lo));
  ctx.fillStyle = '#8b93a7'; ctx.font = '11px sans-serif';
  [lo, col.min_clearance_cm, hi].forEach((c) => ctx.fillText(c.toFixed(0) + ' cm', 2, Y(c) + 4));
  ctx.strokeStyle = '#ef5350'; ctx.setLineDash([4, 3]); ctx.lineWidth = 1;
  ctx.beginPath(); ctx.moveTo(pad.l, Y(col.min_clearance_cm)); ctx.lineTo(W - pad.r, Y(col.min_clearance_cm)); ctx.stroke();
  ctx.setLineDash([]); ctx.lineWidth = 2;
  ctx.beginPath(); v.forEach((c, i) => (i ? ctx.lineTo(X(i), Y(c)) : ctx.moveTo(X(i), Y(c)))); ctx.stroke();
  ctx.strokeStyle = '#ffffff'; ctx.lineWidth = 1;
  ctx.beginPath(); ctx.moveTo(X(S.selFrame), pad.t); ctx.lineTo(X(S.selFrame), H - pad.b); ctx.stroke();
}

// ---------------------------------------------------------------- 顶部控件
$('#review').onchange = async (e) => { try { await post('/api/actions/review', { enabled: e.target.checked }); } catch (err) { alert(err.message); } poll(); };
$('#create').onclick = async () => {
  if (await toolsChanged()) {
    msg($('#create-msg'), '动作的参数表更新过（robot_view 重启过），表单已刷新，请检查参数后再点一次');
    return;
  }
  const t = tool();
  if (!t) return;
  const body = {};
  for (const p of t.params) {
    const v = $(`#p-${p.name}`).value;
    if (v !== '') body[p.name] = v;            // 空 = 用默认值（必填的空着会被后端拒绝）
  }
  try {
    const p = await post(`/api/tools/${encodeURIComponent(t.name)}`, body);
    msg($('#create-msg'), `已生成计划 #${p.id}（${STATUS[p.status]}）${p.warnings.length ? '，有警告，请看详情' : ''}`, true);
    await poll();
    await select(p.id);
  } catch (e) {
    msg($('#create-msg'), '生成失败：' + e.message);
    poll();
  }
};

loadTools();
poll();
setInterval(poll, 400);
