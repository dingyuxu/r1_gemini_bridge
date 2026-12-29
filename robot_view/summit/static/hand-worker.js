// Off the render thread. Uses the same 21 landmarks and thresholds as ingestion/gesture.
import { FilesetResolver, HandLandmarker } from '/vision-1.5.0/vision_bundle.mjs';

const base = new URL('/vision-1.5.0', import.meta.url).href;
// Start fetching the model and WASM in parallel; both are served from the booth origin.
const model = await fetch(`${base}/hand_landmarker.task`);
if (!model.ok) throw new Error('手势模型加载失败');
const hand = await HandLandmarker.createFromOptions(await FilesetResolver.forVisionTasks(base, true), {
  baseOptions: {modelAssetBuffer:model.body.getReader(), delegate:'CPU'},
  // VIDEO reuses the tracked hand region instead of detecting the palm from scratch on every frame.
  runningMode:'VIDEO', numHands:1, minTrackingConfidence:.5,
});

function classify(points, width, height) {
  if (!points?.length) return {move:null,looseFist:false};
  const wrist = points[0];
  const distance = ({x,y,z}) => Math.hypot(x-wrist.x, (y-wrist.y)*height/width, z-wrist.z);
  const reach = [6,10,14,18].map(i => distance(points[i+2])/Math.max(1e-6,distance(points[i])));
  const fingers = reach.map(ratio => Number(ratio > 1.05)).join('');
  const move = ({'0000':'rock', '1100':'scissors', '1111':'paper'})[fingers] ?? null;
  // A relaxed knuckle may briefly protrude during the windup. It can drive
  // motion but must never turn into a vote for rock at release.
  const looseFist = !move && reach.filter(ratio => ratio <= 1.05).length === 3 && Math.max(...reach) < 1.24;
  return {move,looseFist};
}

// Compile kernels on an empty frame, never a camera image, before advertising readiness.
const size = 416;
const canvas = new OffscreenCanvas(size,size);
const ctx = canvas.getContext('2d', {willReadFrequently:true});
let timestamp = 0, tracked = false;
hand.detectForVideo(ctx.getImageData(0,0,size,size), timestamp);
self.onmessage = ({data:{id,bitmap,center}}) => {
  try {
    // Optional square crop for single-photo callers; motion tracking uses the full frame.
    const srcWidth = bitmap.displayWidth ?? bitmap.width, srcHeight = bitmap.displayHeight ?? bitmap.height;
    const side = Math.min(srcWidth,srcHeight);
    const w = center ? side : srcWidth, h = center ? side : srcHeight;
    const scale = size / Math.max(w,h);
    const width = Math.round(w*scale), height = Math.round(h*scale);
    const left = (srcWidth-w)/2, top = (srcHeight-h)/2;
    ctx.drawImage(bitmap,left,top,w,h,0,0,width,height);
    timestamp = Math.max(timestamp+1, Math.floor(performance.now()));
    const image = ctx.getImageData(0,0,width,height);
    let [landmarks] = hand.detectForVideo(image, timestamp).landmarks;
    // A fast swing can leave the tracked region between frames. Give the palm
    // detector one chance to reacquire immediately, without casting two votes.
    if (tracked && !landmarks) [landmarks] = hand.detectForVideo(image, ++timestamp).landmarks;
    tracked = !!landmarks;
    // Classify in crop space, but report positions in the original, unmirrored video.
    const points = landmarks?.map(({x,y}) => [
      (left+x*w)/srcWidth, (top+y*h)/srcHeight,
    ]) ?? null;
    self.postMessage({id, ...classify(landmarks, width, height), points});
  } catch {
    self.postMessage({id, failed:true});
  } finally {
    bitmap.close();
    ctx.clearRect(0,0,size,size);
  }
};
self.postMessage({ready:true});
