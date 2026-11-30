# R1 × Gemini Live 语音/视频对话

对着 R1 说话 → Gemini Live（可看 R1 前置相机）→ Gemini 语音 → R1 扬声器播放。
R1 麦克风有两条路：组播原始音频流（默认，Gemini 自己做识别/打断）或 宇树内置 ASR 文字（fallback）。

## 1. 安装

```bash
cd r1_gemini_bridge
python3.10 -m venv .venv          # 必须是 Python 3.10（cyclonedds==0.10.2 的要求，见下面"宇树 SDK"）
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

没有 `python3.10` 的话：`uv python install 3.10` 后用 `uv venv .venv --python 3.10`，或 `brew install python@3.10`。

### 选择 Gemini 后端（二选一）

| | Vertex AI（默认，公司内网可用） | Gemini Developer API |
|---|---|---|
| `.env` | `GEMINI_BACKEND=vertex`<br>`GOOGLE_CLOUD_PROJECT=<项目>`<br>`GOOGLE_CLOUD_LOCATION=global` | `GEMINI_BACKEND=apikey`<br>`GEMINI_API_KEY=<key>` |
| 登录 | `gcloud auth application-default login` | 无 |
| 可用模型 | `gemini-live-2.5-flash` | `gemini-live-2.5-flash-preview` 等 Live 音频模型 |

用 `GEMINI_MODEL=` 指定模型。验证连通性：`.venv/bin/python -m checks.check_api`。

`LIVE_MODEL=er2` 可以把 voice_chat 连的模型换成 Gemini Robotics-ER 2 的 Live 模型（它只出文字，语音仍由上表的 Gemini Live 念，见第 6 节）；默认 `gemini`，即上表的后端。

### 宇树 SDK（连真机的麦克风/扬声器/相机需要）

SDK 以 git 子模块形式放在 `unitree_sdk2_python/`，用官方原版，不打补丁：

```bash
./setup_sdk.sh      # = git submodule update --init + pip install --no-deps -e
```

> **DDS 版本必须是 `cyclonedds==0.10.2`（所以 Python 必须是 3.10）。** 这是宇树官方 SDK 指定的版本，
> 机器人自己的运控也是 0.10 系列。实测用 cyclonedds 11.0.1 订阅真机 `rt/lowstate` 时一帧都收不到，
> 而且 R1 当场全身零力矩瘫倒（`checks/probe_dds.py` 对照实验：0.10.2 正常约 1 kHz、不倒；11.0.1 只订阅就倒）。
> 旧的 `patches/unitree_sdk2_python_r1_binary_byte.patch`（`uint8` → `byte`）只适用于 cyclonedds 11，
> 0.10.2 下打了会导致 SDK 无法 import，`setup_sdk.sh` 现在会自动撤掉它。

克隆本仓库时建议直接 `git clone --recurse-submodules <repo>`。

## 2. 选择设备：Mac 还是 R1

只改 `.env` 里的一项，麦克风 / 扬声器 / 摄像头三路一起切换：

| `.env` | 效果 |
|---|---|
| `DEVICE=mac` | Mac 麦克风 + 扬声器 + 摄像头（本地测试，不连机器人，建议戴耳机） |
| `DEVICE=r1` | R1 麦克风 + 扬声器 + 前置相机（需要网线 + `ROBOT_IFACE`） |

`DEVICE=r1` 时再用 `R1_MIC` 选麦克风来源：

| `R1_MIC` | 数据 | 前提 | 效果 |
|---|---|---|---|
| `pcm`（默认） | UDP 组播 `239.168.123.161:5555` 的 16 kHz PCM 音频流 | 麦克风需用 APP/遥控器切到**唤醒模式** | 与 Mac 模式一致：Gemini 自己做 VAD/识别/打断，能看到输入转写 |
| `dds` | DDS 话题 `rt/audio_msg` 的固件 ASR 文字 | 无 | 整句文字发给 Gemini；Gemini 听不到声音，打断/半双工只能本地判断 |

然后启动：

```bash
.venv/bin/python voice_chat.py
```

## 3. 连真机 R1

1. 网线连接 R1（或同一 Wi‑Fi），确认能 `ping 192.168.123.161`（以实际 IP 为准）
2. `.env` 改成 `ROBOT_IFACE=en7`（用 `ifconfig` 找到连 R1 的网卡）
3. 先用 `.venv/bin/python -m checks.check_r1_mic` 走一遍：列 DDS 话题 → 监听组播音频 → 订阅 ASR 文字，最后会建议 `R1_MIC` 该填什么
4. `.env` 设 `DEVICE=r1`（及 `R1_MIC`），运行 `.venv/bin/python voice_chat.py`，对着机器人说话

## 4. 让 Gemini 动起来（tool call）

动作的规划、审核、发送都在 `robot_view` 里；`voice_chat.py` 启动时从它读动作列表交给 Gemini，Gemini 调用时经 HTTP 转给它。

```bash
.venv/bin/python -m robot_view     # 终端 1：先开，浏览器打开 http://127.0.0.1:8010/review
.venv/bin/python voice_chat.py     # 终端 2：日志里出现 "🦾 已挂动作工具 … look" 才能动
```

- 给 Gemini 的动作有两个：look（转头）、point_at（右手指向画面里看得到的东西，如"指一下那个杯子"）。point_right（右手指向某个方位角 / 仰角）不给 Gemini（让模型自己把画面位置换成身体角度指不准），只在审核页面手动用
- 小游戏"猜猜我选了哪个"（`voice_chat.py` 的 `GAME_PROMPT`，挂了动作工具时自动加上）：说"来玩猜东西的游戏" → 你心里选一个它看得到的东西、说"好了" → 它问三个是非题 → 说出猜测并用 point_at 指过去。玩的时候建议在审核页面关掉"下发前人工审核"（否则要点确认才会指），物体摆在机器人正前方偏右、1～3 m（右手够得着）
- point_at：模型只给物体在画面里的位置 (x, y，各 0–1000) 和大概多远，换算成手臂方向由 `robot_view/motion/camera.py` 按相机参数和实测头部角度算。
  - **相机参数要先量**：Mac 上用 `.venv/bin/python -m checks.measure_camera_fov --list` 找摄像头索引，再按脚本说明量水平视场角，把 `MAC_CAMERA_INDEX` / `MAC_CAMERA_HFOV` / `MAC_CAMERA_ASPECT`（屏幕后仰时还有 `MAC_CAMERA_PITCH_DOWN`）写进 `.env`。没设 `MAC_CAMERA_HFOV` 时按 60° 估，计划里会带一条"没标定"的警告。R1（R1 / EDU 双目）默认按网上查到的规格估：水平 146° 等距鱼眼（推测 1280×1080 传感器、videohub 给的 1280×720 是上下裁掉一截，没核对过）；上真机前用 `.venv/bin/python -m checks.measure_camera_fov --r1 --distance 1 --separation 0.5` 量，把 `R1_CAMERA_LENS` / `R1_CAMERA_HFOV` 写进 `.env`
  - Mac 摄像头不在机器人身上：代码假装它装在机器人头上，手臂在仿真里指。能验证的是"模型给的点准不准 + 画面位置 → 方向 → IK"这条链路，不是 R1 相机准不准
  - 每次调用会把模型给的点标在它最后看到的那一帧上，存到 `tmp/point_at/`（`.env` 的 `POINT_DUMP_DIR`，设成空不存）：标记不在物体上 = 模型给的位置不准；标记在物体上、手却指偏了 = 相机参数 / 距离 / 手臂到位的问题
- 对它说"往左看一下" → 终端打印 `🦾 调用 look {...} → 计划 #N 待审核`，审核页面出现这个计划
- **人工审核默认开**：计划停在"待审核"，Gemini 会说"在等确认"；在审核页面点"确认发送"才会动。想让它说完就动，在审核页面关掉"下发前人工审核"（只对本次运行有效）。LLM 不会替人点确认
- 动作发给仿真还是真机由 **robot_view** 的 `DEVICE` 决定（两个进程读同一份 `.env`）
- `robot_view` 没开时 `voice_chat.py` 照常聊天，只是不挂动作工具（问它动作会说动作控制没连上）

## 5. 在真机上核对手臂关节方向（调试动作 jog_joint）

手臂动作上真机之前，先确认模型里每个关节的正方向和真机一致（目前只有头核对过）。jog_joint 只在审核页面里有，不会给 LLM。

1. 先用 `DEVICE=mac` 在仿真里过一遍：审核页面选 `jog_joint`，选关节，`delta_deg` 填 +10 / −10，生成 → 确认发送，看 3D 视图里的动作和页面上的"模型里：正 = …"说明是否一致
2. 真机（`DEVICE=r1`，机器人站立、周围无人、遥控器在手）：同样逐个关节 ±10°，**同时看真机和 3D 孪生视图**（孪生视图按真机实测角度画）——转动方向一致 = 模型和真机约定一致
3. 某个方向会碰到身体时计划直接被拒绝（比如站姿下右肩 roll +10° 手会碰大腿），用反方向即可
4. 把结果告诉开发者，记进 `robot_view/motion/joints.py` 的 `VERIFIED_ON_ROBOT`；方向对不上的关节先不要做动作

## 6. ER2 Live：经 Cloud Run 代理用 Gemini Robotics-ER 2 的流式模型

模型由 Cloud Run 上的代理 `er2-live-proxy` 固定为 `gemini-robotics-er-2-streaming-preview`，只输出文字；代理由另一边维护，这里只有客户端。两种用法：

- **在 voice_chat 里用**：`.env` 里设 `LIVE_MODEL=er2`（默认 `gemini`），照常启动 `voice_chat.py`。和 Gemini Live 的差别见下面
- **单独用**：`er2_live_client.py`，直接用 WebSocket 的客户端模块（一问一答、带图、按实时流推帧），用法和协议上的注意点见该文件开头

两种用法握手时都要这两个凭据：

| 凭据 | 怎么给 |
|---|---|
| Google 身份令牌（Cloud Run 的 IAM 校验） | 客户端每次建连前自己跑 `gcloud auth print-identity-token`，不用手动取。账号要有这个服务的调用权限（`roles/run.invoker`，由服务端那边授予）；它不是 gcloud 当前账号时，先 `gcloud auth login <有权限的账号>`，再设 `ER2_PROXY_ACCOUNT=<有权限的账号>`（这一项可以写进 `.env`） |
| 代理 token（代理自己校验的共享 token，不是 Gemini API key） | 环境变量 `ER2_PROXY_TOKEN`。**只放在 shell 的环境变量里，不要写进 `.env`、代码或提交记录** |

```bash
export ER2_PROXY_ACCOUNT=<有权限的账号>
export ER2_PROXY_TOKEN="$(gcloud secrets versions access latest --secret=er2-live-proxy-token --project=unitree-511107 --account="$ER2_PROXY_ACCOUNT")"
.venv/bin/python -m checks.check_er2_live              # 离线（本机假代理）+ 在线（真的连代理：pong、记得上文、图片指点、推帧后提问、重连）
.venv/bin/python -m checks.check_er2_live --offline    # 只跑离线，不需要凭据
.venv/bin/python voice_chat.py                         # .env 里 LIVE_MODEL=er2 时，用的也是这两个凭据
```

握手被拒时，客户端的报错会说明是哪一层拒的：HTTP 403、以及带 `WWW-Authenticate: Bearer` 响应头的 HTTP 401，都是 Cloud Run 不认这个身份令牌（换账号，或找服务端那边授权）；其余的 HTTP 401 是代理 token 不对。

### `LIVE_MODEL=er2` 和 Gemini Live 的差别

麦克风音频、相机画面、Google 搜索、动作工具都是同一套代码（SDK 的 Live 会话），只是连到代理上。不一样的地方：

- **语音是 Gemini Live 念的**：ER2 只输出文字（要语音输出会被服务端拒绝）。回答打印在终端，同时交给上面配置的 Gemini Live（`GEMINI_BACKEND` / `GEMINI_MODEL`，音色 `VOICE`）原样念出来（`model_output/tts.py`），所以两边的登录都要有效；Gemini 那边连不上时只有文字、不念。会话开着时，从交出文字到出第一块音频约 0.7 s。Gemini Live 不是专门的语音合成：实测新会话的第一句约 1/10 会念两遍，之后的句子约 3% 音频被截短，代码里分别用"新会话先念一句不要的热身"和"音频太短就重念一次"兜着（重念时听到的是半句 + 完整的一句），详见该文件开头
- **中文语音识别差**：用 macOS 合成的中文语音测，一种音色完全没有反应，另一种转写错字很多（意思大致能猜对）；英文正常。真人说中文还没有测。中文文字输入正常，所以 `R1_MIC=dds`（固件 ASR 文字）可以绕开它的语音识别（这条路没有实测）
- **最长 60 分钟**：单个连接到 Cloud Run 的上限会被断开，程序退出，要重新启动

> 状态（2026-11-24）：`check_er2_live` 离线、在线两部分都通过。按实时流推帧后要隔一会儿再提问：实测推完马上问，18 次只对 6 次；隔 1.5 s 再问，18 次全对（`ask(realtime=True)` 默认会等够 1.5 s）。
>
> `LIVE_MODEL=er2` 的 voice_chat：用合成语音代替麦克风、真的 Mac 摄像头跑通过（英文问答、看着画面回答、用真实的动作声明发起 look / point_right 并根据结果回话）。语音播报：加"热身"和"截短重念"之前的版本端到端跑通过（半双工问答、全双工插话、空闲后换会话，播出的音频听写后和 ER2 的原文一致，只有新会话的第一句念了两遍）；加上这两条之后只用假的 Gemini Live 验证过处理逻辑（`checks/check_tts.py`），还没有对真实服务跑过。还没有测：真人对着麦克风说话、真的扬声器出声、`DEVICE=r1`、连着 robot_view 把动作做出来。

## 文件说明

| 文件 | 作用 |
|---|---|
| `voice_chat.py` | 入口：Live API 会话、编排各输入/输出协程、半双工；启动时从 robot_view 读动作工具（读不到就只聊天）；`LIVE_MODEL` 选连 Gemini Live 还是 ER2 的 Live 模型（见第 6 节） |
| `gemini_client.py` | Vertex / API Key 两种后端的 Client 工厂；`live_model()` 读 `LIVE_MODEL`，`make_er2_client()` 把 SDK 指到代理 `er2-live-proxy` 上（`LIVE_MODEL=er2` 时用） |
| `er2_live_client.py` | Gemini Robotics-ER 2 的 Live（流式）模型客户端，经 Cloud Run 代理 `er2-live-proxy`，直接用 WebSocket（不经 google-genai SDK），只有文字输出（见第 6 节）。`Er2LiveClient`：建连（取身份令牌 → 握手 → setup）；`ask()` 一问一答、可带一张图；`send_frame()` 推画面帧，`ask(realtime=True)` 离最后一帧至少 1.5 s 才发问题；`send()` / `receive()` 收发原始 Live API 消息；连接被关闭抛 `Er2LiveClosed`，下一次调用自动重新建连（新会话）。`parse_json_answer()` 去掉回答外面的 ``` 围栏再按 JSON 解析。`voice_chat.py` 的 `LIVE_MODEL=er2` 走的是 SDK（`gemini_client.make_er2_client()`），只借用这里的取身份令牌和握手被拒的说明 |
| `dds_compat.py` | `warm_up_dds_types()`：启动时在主线程预热宇树 SDK 的 DDS 消息类型，规避 cyclonedds 0.10.2 多线程首次初始化的竞态（否则相机 `VideoClient` 和扬声器 `AudioClient` 同时创建会报 `'NoneType' object has no attribute 'SupportsBasic'`）；`voice_chat.py` 的 `main()` 开头调用 |
| `ingestion/audio/pump.py` | 通用 PCM 源 → Gemini 推送循环 `pump_pcm_to_gemini`（半双工时发静音帧保持流连续）；Mac 麦克风与 R1 组播麦克风共用 |
| `ingestion/audio/mac/` | Mac 麦克风采集：`config.py` 采样参数，`source.py` `MacMicSource`（PortAudio 回调 → asyncio 队列） |
| `ingestion/audio/r1/pcm/` | R1 麦克风原始音频：`config.py` 组播地址/网段，`source.py` `R1MicSource`（加入组播 → `loop.add_reader` 收 UDP → asyncio 队列；5 s 无数据告警） |
| `ingestion/audio/r1/dds/` | R1 麦克风固件 ASR 文字：`config.py` 话题/噪音阈值，`source.py` `R1AsrSource`（订阅 DDS `rt/audio_msg` → 去重/过滤 → asyncio 队列），`pump.py` `pump_asr_text_to_gemini`（半双工门控 → `send_client_content`） |
| `ingestion/camera/pump.py` | 通用摄像头源 → Gemini 推送循环 `pump_video_to_gemini`（按 `VIDEO_FPS` 取最新一帧 JPEG，无新帧不发；可选 `VIDEO_DUMP_DIR` 落盘）；Mac 摄像头与 R1 前置相机共用 |
| `ingestion/camera/mac/` | Mac 摄像头采集：`config.py` 设备/尺寸/质量，`source.py` `MacCameraSource`（后台线程抓帧 → 最新一帧 JPEG） |
| `ingestion/camera/r1/` | R1 前置相机采集：`config.py` 帧率/尺寸/质量/RPC 超时，`source.py` `R1CameraSource`（videohub `GetImageSample` 轮询 → 最新一帧 JPEG） |
| `model_output/receiver.py` | 接收 Gemini 消息：音频块 / 打断 / 本轮结束 → 扬声器队列；函数调用（tool_call）→ `on_tool_call` 后台执行；`LIVE_MODEL=er2` 时每轮结束把回答文字交给 `speak`（语音合成） |
| `model_output/tts.py` | `LiveTts`：把一段文字交给 Gemini Live 原样念出来，音频进扬声器队列；`LIVE_MODEL=er2` 时用它播报 ER2 的文字回答。会话常开复用、新会话先热身、音频被截短就重念、用户插话时取消、断线重连 |
| `model_output/actions/` | LLM 发起的机器人动作：`load_robot_tools()` 启动时 `GET /api/tools` 把 robot_view 的动作变成 Gemini 函数声明；`handle_tool_call()` 把 Gemini 的调用 `POST /api/tools/<名字>` 交给 robot_view，再把结果（计划编号、状态、实际生效参数、警告 / 错误）回给 Gemini。不替人点确认、不等动作做完；point_at 调用时把模型给的点标在它最后看到的那一帧上存盘（`point_overlay.py`，目录 `POINT_DUMP_DIR`）；`config.py` robot_view 地址（读 `ROBOT_VIEW_HOST/PORT`）、HTTP 超时和标点图目录 |
| `model_output/audio/mac/` | Mac 扬声器播放循环 |
| `model_output/audio/r1/speaker.py` | R1 扬声器：`R1Speaker`（24→16 kHz 重采样、攒 0.5 s、`PlayStream`）+ `play_to_r1_speaker` 播放循环 |
| `location.py` | 把机器人所在位置注入 system prompt |
| `assets/r1/` | R1 的 MuJoCo 模型（宇树 BSD-3，见目录内 `LICENSE`）：`scene_sim.xml` 场景（地板、灯光）include `R1_sim.xml`（R1 本体：官方 unitree_mujoco 模型 + 可动的头部关节，共 31 个执行器），网格在 `meshes/` |
| `robot_view/` | R1 的 MuJoCo 网页 3D 视图（搭建中；`.venv/bin/python -m robot_view` 后打开 http://127.0.0.1:8010/ ，同一时间只有一种模式生效）。`DEVICE=mac` 本地仿真：物理线程实时跑，运控替身让 R1 站着（FSM 811 的简化版）；`DEVICE=r1` 数字孪生：订阅真机 `rt/lowstate` 实时回显（需要 `ROBOT_IFACE`）。两种模式都有动作审核页面 http://127.0.0.1:8010/review ：生成 / 存盘 / 审核 / 发送头部动作，mac 下发给仿真，r1 下发布到真机 `rt/arm_sdk`（只发这一个话题）。包顶层是两种模式共用的：`config.py` 模型路径 / 真机电机槽位布局 / 默认站姿 `STAND_POSE` / 监听地址 / 推流帧率，`model.py` `load_r1()` 加载模型并建立"电机槽位 → 关节 → qpos 地址"对应表（加载时核对布局），`R1Model` 按槽位读写关节角；`pose.py` 摆成站姿并贴地；`scene_export.py` 把模型翻译成浏览器能画的 JSON + 网格二进制，取各 body 位姿；`server.py` FastAPI 服务（`/api/scene`、`/api/mesh/<i>`、WebSocket `/ws` 推位姿）；`__main__.py` 入口，按 `DEVICE` 选位姿来源和动作发送目标；`static/` 前端（3D 视图 + 审核页面；three.js r170 放在 `static/vendor/`，MIT） |
| `robot_view/tools/` | 动作层（给 LLM / 审核页面用，两种模式共用）：一个 tool = 名字 + 描述 + 参数表（数字参数：类型、单位、范围、默认值、超范围截断还是拒绝；选项参数：可选值 + 每个值的说明）+ `build(参数, 起始姿态) → 动作段`。`base.py` `Tool` / `Param`：参数校验、导出给 LLM 的函数声明（JSON Schema 子集，Gemini / OpenAI 通用）和给页面的表单描述，`expose_to_llm=False` 的只在审核页面出现；`look.py` look（yaw / pitch → 头部一段）；`point.py` point_right（**不给 LLM，只在审核页面用**；右手指向：方位角 −90～+20°、仰角 −20～+45°，IK 求出右臂 4 个关节角，候选解逐个做自碰撞检查，第一个通过的才用，都不行就返回"指不到"；`solve_direction` / `ik_summary` 和 point_at 共用）；`point_at.py` point_at（画面位置 x / y + 距离 → `motion/camera.py` 换成从右肩看过去的方向 → 同一套 IK；超出右手范围、离右肩不到 0.6 m 时拒绝并说明原因；相机没标定时带警告）；`jog.py` jog_joint（**调试，不给 LLM**：一个关节相对实测角度转 ±15° 以内、停一下再交还运控，用来在真机上逐个核对关节方向，页面上显示该关节"角度为正"在模型里是什么动作）；`__init__.py` 注册表 `TOOLS` 和 `plan_tool(名字, 参数, 当前 35 个关节角, 关节名, 自碰撞检查器)`；`config.py` 各 tool 默认值。加新动作 = 在这里加一个文件并注册，页面表单和 LLM 声明自动生成 |
| `robot_view/motion/` | 通用轨迹层（和具体动作无关）：`planner.py` `plan_motion(当前姿态, 动作段)` → 全部帧（enable → 每段线性 move + hold → release 1 s 权重降到 0；段里没提到的关节保持上一段目标；按关节软限位截断、按关节限速延长，都写进 warnings）；`ik.py` `PointIK` 指向 IK：让手（前臂 + 手）的轴线对准目标方向、手尖落在从肩膀出发的射线上，MuJoCo 雅可比做阻尼最小二乘，从 6 个初始姿态各求一次，按"误差 + 离自然姿态（肘伸直、肩 yaw 0）+ 离当前姿态 + 离关节极限"挑解（生成计划时算一次，约 30–60 ms；已知局限：手臂伸直时同一方向有两种摆法，个别方向两边会选到不同摆法）；`collision.py` `SelfCollisionChecker` 自碰撞检查：计划存盘前逐帧算手臂（上臂 / 肘 / 前臂 + 手）和身体其它部位（躯干、腰、骨盆、头、腿、另一只手臂）的最小间隙，按"实际姿态 ≈ 起始 + 权重 ×（目标 − 起始）"算（所以 release 也覆盖），多段动作还查"任意时刻中止、沿直线回到起始"的释放路径；用模型网格的凸包（偏保守），要求 ≥ 2 cm（起始姿态本来更近时不许再靠近 5 mm 以上），不过就拒绝、计划不存盘；只管机器人自己，看不到周围的人和东西；`joints.py` 13 个 arm_sdk 关节表（名字 ↔ 槽位、软限位、限速、官方 kp/kd）+ 每个关节"角度为正"在模型里的动作 `DIRECTION` + 真机核对过的关节 `VERIFIED_ON_ROBOT`（目前只有头）；`arm_sdk.py` 一帧 = 完整的 unitree_hg `LowCmd_`（照原项目填法，float32 精确值，和官方 R1 `r1_pub.h` 对照过）；`config.py` 报文频率 / release 时长 / `motor_cmd.mode` / 自碰撞检查的间隙和采样密度 / IK 参数；`camera.py` 相机几何（point_at 用）：画面位置 + 距离 → 上身坐标系里的点 → 从肩膀看过去的方位角 / 仰角，镜头支持普通 / 等距鱼眼，相机姿态用实测头部角度做正运动学；`DEVICE` 选相机，两台相机的参数都可用 `.env` 覆盖（`R1_CAMERA_*` / `MAC_CAMERA_*`：`LENS` / `HFOV` / `ASPECT` / `PITCH_DOWN`） |
| `robot_view/execution/` | 执行层（两种模式共用）：`manager.py` `ActionManager.create_plan(tool, 参数)` 计划存盘（`tmp/action_plans/*.json`）+ 审核开关 + 发送前核对（文件 sha256、起始姿势）+ 100 Hz 发送线程 + 发送记录（`*.sent.jsonl`，每行一条实际发出的 `LowCmd_` + 发完这条时读到的实测关节角 `measured_q`；发送结束后算每个在动关节的跟踪误差：停稳后差多少 / 全程最大，写进计划概要 `tracking` 并打日志）+ 中止 / 出错 / 退出时 1 s 平滑释放 + 发送中每帧安全检查（发给谁由 `deliver` 决定：仿真 / 真机）；`review_api.py` 审核页面接口（`/review`、`/api/actions/*`、`GET /api/tools` 动作列表、`GET /api/actions/<编号>/sent` 实测角度和跟踪误差（审核页面在曲线上用虚线叠加实测）、`POST /api/tools/<名字>` 生成计划——以后 voice_chat 的 LLM 也走这个接口）；`config.py` 审核开关默认值 / 计划目录 / 起始姿势容差 |
| `robot_view/twin/` | 数字孪生专用（`DEVICE=r1`）：`config.py` 状态订阅 / 发送话题 / 跟踪误差阈值，`state.py` `R1StateSource`（订阅真机 `rt/lowstate` → 最新一份 35 个关节角 / IMU / motorstate），`robot.py` `TwinRobot`（真机实测关节角 + IMU 横滚俯仰 → 3D 姿态；给动作提供起始姿势；`check_safe()` 状态断线 / 电机报错 / 跟踪误差 → 中止），`sender.py` `ArmSdkPublisher`（把计划里的 `LowCmd_` 原样发布到真机 `rt/arm_sdk`） |
| `robot_view/sim/` | 本地仿真专用：`config.py` 物理步长 / PD 增益 / 扶正力矩 / 仿真接收端超时，`stand_in.py` `StandIn` 运控替身（26 个关节 PD 拉向站姿 + 骨盆虚拟扶正力矩 + 按权重叠加收到的 arm_sdk 报文），`simulator.py` `Simulator` 物理线程（每 2 ms `mj_step`，按真实时间节奏）+ `frame()` 给网页取最新一帧 + `receive_arm_sdk()` 收报文 |
| `checks/` | 检查脚本，手动运行，运行时代码不依赖它们；在仓库根目录用 `.venv/bin/python -m checks.<脚本名>` 运行 |
| `checks/check_api.py` | Gemini 连通性检查（会真的调一次 API） |
| `checks/check_er2_live.py` | ER2 Live 客户端检查：离线部分在本机起一个假代理，按 `er2-live-proxy` 的行为回消息（不需要凭据）；在线部分真的连代理（需要 `ER2_PROXY_TOKEN` 和有调用权限的 gcloud 登录，`--offline` 跳过；`--image <文件>` 再用一张真实图片问一句） |
| `checks/check_tts.py` | ER2 文字回答的语音播报检查（离线，不需要凭据，不出声）：Gemini Live 换成假的，按脚本回正常 / 截短 / 不出声 / 断线等情况，验证 `LiveTts` 的处理、接收循环把回答文字交给它、voice_chat 里的插话处理 |
| `checks/check_r1_mic.py` | R1 麦克风链路检查（连真机、只读）：DDS 话题列表 + 组播音频 + ASR 文字 |
| `checks/measure_camera_fov.py` | 量摄像头视场角（point_at 用）：`--r1` 量 R1 前置相机（经 videohub 抓帧），不加量 Mac 摄像头（`--list` 列出索引）。摄像头正对墙、到墙 D；墙上标记 A 正对镜头（预览的黄色十字中心）、B 在 A 旁边 W 处、可选 C 在 2W 处；按空格定格、依次点 A / B / C，按普通镜头（r = f·tanθ）或等距鱼眼（r = f·θ）算视场角，点了 C 还会判断是哪种镜头；打印要写进 `.env` 的 `R1_CAMERA_*` / `MAC_CAMERA_*`。`--save` 只存一帧，`--image --points` 不开摄像头 |
| `checks/check_mujoco_model.py` | MuJoCo 模型检查（离线）：加载 R1 模型，打印槽位表，断言槽位布局与真机一致、按槽位读写关节角正确 |
| `checks/check_sim.py` | 本地仿真检查（离线，不开网页）：对照组电机不出力应瘫倒；运控替身跑 10 s 应站稳（倾斜 / 下沉 / 漂移 / 关节误差）；计算速度够实时 |
| `checks/check_actions.py` | 动作下发检查（离线）：Tool 层（函数声明、参数校验、调试动作不给 LLM）、调试动作 jog_joint 与自碰撞检查（碰到身体的计划被拒绝、只有中途中止才会碰的情况也能查出、发给真机必须带检查）、point_right（独立正运动学验证指向误差、指不到时拒绝、方向网格全部可达、在仿真里执行后实测姿态的手指向目标）、point_at（已知点投影到画面再交回能还原、左边 / 太近拒绝、头转过后方向跟着变、`.env` 相机参数生效）、voice_chat 只转发声明过的动作、point_at 存标点图、通用轨迹层（多段首尾相接、未提及关节不动、按关节限速 / 限位）、look 规划（帧数、限位与速度）、报文格式（完整 `LowCmd_`、float32、用 unitree_sdk2py 序列化往返一致、官方接管 / 释放要求）、存盘与审核（不确认不发、发出的 = 计划文件 = 发送记录、拒绝 / 审核关、文件被改或姿势变了拒发、中止时平滑释放、孪生模式只存不发）、仿真执行（头跟上并回正、身体不晃）、接收端超时 |
| `checks/check_twin.py` | 真机链路检查（不需要真机）：自己扮演假机器人，在回环网卡 lo0 / DDS 域 1 上收发 `rt/lowstate`、`rt/arm_sdk`；验证订阅、孪生回显、发出的每条 `LowCmd_` = 计划文件 = 发送记录、断线 / 电机报错 / 跟踪误差时中止并平滑释放 |
| `checks/probe_dds.py` | 真机 DDS 排查（连真机）：一次只建一种 DDS 实体（`--mode reader` 只订阅 `rt/lowstate` / `writer` 只建 `rt/arm_sdk` writer / `both`），从不调用 `Write()`，每秒打印 lowstate 频率；不依赖 robot_view，可用不同环境跑同一脚本做对比（就是靠它定位出 cyclonedds 11 会让 R1 零力矩） |
