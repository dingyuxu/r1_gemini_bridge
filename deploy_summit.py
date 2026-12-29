#!/usr/bin/env python3
"""Manually deploy the existing IAP-protected Beijing booth; never log in or grant roles."""
import argparse
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parent
REV = '8bffa2bf1eb6d42adb6b34e661d82c6269fe5072'
NUMBER = '537418997418'
NAME = 'beijing-demo'
REGION = 'asia-east2'
SERVICE = 'r1-beijing-summit'
ACCOUNT = 'admin@dingyuxu.altostrat.com'
RUNTIME = 'r1-summit@beijing-demo.iam.gserviceaccount.com'
FILES = '''assets/r1 gemini_client.py er2_live_client.py ingestion/__init__.py ingestion/gesture
robot_view/__init__.py robot_view/config.py robot_view/model.py robot_view/pose.py robot_view/scene_export.py
robot_view/execution/__init__.py robot_view/execution/config.py robot_view/motion robot_view/sim robot_view/tools
robot_view/static/vendor robot_view/static/revo2_hand.js robot_view/summit
checks/__init__.py checks/check_summit_tabletop.py checks/check_summit_environment.py'''.split()

# Only these reviewed worktree paths override the pinned base, including new files
# that are not committed yet. Never include the whole directory, .env or keys.
OVERLAY = [
    'robot_view/summit/' + name for name in '''activities.py desk_game.py desk_tasks.py scoreboard.py dialogue.py live.py local_context.py models.py er2.py sim_api.py simulation.py server.py prepare_vision.py
    static/hand-worker.js static/hand-input.js static/model-list.js static/common.js
    static/game.css static/game.js static/rhythm.js static/scoreboard.js static/round-log.js static/index.html static/live.js static/local-context.js static/main.js static/planner.css
    static/pickup.js static/desk-task.js static/planner.js static/simulation.css static/simulation.js static/style.css static/table.js static/talk.js static/world.js'''.split()
] + ['checks/check_summit_hand.py', 'checks/check_summit_conversation.py', 'checks/check_summit_startup.py',
     'checks/check_summit_streams.py', 'checks/check_summit_search.py', 'checks/check_summit_desk.py', 'checks/check_summit_audio.py',
     'checks/check_summit_tasks.py', 'checks/check_summit_scoreboard.py']

SMOKE = '''from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from robot_view.summit.server import create_app
from ingestion.gesture import GestureRecognizer
from pathlib import Path

# Cache the hand model in the image and exercise inference without camera access.
recognizer = GestureRecognizer()
try:
    recognizer.recognize(Path('robot_view/summit/static/art/desk.jpg').read_bytes())
finally:
    recognizer.close()

host = 'r1-beijing-summit-123.asia-east2.run.app'
with TestClient(create_app(), base_url=f"https://{host}") as c:
    for url in ("/", "/api/status", "/api/sim/scene", "/vendor/three.module.js", "/revo2_hand.js"):
        assert c.get(url).status_code == 200, url
    index = c.get('/')
    assert index.headers['cache-control'] == 'no-store' and '__UI_PATH__' not in index.text
    prefix = index.text.split('rel="modulepreload" href="')[1].split('/main.js"')[0]
    assert prefix.startswith('/ui/')
    assert 'id="cloudNotice" popover="auto"' in index.text and 'popovertarget="cloudNotice"' in index.text
    assert 'showModal()' not in index.text and 'showPopover()' not in index.text
    for source in Path('robot_view/summit/static').glob('*.js'):
        module = c.get(f'{prefix}/{source.name}')
        assert module.status_code == 200 and 'javascript' in module.headers['content-type'], source.name
    config = c.get('/api/status').json()
    assert config['browser_hand']
    assert [m['key'] for m in config['streams']] == ['live1', 'live38', 'er2']
    assert 'id="worldView"' not in index.text and 'id="gameModel"' not in index.text
    assert c.get('/api/sim/hand').status_code == 200
    for path in ('hand-worker.js', 'hand-input.js', 'vision-1.5.0/vision_bundle.mjs',
                 'vision-1.5.0/vision_wasm_module_internal.wasm', 'vision-1.5.0/hand_landmarker.task'):
        assert c.get('/' + path).status_code == 200, path
    assert c.get("/", headers={"host":"untrusted.example"}).status_code == 400
    for origin in ("https://r1-beijing-summit-123.asia-east2.run.app", "http://localhost:8011"):
        with c.websocket_connect(f"wss://{host}/ws/sim", headers={"origin": origin}) as ws:
            assert ws.receive().get("type") == "websocket.send"
    try:
        with c.websocket_connect(f"wss://{host}/ws/sim", headers={"origin":"https://untrusted.example"}):
            raise AssertionError("Unexpected cross-origin connection")
    except WebSocketDisconnect as exc:
        assert exc.code == 1008
'''


def stage(dest):
    # The base commit includes static assets and the original R1 model.
    data = subprocess.check_output(['git', 'archive', '--format=tar', REV, *FILES], cwd=ROOT)
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(dest, filter='data')
    for rel in [*OVERLAY, 'Dockerfile.summit']:
        src = ROOT / rel
        if not src.is_file() or src.resolve() != src:
            raise SystemExit(f'打包文件缺失或为链接: {rel}')
        shutil.copyfile(src, dest / ('Dockerfile' if rel == 'Dockerfile.summit' else rel))
    (dest / 'smoke.py').write_text(SMOKE)
    summit = dest / 'robot_view/summit'

    def edit(path, old, new):
        file = summit / path
        text = file.read_text()
        if text.count(old) != 1:
            raise SystemExit(f'无法确认部署适配位置: {file}')
        file.write_text(text.replace(old, new))

    edit('__main__.py', 'host="127.0.0.1", port=8011', 'host="0.0.0.0", port=int(os.environ["PORT"])')
    edit('server.py', 'allowed_hosts=["localhost", "127.0.0.1"]',
         'allowed_hosts=["*.run.app", "localhost", "127.0.0.1"]')
    # The authenticated gcloud proxy forwards the upstream Host but the browser's local Origin.
    edit('sim_api.py', '''if ws.headers.get("origin") != f"http://{ws.headers.get('host')}":''',
         '''if ws.headers.get("origin") not in {f"https://{ws.headers.get('host')}",
                                        "http://localhost:8011", "http://127.0.0.1:8011"}:''')
    edit('static/world.js', '`ws://${location.host}/ws/sim`',
         "`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws/sim`")
    edit('static/index.html', '本地仿真动作', '云端仿真动作')
    edit('static/index.html', '仅控制本地仿真', '仅控制云端仿真')
    edit('static/index.html', '<!-- cloud-notice -->', '''<button id="noticeToggle" popovertarget="cloudNotice">数据说明</button>
  <aside id="cloudNotice" popover="auto" aria-label="云端演示说明">
    <p>云端展台 · 仅仿真，不控制真机。多位观众共享同一仿真场景。</p>
    <p>使用语音、摄像头或图片功能时，音频、图像和输入可能发送到 Cloud Run 和 Vertex AI。<br>挥拳追踪在本机运行。战绩仅汇总匿名玩家和对局。手势录像仅在同意后保存在本机（可另选实拍手部区域），最长 24 小时，不含声音。请先取得参与者同意，勿上传敏感信息。</p>
    <p>实时问答可能使用 Google 搜索。默认查北京；可手动选城市、授权一次大致定位或关闭位置。所选地点可能发给模型及搜索服务。</p>
    <button popovertarget="cloudNotice" popovertargetaction="hide">关闭</button>
  </aside>''')


def query(*args):
    return subprocess.check_output(['gcloud', *args, '--quiet'], stdin=subprocess.DEVNULL, text=True).strip()


def project_roles(policy, email):
    return sorted(b['role'] for b in (policy or {}).get('bindings', [])
                  if f'serviceAccount:{email}' in b.get('members', []))


def show_failed_build(regional, since):
    """Best effort: print the end of the Cloud Build log created by this attempt."""
    try:
        row = query('builds', 'list', *regional, '--limit=1', '--sort-by=~createTime',
                    '--format=value(id,status,createTime)').split()
        if len(row) == 3 and row[1] != 'SUCCESS' and row[2][:19] >= since:
            log = subprocess.run(['gcloud', 'builds', 'log', row[0], *regional, '--quiet'],
                                 stdin=subprocess.DEVNULL, capture_output=True, text=True).stdout
            print(f'--- Cloud Build {row[0]} ({row[1]}) 日志末尾 ---')
            print('\n'.join(log.splitlines()[-80:]))
    except Exception as exc:  # Diagnostics only; never mask the deploy error printed above.
        print('未能读取 Cloud Build 日志:', type(exc).__name__)


def describe_service(regional):
    service = json.loads(query('run', 'services', 'describe', SERVICE, *regional,
                               '--format=json(metadata.name,metadata.annotations,status)'))
    meta = service.get('metadata') or {}
    annotations = meta.get('annotations') or {}
    if meta.get('name') != SERVICE or annotations.get('serving.knative.dev/creator') != ACCOUNT:
        raise SystemExit('服务名或创建账号不匹配，停止。')
    if str(annotations.get('run.googleapis.com/iap-enabled')).lower() != 'true':
        raise SystemExit('未确认 IAP 已启用，请检查服务安全设置。')
    return service['status']


def live1_settings():
    """Only pass an explicit region or a pinned Secret Manager reference, never a key."""
    location = os.getenv('SUMMIT_LIVE1_LOCATION', '').strip()
    secret = os.getenv('SUMMIT_LIVE1_SECRET', '').strip()
    if location and secret:
        raise SystemExit('Live 1 请只指定 Vertex 区域或 Secret Manager 引用之一。')
    if secret:
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,255}:[1-9][0-9]{0,17}', secret):
            raise SystemExit('SUMMIT_LIVE1_SECRET 需为本项目的密钥名称:数字版本，不要传密钥原文。')
        # An existing explicit Vertex override would otherwise mask this binding.
        return ',SUMMIT_LIVE1_LOCATION=', [f'--update-secrets=SUMMIT_LIVE1_API_KEY={secret}']
    if location:
        if location not in {'global', 'us-central1', 'us', 'eu', 'asia-south1'}:
            raise SystemExit('Live 1 区域不在服务端允许列表中，停止。')
        return f',SUMMIT_LIVE1_LOCATION={location}', []
    # Keep existing per-model settings, including bindings maintained in Cloud Run.
    return '', []


def main():
    # Running this command explicitly selects this one deployment. No stdin or account menu.
    parser = argparse.ArgumentParser(description=f'发布到 {NAME} / {REGION} / {SERVICE}，可能产生费用。',
                                     allow_abbrev=False)
    parser.add_argument('--check', action='store_true', help='仅检查目标和打包，不上传、不部署')
    args = parser.parse_args()
    live1_env, live1_flags = live1_settings()
    account = query('auth', 'list', '--filter=status:ACTIVE', '--format=value(account)')
    if account != ACCOUNT:
        raise SystemExit(f'当前 gcloud 账号不是 {ACCOUNT}，已停止，不会切换账号。')
    project = NAME
    scope = [f'--account={ACCOUNT}', f'--project={project}']
    info = json.loads(query('projects', 'describe', project, *scope,
                            '--format=json(projectId,projectNumber,lifecycleState)'))
    number = str(info.get('projectNumber'))
    if info.get('projectId') != NAME or number != NUMBER or info.get('lifecycleState') != 'ACTIVE':
        raise SystemExit('项目 ID、编号或启用状态不匹配，停止。')
    print(f'目标: {project} (项目编号 {number}) / {REGION} / {SERVICE}')
    enabled = query('services', 'list', '--enabled', *scope, '--format=value(config.name)').splitlines()
    missing = {f'{s}.googleapis.com' for s in ('run', 'cloudbuild', 'artifactregistry', 'aiplatform', 'iam')} - set(enabled)
    if missing:
        raise SystemExit(f'缺少 API，请先人工确认是否启用: {sorted(missing)}')
    regions = json.loads(query('run', 'regions', 'list', *scope, '--format=json(locationId,name)'))
    if not any(REGION in (r.get('locationId'), r.get('name', '').split('/')[-1]) for r in regions):
        raise SystemExit(f'未确认区域 {REGION}，请核对 Cloud Run 可用区域。')
    regional = [*scope, f'--region={REGION}']
    describe_service(regional)
    runtime = RUNTIME
    identity = json.loads(query('iam', 'service-accounts', 'describe', runtime, *scope,
                                '--format=json(email,disabled)'))
    if identity.get('email') != runtime or identity.get('disabled', False):
        raise SystemExit(f'运行服务账号不匹配或已停用：{runtime}')
    print(f'发布账号：{ACCOUNT}，运行账号：{runtime}')
    # Advisory only: project-level bindings do not show roles inherited from a folder or the organization.
    builder = f'{number}-compute@developer.gserviceaccount.com'  # Cloud Build's default identity in this project.
    try:
        policy = json.loads(query('projects', 'get-iam-policy', project, *scope, '--format=json(bindings)'))
        for email, role, effect in ((builder, 'roles/run.builder', '构建无法读取上传的源码'),
                                    (runtime, 'roles/aiplatform.user', '模型调用可能被拒绝')):
            roles = project_roles(policy, email)
            if role not in roles:
                print(f'  注意: 未找到 {role}，{effect}；如已通过其他方式授权可忽略。')
    except (subprocess.CalledProcessError, ValueError) as exc:
        print('未能读取项目 IAM 策略，跳过授权提示:', type(exc).__name__)
    with tempfile.TemporaryDirectory(prefix='r1-summit-') as folder:
        stage(Path(folder))
        env = f'GEMINI_BACKEND=vertex,GOOGLE_CLOUD_PROJECT={project},GOOGLE_CLOUD_LOCATION=global{live1_env}'
        bucket = os.getenv('SUMMIT_STATS_BUCKET', '').strip()
        if bucket:
            if not re.fullmatch(r'[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]', bucket):
                raise SystemExit('SUMMIT_STATS_BUCKET 必须是专用私有存储桶名称，不含路径或 gs://。')
            env += f',SUMMIT_STATS_BUCKET={bucket}'
            print('全局战绩存储桶：', bucket, '（仅存匿名对局，不存视频；不创建存储桶或修改 IAM）')
        else:
            print('保留现有战绩存储设置；若未配置共享存储，战绩仅在当前实例内汇总。')
        command = ['gcloud', 'run', 'deploy', SERVICE, *regional, f'--source={folder}',
                   f'--service-account={runtime}', '--invoker-iam-check', '--no-allow-unauthenticated',
                   '--port=8080', '--cpu=2', '--memory=4Gi', '--min=0', '--max=1', '--concurrency=40',
                   '--timeout=3600s', '--deploy-health-check',
                   f'--update-env-vars={env}', *live1_flags,
                   '--quiet']
        if args.check:
            print('预检和打包通过，未上传、未部署。')
            return
        print(f'正在发布 {REV[:7]} + {len(OVERLAY)} 个本地文件，可能产生构建和运行费用。', flush=True)
        since = (datetime.now(timezone.utc) - timedelta(minutes=1)).strftime('%Y-%m-%dT%H:%M:%S')
        if subprocess.run(command, stdin=subprocess.DEVNULL).returncode:
            show_failed_build(regional, since)
            raise SystemExit('部署未完成，原因见上方输出。')
    status = describe_service(regional)
    revision = status.get('latestReadyRevisionName')
    if not revision or revision != status.get('latestCreatedRevisionName') or not any(
            c['type'] == 'Ready' and c['status'] == 'True' for c in status['conditions']):
        raise SystemExit('最新修订版本未就绪，请检查 Cloud Run 服务状态。')
    traffic = sum(int(row.get('percent', 0)) for row in status.get('traffic', [])
                  if row.get('revisionName') == revision)
    print(f'Ready: {revision} · 流量 {traffic}% · IAP 已启用')
    print(f'https://{SERVICE}-{NUMBER}.{REGION}.run.app/#sim')


if __name__ == '__main__':
    try:
        main()
    except subprocess.CalledProcessError as exc:
        raise SystemExit('检查失败，已停止。请查看上方错误：' + shlex.join(exc.cmd)) from None
