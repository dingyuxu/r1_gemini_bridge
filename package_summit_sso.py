#!/usr/bin/env python3
"""Build the private, managed-IAP source archive offline. Never deploy or edit IAM."""
import argparse
from pathlib import Path
import shutil
import tempfile
import zipfile

from deploy_summit import ROOT, stage


def build(output: Path):
    with tempfile.TemporaryDirectory(prefix='summit-hosted-') as tmp:
        bundle = Path(tmp)
        # Only the existing offline git-archive/allowlist staging function, not main().
        stage(bundle)
        for rel in ('robot_view/summit/hosted_sso.py', 'checks/check_summit_hosted_sso.py'):
            src = ROOT / rel
            if not src.is_file() or src.resolve() != src:
                raise ValueError(f'Invalid input: {rel}')
            shutil.copyfile(src, bundle / rel)

        def replace(path, old, new):
            text = path.read_text()
            if text.count(old) != 1:
                raise ValueError(f'Unexpected packaging input: {path.name}')
            path.write_text(text.replace(old, new))

        # Require hosted mode in this image, including on an incomplete deployment.
        # The default Beijing deployment and original local developer app are unchanged.
        replace(bundle / 'robot_view/summit/__main__.py', 'uvicorn.run(create_app(),',
                'uvicorn.run(create_app(hosted=True),')
        # Never display the personal booth's sign-in instructions to viewers.
        # The managed audience is authorized once at the dedicated IAP backend.
        replace(bundle / 'robot_view/summit/static/index.html',
                '云端展台 · 仅仿真，不控制真机。',
                'Google 内部演示 · 使用 @google.com 工作账号登录，仅仿真，不控制真机。')
        docker = bundle / 'Dockerfile'
        replace(docker, "'google-genai>=1.30.0'", "'google-genai>=1.30.0' 'google-auth[requests]>=2.63.7,<3' 'cryptography>=43'")
        replace(docker, ' && python smoke.py', ' checks.check_summit_hosted_sso && python smoke.py')
        # The archive is a build context, not an export of the worktree or local environment.
        with zipfile.ZipFile(output, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(bundle.rglob('*')):
                if path.is_symlink() or path.name.startswith('.env') or path.suffix in ('.key', '.pem', '.p12'):
                    raise ValueError(f'Unexpected build input: {path.name}')
                if path.is_file():
                    archive.write(path, path.relative_to(bundle))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='Path to a new .zip file outside the source tree')
    destination = parser.parse_args().output.resolve()
    if destination.suffix != '.zip' or ROOT in destination.parents:
        parser.error('Choose a new .zip outside the source tree')
    build(destination)
    print('Created managed IAP build context (no cloud changes):', destination)
