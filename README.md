# R1 × Gemini Robotics‑ER 2 流式语音控制桥

对着麦克风说话 → Gemini ER 2 (Live API) 听懂 + 看摄像头 → 调用工具 → 宇树 R1 执行。

## 1. 安装

```bash
cd r1_gemini_bridge
python3.12 -m venv .venv          # 需要 Python >= 3.10
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

### 选择 Gemini 后端（二选一）

| | Vertex AI（默认，公司内网可用） | Gemini Developer API |
|---|---|---|
| `.env` | `GEMINI_BACKEND=vertex`<br>`GOOGLE_CLOUD_PROJECT=<项目>`<br>`GOOGLE_CLOUD_LOCATION=global` | `GEMINI_BACKEND=apikey`<br>`GEMINI_API_KEY=<key>` |
| 登录 | `gcloud auth application-default login` | 无 |
| 可用模型 | `gemini-live-2.5-flash` | `gemini-robotics-er-2-streaming-preview` |

用 `GEMINI_MODEL=` 指定模型。Robotics‑ER 系列目前只在 Developer API 上提供。

验证：`.venv/bin/python check_api.py`（连通性）、`.venv/bin/python test_e2e_text.py "向前走一点，然后挥挥手"`（不需要麦克风的全链路测试）。

真机需要额外安装宇树 SDK（Mac 调试阶段可跳过）。SDK 以 git 子模块形式放在 `unitree_sdk2_python/`，
并需要一个小补丁（`patches/`，把 `Request_/Response_.binary` 从 `uint8` 改成 `byte`，否则 `PlayStream` 推音频会极慢）：

```bash
./setup_sdk.sh      # = git submodule update --init + 打补丁 + pip install -e
```

克隆本仓库时建议直接 `git clone --recurse-submodules <repo>`。

## 2. 第一步：Mac 上仿真跑通（不连机器人）

`.env` 里保持 `ROBOT_MODE=sim`，然后：

```bash
.venv/bin/python main.py
```

说「向前走一点然后挥挥手」，终端应打印 `[SIM] move ...` `[SIM] wave_hand`，
并用 Mac 的 `say` 读出模型的回复。

## 3. 第二步：连真机

1. 网线连接 R1（或同一 Wi‑Fi），确认能 `ping 192.168.123.161`（以实际 IP 为准）
2. `.env` 改成 `ROBOT_MODE=real`，`ROBOT_IFACE=en7`（用 `ifconfig` 找到连 R1 的网卡）
3. R1 用遥控器进入站立/运控模式，**手握急停**
4. `.venv/bin/python main.py`

## 4. 第三步：部署到 R1 机载 Jetson

```bash
scp -r r1_gemini_bridge unitree@192.168.123.164:~/
ssh unitree@192.168.123.164
cd r1_gemini_bridge && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
# .env: ROBOT_IFACE=eth0, CAMERA_SOURCE 改成 R1 相机地址
.venv/bin/python main.py
```

## 文件说明

| 文件 | 作用 |
|---|---|
| `main.py` | Live API 会话、麦克风/摄像头流、心跳、看门狗 |
| `robot.py` | 工具声明 + SIM/真机执行后端 + 限速 |
| `sensors.py` | 麦克风 PCM、摄像头 JPEG 采集 |
| `gemini_client.py` | Vertex / API Key 两种后端的 Client 工厂 |
| `check_api.py` | Gemini 连通性检查 |
| `test_e2e_text.py` | 文本驱动的全链路测试（SIM 机器人） |
| `test_sdk.py` | 真机 SDK 测试菜单（不含 Gemini） |

## 安全机制

- 所有速度限幅（0.5 m/s / 0.8 rad/s），单次 move ≤ 4 s 自动停
- 8 s 无模型消息自动急停（`WATCHDOG_SEC`）
- Ctrl‑C 先急停再退出
- 遥控器急停永远优先
