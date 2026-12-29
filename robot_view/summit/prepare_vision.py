"""Build-time only: self-host the pinned MediaPipe worker runtime, not a CDN script."""
import base64
import gzip
import hashlib
import io
from pathlib import Path
import shutil
import tarfile
from urllib.request import urlopen

VERSION = '1.5.0'
URL = f'https://registry.npmjs.org/@mediapipe/tasks-vision/-/tasks-vision-{VERSION}.tgz'
INTEGRITY = 'xO/MMBsBGxJAdFMWOh4B95tPC4sP1p7qIYL3M3Is69r/h7/Vc0dfYAj4+MQRXQDG8TwwPzflgldiH/2FGrX6EQ=='
DIRECTORY = f'vision-{VERSION}'
WEB = Path(__file__).parent / 'static' / DIRECTORY
ASSETS = {'vision_bundle.mjs': 'text/javascript', 'vision_wasm_module_internal.js': 'text/javascript',
          'vision_wasm_module_internal.wasm': 'application/wasm', 'hand_landmarker.task': 'application/octet-stream'}


def install(data: bytes, model: Path, destination: Path) -> None:
    if hashlib.sha512(data).digest() != base64.b64decode(INTEGRITY):
        raise ValueError('MediaPipe package integrity check failed')
    destination.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as package:
        for name in ('LICENSE', 'NOTICE', 'vision_bundle.mjs', 'wasm/vision_wasm_module_internal.js',
                     'wasm/vision_wasm_module_internal.wasm'):
            with package.extractfile('package/' + name) as source:
                (destination / Path(name).name).write_bytes(source.read())
    shutil.copyfile(model, destination / 'hand_landmarker.task')
    for name in ASSETS:
        compressed = gzip.compress((destination / name).read_bytes(), compresslevel=6, mtime=0)
        (destination / (name + '.gz')).write_bytes(compressed)


if __name__ == '__main__':
    from ingestion.gesture.recognizer import config, ensure_model
    ensure_model()
    with urlopen(URL, timeout=60) as response:
        install(response.read(32 * 1024 * 1024), config.MODEL_PATH, WEB)
