import { $, jpeg, openCamera, toast } from './common.js';

const photo = $('#desk'), original = photo.src, modal = $('#sourceDialog'), video = $('#finder');
let camera, currentPoint, saved = [], draft = [], custom = false, upload = 0;

export function setOriginal() {
  if (custom) URL.revokeObjectURL(photo.src);
  photo.src = original;
  custom = false; saved = [];
}
export function setPhoto(blob, items) {
  if (blob) {
    setOriginal();
    photo.src = URL.createObjectURL(blob);
    custom = true;
  }
  saved = items;
}
export function showPoint(step) {
  currentPoint = step;
  const pin = $('#point');
  pin.hidden = !step?.point || custom;
  if (pin.hidden) return;
  const [y,x] = step.point;
  pin.style.left = `${x/10}%`;
  pin.style.top = `${y/10}%`;
  $('#point b').textContent = step.target;
}
function draw() {
  $('#marks').replaceChildren();
  for (const {box:[t,l,b,r], label} of draft) {
    const mark = document.createElement('span');
    mark.textContent = label;
    mark.style.left = `${(l+r)/20}%`;
    mark.style.top = `${(t+b)/20}%`;
    $('#marks').append(mark);
  }
  $('#markHint').textContent = `点图放置 · ${draft.length}/8`;
  $('#undo').disabled = !draft.length;
}
function open(capture) {
  $('#sourceTitle').textContent = capture ? '拍摄桌面' : custom ? '标注桌面物品' : '示例原图';
  $('#still').hidden = capture;
  $('#shutter').hidden = video.hidden = !capture;
  $('#annotate').hidden = capture || !custom;
  draft = saved.slice(); draw(); showPoint(currentPoint);
  modal.showModal();
}

export function setupSource({pause, loadCustom, arrange}) {
  $('#closeSource').onclick = () => modal.close();
  modal.onclose = () => { camera?.abort(); camera = null; };
  $('#snap').onclick = async () => {
    pause(); open(true);
    camera = new AbortController();
    const {signal} = camera;
    try { await openCamera(video,signal); }
    catch {
      if (!signal.aborted) { modal.close(); toast('请允许浏览器使用摄像头，或上传照片'); }
    }
  };
  $('#takePhoto').onclick = async () => {
    const shot = camera;
    try {
      const blob = await jpeg(video);
      if (!shot || shot.signal.aborted) return;
      modal.close(); await loadCustom(blob);
    } catch { toast('请等待摄像头就绪后拍摄'); }
  };
  $('#upload').onclick = () => { pause(); $('#file').click(); };
  $('#file').onchange = async e => {
    const file = e.target.files[0]; e.target.value='';
    if (!file) return;
    if (!['image/jpeg','image/png','image/webp'].includes(file.type) || file.size > 20*1024*1024) return toast('请选择 20 MB 内的 JPEG、PNG 或 WebP 图片');
    const img = new Image(), id = ++upload;
    img.src = URL.createObjectURL(file);
    try {
      await img.decode();
      const blob = await jpeg(img);
      if (id === upload && !$('#plan').hidden) await loadCustom(blob);
    } catch { toast('图片解析失败，请换一张图片'); }
    finally { URL.revokeObjectURL(img.src); }
  };
  $('#showSource').onclick = () => { pause(); open(false); };
  photo.onclick = e => {
    if (!custom || draft.length >= 8) return;
    const rect = photo.getBoundingClientRect(), select = $('#kind');
    const x = Math.round(1000*(e.clientX-rect.left)/rect.width);
    const y = Math.round(1000*(e.clientY-rect.top)/rect.height);
    const box = [Math.max(0,y-60),Math.max(0,x-60),Math.min(1000,y+60),Math.min(1000,x+60)];
    draft.push({kind:select.value, label:select.selectedOptions[0].text, box}); draw();
  };
  $('#undo').onclick = () => { draft.pop(); draw(); };
  $('#applyScene').onclick = async () => {
    $('#applyScene').disabled = true;
    try {
      await arrange(draft);
      saved = draft.slice();
      modal.close();
    } catch (e) { $('#markHint').textContent = e.message; }
    finally { $('#applyScene').disabled = false; }
  };
}
