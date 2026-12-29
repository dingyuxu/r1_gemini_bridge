"""Run manually on Cloudtop to enable native IAP on the existing Beijing demo."""
import json
import shlex
import subprocess

ACCOUNT = 'admin@dingyuxu.altostrat.com'
PROJECT = 'beijing-demo'
NUMBER = '537418997418'
SERVICE = 'r1-beijing-summit'
REGION = 'asia-east2'
AGENT = f'serviceAccount:service-{NUMBER}@gcp-sa-iap.iam.gserviceaccount.com'
USER = f'user:{ACCOUNT}'
SCOPE = [f'--account={ACCOUNT}', f'--project={PROJECT}', '--quiet']
REGIONAL = [f'--region={REGION}', *SCOPE]
IAP = ['--resource-type=cloud-run', f'--service={SERVICE}', *REGIONAL]
INVOKER = 'roles/run.invoker'
ACCESS = 'roles/iap.httpsResourceAccessor'


def read(*args):
    return json.loads(subprocess.check_output(['gcloud', *args], text=True))


def service_info():
    result = read('run', 'services', 'describe', SERVICE, *REGIONAL,
                  '--format=json(metadata.name,metadata.namespace,metadata.annotations,status.conditions)')
    meta = result['metadata']
    if meta.get('name') != SERVICE or str(meta.get('namespace')) not in (NUMBER, PROJECT):
        raise SystemExit('服务或项目不匹配，停止。')
    if not any(c.get('type') == 'Ready' and str(c.get('status')).lower() == 'true'
               for c in result['status']['conditions']):
        raise SystemExit('Cloud Run 未 Ready，请检查服务状态。')
    annotations = meta.get('annotations', {})
    if str(annotations.get('run.googleapis.com/invoker-iam-disabled')).lower() == 'true':
        raise SystemExit('Cloud Run 调用身份检查已关闭，停止并请人工核对。')
    return str(annotations.get('run.googleapis.com/iap-enabled')).lower() == 'true'


def check_binding(policy, role, member):
    grants = [b for b in policy.get('bindings', []) if b['role'] == role]
    if not any(member in b.get('members', []) and not b.get('condition') for b in grants):
        raise SystemExit(f'未确认授权：{role} → {member}。请检查策略或稍后重试。')
    if any(m in ('allUsers', 'allAuthenticatedUsers') for b in grants for m in b.get('members', [])):
        raise SystemExit(f'检测到已有的广泛授权 {role}，请在控制台核对；脚本没有移除已有授权。')


def main():
    project = read('projects', 'describe', PROJECT, *SCOPE, '--format=json(projectId,projectNumber,lifecycleState)')
    if (project['projectId'], str(project['projectNumber']), project['lifecycleState']) != (PROJECT, NUMBER, 'ACTIVE'):
        raise SystemExit('项目 ID、编号或启用状态不匹配，停止。')
    already_enabled = service_info()
    changes = [
        ['gcloud', 'services', 'enable', 'iap.googleapis.com', 'cloudresourcemanager.googleapis.com', *SCOPE],
        ['gcloud', 'beta', 'services', 'identity', 'create', '--service=iap.googleapis.com', *SCOPE],
        ['gcloud', 'run', 'services', 'add-iam-policy-binding', SERVICE, *REGIONAL,
         f'--member={AGENT}', f'--role={INVOKER}', '--condition=None'],
    ]
    if not already_enabled:
        changes.append(['gcloud', 'run', 'services', 'update', SERVICE, *REGIONAL, '--iap'])
    changes.append(['gcloud', 'iap', 'web', 'add-iam-policy-binding', *IAP,
                    f'--member={USER}', f'--role={ACCESS}', '--condition=None'])
    print(f'目标：{PROJECT} ({NUMBER}) / {REGION} / {SERVICE}。启用 IAP 后请直接使用浏览器登录。')
    print('以下命令会启用 IAP 和 Cloud Resource Manager API、准备 IAP 服务身份并配置服务级权限，不会移除已有或继承的权限。')
    for command in changes:
        print(shlex.join(command))
    if input('确认执行请输入 IAP: ').strip() != 'IAP':
        raise SystemExit('已取消，未修改。')
    for command in changes:
        subprocess.run(command, check=True)
    if not service_info():
        raise SystemExit('尚未读到 IAP 已启用，请查看 Cloud Run 的 Security 页面。')
    check_binding(read('run', 'services', 'get-iam-policy', SERVICE, *REGIONAL,
                       '--format=json(bindings)'), INVOKER, AGENT)
    check_binding(read('iap', 'web', 'get-iam-policy', *IAP, '--format=json(bindings)'), ACCESS, USER)
    print(f'IAP 配置已核对，请使用 {ACCOUNT} 在浏览器中验证：')
    print(f'https://{SERVICE}-{NUMBER}.{REGION}.run.app/#sim')


if __name__ == '__main__':
    try:
        main()
    except subprocess.CalledProcessError as exc:
        raise SystemExit('命令失败，已停止，之前成功的步骤可能已生效。请保留上方错误：' + shlex.join(exc.cmd)) from None
