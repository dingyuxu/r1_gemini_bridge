// One worker for the page, one frame at a time. Never upload a frame here.
let worker, ready = false, pending, next = 0, nativeVideo = true;
export const available = () => ready;
export const loading = () => !!worker && !ready;

function disable() {
  ready = false;
  worker?.terminate();
  worker = null;
  pending?.finish(undefined);
}

export function warmUp() {
  if (worker || !globalThis.Worker || !globalThis.OffscreenCanvas || !globalThis.createImageBitmap) return;
  try {
    worker = new Worker(new URL('./hand-worker.js?v=video5', import.meta.url), {type:'module'});
    worker.onerror = disable;
    worker.onmessage = ({data}) => {
      if (data.ready) ready = true;
      else if (pending && data.id === pending.id) {
        // Some browsers expose WebCodecs but cannot draw a video frame in workers.
        if (data.failed && pending.native) {
          nativeVideo = false;
          pending.finish(undefined);
        } else if (data.failed || !('points' in data)) disable();
        else pending.finish({move:data.move, points:data.points, looseFist:data.looseFist === true});
      }
    };
  } catch { disable(); }
}

// null means no recognized gesture in this frame, undefined means unavailable.
export async function detect(source, signal, center = false) {
  return (await observe(source, signal, center))?.move;
}

export async function observe(source, signal, center = false) {
  if (!ready || pending || signal.aborted) return;
  return new Promise(resolve => {
    const id = ++next;
    // Bound bitmap creation too: abort immediately, discarding any late frame.
    const timeout = setTimeout(stop, 1350);
    function stop() { finish(undefined); }
    function finish(result) {
      if (id !== pending?.id) return;
      clearTimeout(timeout);
      signal.removeEventListener('abort', stop);
      pending = null;
      resolve(result);
    }
    pending = {id, finish};
    signal.addEventListener('abort', stop, {once:true});
    async function capture() {
      // Transfer a reference to the decoded frame without first copying the
      // full camera image on the UI thread. Older browsers use ImageBitmap.
      let bitmap;
      if (nativeVideo && globalThis.VideoFrame && source.srcObject) {
        try {
          bitmap = new VideoFrame(source);
          pending.native = true;
          worker.postMessage({id, bitmap, center}, [bitmap]);
          return;
        } catch {
          bitmap?.close();
          nativeVideo = pending.native = false;
        }
      }
      try { bitmap = await createImageBitmap(source); } catch { return stop(); }
      if (id !== pending?.id) { bitmap.close(); return; }
      try { worker.postMessage({id, bitmap, center}, [bitmap]); }
      catch { bitmap.close(); disable(); }
    }
    capture();
  });
}
