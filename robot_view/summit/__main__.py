"""在仓库根目录运行 .venv/bin/python -m robot_view.summit。"""
import os
from pathlib import Path

import uvicorn
from dotenv import load_dotenv

from .server import create_app


if __name__ == "__main__":
    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    # 只影响展台进程，绝不把原来 DEVICE=r1 的选择带到相机几何或动作路径。
    os.environ["DEVICE"] = "mac"
    uvicorn.run(create_app(), host="127.0.0.1", port=8011, access_log=False)
