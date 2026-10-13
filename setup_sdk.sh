#!/usr/bin/env bash
# 拉取 unitree_sdk2_python 子模块并打上 R1 所需补丁，然后以可编辑模式装进 .venv
set -euo pipefail
cd "$(dirname "$0")"
git submodule update --init --recursive
PATCH=patches/unitree_sdk2_python_r1_binary_byte.patch
if (cd unitree_sdk2_python && git apply --check "../$PATCH" 2>/dev/null); then
  (cd unitree_sdk2_python && git apply "../$PATCH")
  echo "✅ 已应用补丁 $PATCH"
else
  echo "ℹ️  补丁已应用或无需应用，跳过"
fi
if [ -x .venv/bin/pip ]; then
  .venv/bin/pip install -e ./unitree_sdk2_python
fi
