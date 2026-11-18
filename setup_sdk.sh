#!/usr/bin/env bash
# 拉取 unitree_sdk2_python 子模块（官方原版），以可编辑模式装进 .venv（Python 3.10 + cyclonedds==0.10.2）
#
# 以前这里会打 patches/unitree_sdk2_python_r1_binary_byte.patch（Request_/Response_.binary: uint8 → byte），
# 那是配合 cyclonedds 11 用的；0.10.2 没有 types.byte，打了补丁 SDK 会直接 import 失败。
# 现在固定用 0.10.2，所以不再打补丁；如果子模块里还留着这个补丁，这里会把它撤掉，恢复官方原版。
set -euo pipefail
cd "$(dirname "$0")"
git submodule update --init --recursive
PATCH=patches/unitree_sdk2_python_r1_binary_byte.patch
if (cd unitree_sdk2_python && git apply --reverse --check "../$PATCH" 2>/dev/null); then
  (cd unitree_sdk2_python && git apply --reverse "../$PATCH")
  echo "ℹ️  已撤掉旧补丁 $PATCH（只适用于 cyclonedds 11），SDK 恢复官方原版"
fi
if [ -x .venv/bin/pip ]; then
  .venv/bin/pip install --no-deps -e ./unitree_sdk2_python
fi
