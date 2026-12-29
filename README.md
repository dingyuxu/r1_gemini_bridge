# R1 × Gemini Live 语音/视频对话

对着 R1 说话 → Gemini Live（可看 R1 前置相机）→ Gemini 语音 → R1 扬声器播放。
R1 麦克风有两条路：组播原始音频流（默认，Gemini 自己做识别/打断）或 宇树内置 ASR 文字（fallback）。

## Summit 展台（单一对话场景，仅仿真）

在项目根目录、已有虚拟环境下启动：

```bash
.venv/bin/python -m robot_view.summit
```

Chrome 打开 [Gemini for physical ai](http://127.0.0.1:8011/#sim)。对话、猜拳和规划共用同一个场景、镜头和消息流；旧地址 `#game`、`#sim/plan` 仍可用。右上角可以全屏和开关音效。展台只监听本机，进程内强制 `DEVICE=mac`，即便原配置为 `r1` 也不加载真机、DDS 或灵巧手 SDK，不连接 8010。原 8010 视图和审核流程保留。无需另开 `robot_view`、`voice_chat.py` 或机器人服务。新环境的依赖安装见第 1、7 节。

### 托管演示的单点登录（与本地、个人项目分开）

适用于**已经获批的全员演示托管项目**。HTTPS 负载均衡器上的 IAP 负责 Google 登录、必要的 OAuth 同意和群组访问控制。应用不显示第二个登录页，也不保存用户资料或 OAuth 密钥。此版本不会改变现有服务的访问权限。

1. 在项目根目录运行 `python3 package_summit_sso.py ~/gemini-physical-ai-managed-iap.zip` 创建新的托管源码包，输出路径必须在仓库外且尚不存在。只做离线打包，不创建云资源，不上传源码，不修改 IAM。
2. 在托管环境从解压后的根目录构建镜像，使用默认启动命令。保持 Cloud Run 私有，仅允许通过受保护的 HTTPS 负载均衡器访问。IAP 在后端服务上启用，不在应用中重复做 OAuth，不在两层重复开启 IAP。访问权限由托管团队在 IAP 资源上一次性绑定经批准的访问群组，访客不需要项目权限。
3. 设置 `SUMMIT_IAP_HOST` 为分配的对外域名（不含协议、端口或路径），`SUMMIT_IAP_AUDIENCE` 为该后端服务的 IAP Signed Header JWT Audience，格式 `/projects/PROJECT_NUMBER/global/backendServices/BACKEND_SERVICE_ID`。使用实际托管项目、实际后端的数字 ID，不要用 OAuth Client ID、原 Cloud Run 地址或猜测值。缺失或非法配置时托管版拒绝启动。保留原始 Host 和 Origin，并支持 `/ws/sim` 和 `/ws/live` 的 WebSocket 升级。
4. 后端对页面、静态资源、API 及 WebSocket 握手逐次验证 IAP 签名、签发者、受众、时效、组织域和邮箱。不信任普通邮箱头。运行环境需要能通过 HTTPS 访问 IAP 官方公钥服务。配置 Vertex 模型项目和专用运行身份，勿复用个人环境的凭据。
5. 仅在已获批的托管项目中，由托管管理员把获批的全员群组一次性绑定到**该演示专用的 IAP 后端**，角色为 `roles/iap.httpsResourceAccessor`。不要为观众授予项目级权限或直接调用 Cloud Run 的权限。应用内校验不代替这一步。验收时使用两个未单独授权的工作账号分别打开托管地址，确认能加载页面、进入仿真并建立对话；再确认非组织账号被拒绝。

### 已获批内部团队环境：Cloud Run 原生 IAP

上述托管包默认使用负载均衡器后端 IAP。若托管团队已有获批的 Cloud Run **原生 IAP** 环境，在同一个托管包上显式设置 `SUMMIT_IAP_MODE=cloud-run`，不要在负载均衡器层重复启用 IAP。保留团队批准的内部入口、调用者身份检查、审计和独立运行身份；不更改项目 IAM 或组织策略。不要把个人展台的凭据或数据搬到团队项目。

- `SUMMIT_IAP_AUDIENCE` 使用该服务 IAP 的 Signed Header JWT Audience：`/projects/PROJECT_NUMBER/locations/REGION/services/SERVICE_NAME`。服务名须与 Cloud Run 提供的 `K_SERVICE` 一致。
- `SUMMIT_IAP_HOST` 使用团队实际分配的完整 HTTPS 主机名，不含协议或路径。仅支持精确的公司内部主机或该资源对应的确定性 Cloud Run 主机名，不能用通配符；必须保留 Host、Origin 和 IAP 签名声明。配置本身不会改变入口可达性或给用户授予权限。
- 只在获批的团队交付流程中构建与部署。先用两位不同的公司账号验证首页、仿真、对话，再确认未授权账号被拒绝。个人项目的 `deploy_summit.py` 不用于团队发布。

### Google Gemini 仿真对话

- **现场演示**：选择页顶实时模型，点「开始对话」会同时申请麦克风和摄像头；拒绝摄像头仍可语音聊天。会话结束或连接失败时自动释放本次开启的镜头，原先手动开启的预览保持独立。允许麦克风后，说「向左看」「点两下头」「向大家挥手」。也可以直接输入文字；文字会话不会申请麦克风，连接后可点麦克风图标加入语音。可分别结束对话或关闭镜头，切换浏览器标签页时释放设备。
- **实时问答**：文字或语音问「今晚的天气怎么样？」「附近有什么景点？」等，所选 Live 模型可按需调用 Google 搜索和会话时间、位置工具。收到搜索归因时在回复下方显示来源或搜索建议。搜索可能另行计费，实际可用性取决于模型和项目权限。
- **位置**：默认是「北京 · 展台」（UTC+8），不是服务器或观众的定位。点对话栏的位置按钮可手动选城市、关闭位置，或在 HTTPS / localhost 页面授权一次设备定位。坐标在浏览器先取整至 0.1°，应用不落盘；所选地点可随问题发送至模型和搜索服务。关闭位置或撤销设备定位会结束原会话，刷新页面恢复展台默认值。也可以在提问时直接指定其他城市。
- **一个模型选择器**：对话、扫描和桌面照片规划只用页顶选中的 Live 1、3.8 Live 或 ER Streaming，不再调用 Helium、Flash 或 Pro。切换模型会清空当前会话。3.8 Live（`gemini-3.8-live`）在 Vertex AI 用 `us-central1`，ER Streaming（`gemini-robotics-er-2-streaming-preview`）用 `global`。3.8 Live 和 Live 1 直接播放原生音频（24 kHz PCM），默认音色 Sulafat，可用服务端 `VOICE` 覆盖。ER 仅返回文字，勾选「浏览器朗读」后才使用设备合成语音；关闭声音不会关闭麦克风。
- **Live 1**（`gemini-live-1`）：Vertex 部署默认仍选 3.8 Live。Live 1 不继承 `GOOGLE_CLOUD_LOCATION`。必须显式指定已获准的 `SUMMIT_LIVE1_LOCATION`，或在允许的环境通过服务端专用 `SUMMIT_LIVE1_API_KEY` 接入 Gemini Developer API。两者都没有时标为「未配置」。Live 1 使用同一条 WebSocket 先验证模型连接，再自动启动语音所需设备。失败时不切换项目、区域或模型。可先选 Live 1 输入「你好」测试，无需开麦克风、摄像头。全局 `GEMINI_BACKEND=apikey` 时仍使用 `GEMINI_API_KEY`。
- **Live 1 专场**：在获批的展台域名后打开 `/?model=live1#sim`，固定请求 `gemini-live-1`，忽略此前保存的其他模型；普通 `/#sim` 仍可切换。点击「试音」只发送一句固定文字，不采集麦克风、位置和画面，可能产生一次模型调用费用。页面检查本次连接的目标模型和 SDK 的 `setup_complete`，收到 PCM 音频后显示「已收到原生语音」，播放结束自动关闭试音连接。然后点击「开始对话」。这不是模型身份的独立证明，演示前还需实际听到语音，并核实使用范围已获批准。没有专属接入配置时，专场不改用其他模型或本地聊天快捷回复。
- **部署 Live 1**：`python3 deploy_summit.py` 保留已有专属配置，不再默认尝试展台已返回模型不可见的 `global` 端点。[Vertex Live 支持清单](https://docs.cloud.google.com/gemini/platform/models/live-api#supported-models)和 [Gemini Developer API 地区清单](https://ai.google.dev/gemini-api/docs/available-regions)是两套不同的限制。管理员确认模型已开放后才可指定 `SUMMIT_LIVE1_LOCATION`。如需使用[官方支持 Live 1 的 Gemini Developer API](https://ai.google.dev/gemini-api/docs/models/gemini-live-1)，须确认允许将该模型的对话、音视频和图片发送给该服务。在同项目 Secret Manager 预先配置运行身份可读取的专用密钥，执行 `SUMMIT_LIVE1_SECRET=密钥名称:数字版本 python3 deploy_summit.py`。仅使用引用，不传密钥值；此操作清空 Live 1 区域覆盖，其他模型仍走 Vertex。脚本不读取本地 `.env`、不授予权限。
- **摄像头**：开启后只在左下角小窗预览，不在三维场景中投影，不切换视角。Live 会话每秒发一帧；点「扫描场景」单独发送一帧给当前模型，点击物品标签可指向目标，点击「生成三维桌面」可继续规划。请先取得入镜或录音人员的同意。
- **仿真**：不联网也能用快捷动作。MuJoCo 使用原 R1 模型、500 Hz 物理步进、站立运控替身、上半身关节轨迹与自碰撞检查；动作完成后回到站姿。能转头、点头、挥手、向指定方向或画面物体伸右臂指向；同一时间执行一个动作，支持「停止」平滑释放。网页显示的是仿真关节实测角，不是直接播放预设的渲染帧。
- **现场指向**：把 Mac 镜头视为 R1 头部相机，默认水平视场角 60°，可按 `MAC_CAMERA_*` 校准。点左下角预览可指向画面目标，手动点击按 2.5 m 估算距离。过近、不可达和自碰撞风险动作会被拒绝。扫描出的框只是单帧位置估计，可点「生成三维桌面」转入规划。

### 对话中的动作计划与执行

- 对默认桌面的八件虚拟物品，可以说「把篮球放到地上」「把它放回桌上」「拿起水杯」。搬运会按定位、握取、抬起、移动、放下、释放、收手的顺序自动执行，高亮当前步骤。完成后物品留在新位置；进入新一局桌面猜物时恢复八件物品的初始布局。
- 说「先规划把篮球放到地上，先别执行」只生成预览，再说「那你做一下吧」或点「执行计划」开动。执行中可说「停止执行」或点「停止」。不重复启动已完成或执行中的计划。
- 物品搬运是当前页面的三维运动学仿真，按手掌接触点带动物品，并非带摩擦、平衡、负载或碰撞校验的实体控制。只允许已定义的目标和动作；普通方案、照片和搜索内容不作为关节指令。

1. 说「帮我规划一下怎么组织一场读书会」，或直接提出多步目标。动作步骤固定在仿真画面下方，六步回放和七步搬运无需滚动聊天框即可看全。普通文字计划仍在对话中，不切页、不断开麦克风或摄像头。通用计划只列步骤，不会下发动作。用语音或文字说「把笔放到本子上」或「把橡皮放到笔记本上」，即使摄像头已开启也会自动运行经校验的六步虚拟桌面抓放。打字或点快捷按钮也可离线运行；明确指定镜头或照片中的物体时不套用虚拟轨迹。展开「桌面照片与规划设置」可选择原图和自定义桌面；照片规划使用页顶模型。
2. **内置桌面**：轨迹通过校验后自动运行，拖动时间轴、选择步骤或用左右键检查动作，空格暂停，点「桌面」看近景、「俯视」看落点。蓝笔和橡皮各有一条本机计算的六步 MuJoCo 回放。R1 的姿态和桌面文具在两个同频仿真实例中步进，手掌接近后用简化绑定带动物体，不含真实指尖夹力及对手臂的负载反馈。松开后由重力及物体接触决定落点。只有检查和收手后都确认物品完全位于封面内、与本子接触并静止才标记通过。
3. **现场桌面**：尽可能从正上方拍摄，也可以上传图片。点「标注原图」，选择物品类型后点图定位，最多 8 件，点「生成桌面」让近似几何体在本地 MuJoCo 中落稳；这一步无需模型或网络。也可以选在线模型、填写任务并点「生成指令」同时获取物品框与步骤。原图坐标按相对位置映射到参考桌面，尺寸与形状是估算，并非房间深度重建；不套用内置抓放轨迹。未知任务仅支持指令及物体高亮预览。
4. 无需连接任何设备的物理测试：`DEVICE=mac .venv/bin/python -m unittest checks.check_summit_tabletop checks.check_summit_environment`。

**登录排查**：如果 Vertex AI 提示身份认证失败，请在启动服务的同一 Mac 用户下运行 `gcloud auth application-default login`，用有项目调用权限的账号完成授权，再重启展台服务。`gcloud auth login` 不能代替应用默认凭据（ADC）。若提示地区不支持某个 API，需由服务管理员确认该服务在当前地区是否可用；ADC 登录不解决地区限制。网络不可用时可用快捷动作与本地示例的指向演示。

### 在对话中玩游戏

- **石头剪刀布**：点「开始对话」，授权后对着镜头说「石头剪刀布」，手自然握拳，看到左下角「握拳就绪」即可轻轻上下挥三次。开始抬手时显示「正在跟手」，看到明显下挥才记一拍；前两拍允许松握，第三拍下挥时直接亮出明确的手势，不用停顿。挥幅可变化，尽量让手掌留在画面内；短暂出框不补拍，完全丢失时按提示重新开始。只要邀请一次，机器人就会保持近景连续对战；每局结束直接再次挥拳，不用点按钮或复述口令。说「不玩了」、点关闭或按 Esc 退出。也可以直接点「玩猜拳」，口述「我出布」、点手势或按 `1` / `2` / `3`。机器人使用反制模式，跟随手掌实际高度上下摆动，第三次下挥时一认出玩家手势就出克制手势（石头→布、布→剪刀、剪刀→石头），不是同时随机出拳。每局双方的出拳、胜负和反应时间（第三挥到机器人亮手）都列在游戏栏的出拳记录里，最新一局在最上面。只有画面已展示且连续几帧识别一致才计分，识别超时、遮挡或取消不计。退出用 Esc。没有相机权限时仍可点选或口述。
- **今日猜拳**：顶部显示玩家人数、局数及玩家胜负平，按北京时间零点切日。对局按随机 ID 去重；同一浏览器标签内按匿名玩家 ID 去重，不辨认真人。展台交接时要点「换人」；刷新同一标签不换人，跨设备或新标签可能重复计人。数据用于展台，不作有奖竞赛依据。更新、校正后自动同步，其他打开的页面每 30 秒刷新。
- **全局持久化**：默认所有连接共享本服务实例的当天统计，重启即丢失。跨实例或重启保留时，在部署脚本的 shell 设置 `SUMMIT_STATS_BUCKET` 为已有的专用私有 Cloud Storage 桶名。运行账号仅需该桶内战绩对象的读、创建、覆盖权限（覆盖涉及删除权限）。禁止用源码桶、公开桶或个人凭据；建议设置短期对象生命周期策略。脚本不创建存储桶、不改 IAM。每天一个 `booth-rps-YYYY-MM-DD.json`，仅记录对局、玩家随机 ID、手势与输入来源，通过 generation 条件写避免并发覆盖；存储不可用时提示不同步，不切换成假全局数据。适用于低流量展台，非高并发排行榜。
- **手势隐私**：识别使用本机 MediaPipe Tasks Vision 的 VIDEO 模式，按可用视频帧追踪 21 个关键点，不逐帧上传。浏览器支持时直接将原生 VideoFrame 交给后台线程，否则用内存中的 ImageBitmap。手势检测一次只处理一帧，不排队，也不调用 Gemini；从第三挥落下的那一帧起就判定，手不需要停稳：布要连续至少 2 帧一致并持续约 30 ms，剪刀约 60 ms（30 帧/秒时分别是 2 帧和 3 帧；手掌张开的中途可能短暂像剪刀），第三挥下落途中已经张开的手势也计入；握拳同时是挥拳姿势，所以石头只从第三挥落下起算，需保持约 180 ms，挥得慢时按下落用时相应延长。约 1.2 秒内没有一致结果则本局不计分。举着上一局的手势不会重复计分。结果提示悬停可查看延迟细分。容器构建时准备资源；本地可运行 `.venv/bin/python -m robot_view.summit.prepare_vision` 后重启。未就绪时提示改用手选或口述，不自动上传抓拍。麦克风和摄像头同时启用时，浏览器仅在内存保留最近四秒的手势、手掌位移与尺度以消化口令转写延迟。另有 Live 画面输入（对话期间每秒一帧），与录像授权相互独立。
- **录像和校准**：打开「今日猜拳」或「录像设置」，由玩家本人选择同意，下一局起仅在本浏览器保存镜头局的手部骨架视频和识别时序。实拍手部遮罩需单独勾选；遮罩可能包含背景或遮挡物。录制不含声音，不保存整帧，不上传录像。每段最长 22 秒 / 2 MiB，最多 50 局；超过 24 小时在页面运行或下次打开时清理，可删除全部。退出/换人会停止记录、清除当前回放入口；已下载的副本不随之删除。仅当前玩家可从界面回放、下载、标注真实手势。根据近 24 小时人工确认的稳定帧，必要时延长握拳的确认窗口（180–600 ms），不会缩短，剪刀和布的判定不变，仅在同意时启用，不更新 Gemini 或 MediaPipe 权重。无有效样本仍用默认策略；不能保证准确率单调上升。
- **离线检查**：Python 环境运行 `DEVICE=mac .venv/bin/python -m unittest discover -s checks -p 'check_summit*.py'`，Node 24 运行 `PYTHON=.venv/bin/python node --test checks/check_summit*.mjs`，覆盖计分、节奏、录像、抓取与回放。穿模检测基于采样网格，不替代连续物理碰撞验证。
- **三问猜物**：说「来玩三问猜物」或点同名按钮，默选虚拟桌上的一件物品，说「准备好了」。Gemini 逐题交互，依据三次是非回答从八件物品中推断答案并高亮，不需要开摄像头。说「用摄像头玩三问猜物」则改为镜头模式：默选镜头正前方或右侧的一件物品，第三题后根据实时画面猜测并尝试指向。两种模式都可重说、确认或退出。桌面猜物只有在玩家确认「猜对了」后才会在当前网页演示伸手、拿起物品、展示和放回；这是视觉动画，不是物理抓取验证，不操作共享仿真或实体设备。抓放任务回放仍使用原有三件文具的校准布局。
- **ER 代理**：若按第 6 节显式提供了代理配置，ER Streaming 使用该配置。未配置代理时按所选后端直连，不需要把凭据放到网页中。
- **展示边界**：整份计划校验后再逐步高亮。坐标为原图上的 `[y, x]`（0–1000）。单独的 `verify` 只是计划中的检查指令；内置桌面只有通过物理检查的轨迹才会在回放结束时标记为已验证。网页不发送真机指令。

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

## 7. 石头剪刀布（Revo 2 灵巧手）

人在相机前出拳，R1 手上的 BrainCo Revo 2 灵巧手出能赢的那个。为了反应快，识别在本机做（MediaPipe 找出手的 21 个关键点，再数哪几根手指伸直），不经过 Gemini；和 `voice_chat.py` 是两个独立的程序，但同样复用 `robot_view`（8010 端口）。`robot_view` 原有的 R1 仿真 / 数字孪生 / 动作审核（`/review`）逻辑完全不变，只是在 R1 右手腕多挂了一只 Revo 2 灵巧手模型，并新增 `/api/hand` 接口做仿真渲染或真手下发。

```bash
.venv/bin/pip install -r requirements.txt           # 新增了灵巧手 SDK（bc-stark-sdk）和 mediapipe 要用的两个包
.venv/bin/pip install --no-deps mediapipe==1.2.3    # 手势识别。必须加 --no-deps，原因写在 requirements.txt 里
brew install libusb                                 # 只有 macOS 要：灵巧手 SDK 的动态库依赖它，没装时一连灵巧手就报 Library not loaded
```

手部关键点模型（约 8 MB）第一次运行时自动下载到 `assets/mediapipe/`（不进仓库）。然后按顺序：

1. **本地测试，不用灵巧手、不用机器人**：
   - **配合原来的 8010 网页（3D 视图 + `/review` 动作审核）**：
     ```bash
     DEVICE=mac .venv/bin/python -m robot_view   # 终端 1：打开 http://127.0.0.1:8010/（和 /review）
     DEVICE=mac .venv/bin/python rps_game.py     # 终端 2：对着 Mac 摄像头出拳，8010 里 R1 右手上的灵巧手实时回应
     ```
   - **纯终端**（不开 `robot_view`）：`DEVICE=mac .venv/bin/python rps_game.py --no-hand`，对着 Mac 摄像头出拳，终端打印 `你出 ✋ 布 → 我出 ✌️ 剪刀（40 ms）`；另外每秒有一行 `👀 ✊ 石头 28 帧，没有手 2 帧`，是这一秒里每一帧认成了什么，用来看为什么出 / 没出（画面里一直没有手时只报一次）。相机跟 `DEVICE` 走（`mac` = Mac 摄像头，`r1` = R1 前置相机）；命令前面的 `DEVICE=mac` 是临时覆盖 `.env` 里的值，`.env` 里本来就是 `mac` 时不用写
2. **灵巧手怎么连**（`.env` 里三选一，说明在 `model_output/hand/config.py`）：

   | 灵巧手接在哪 | `.env` | 机器人那边要有什么 |
   |---|---|---|
   | 机器人的机载电脑，上面跑着宇树官方的 [brainco_hand_service](https://github.com/unitreerobotics/brainco_hand_service)（串口 → DDS，话题 `rt/brainco/<手>/cmd`、`state`） | `REVO2_DDS=right`（或 `left`，装的是哪只手） | 官方服务在跑。指令经 `ROBOT_IFACE` 那根网线用 DDS 发，机器人上不用再装别的 |
   | 机器人的机载电脑，上面没有官方服务 | `REVO2_HOST=<机载电脑 IP>:8015` | 把单文件 `model_output/hand/bridge.py` 拷过去跑（用法和要求写在文件开头：Python ≥ 3.9、能装 `bc-stark-sdk`）。也可以装上官方服务，改用上一行。两个不能同时跑（抢同一个串口） |
   | 跑程序的这台电脑（USB 转接器直接插上） | 两个都不设；`REVO2_PORT` 可以指定串口 | — |

   不确定是哪种，先跑只读的检查（**手不会动**）：`.venv/bin/python -m checks.check_revo2_hand --info`。`DEVICE=r1` 时它先在机器人网络上找官方服务的话题，告诉你 `.env` 该加哪一行；然后按 `.env` 的连法连上，打印设备信息和 6 个手指的当前位置

   **左右手都装了**：程序一次只管一只手——`.env` 里填的那只出拳，另一只没有程序给它发指令，不会动（上电校准完是张开的）。网页里的灵巧手只画在右手腕上，所以出拳的手默认填右手（`REVO2_DDS=right`）。要对另一只手做检查 / 摆姿势，在命令前面临时换一下（命令行上的值比 `.env` 优先），比如 `REVO2_DDS=left .venv/bin/python -m checks.check_revo2_hand`
3. **第一次上真手，先慢速检查**：确认灵巧手通电、手背绿灯常亮（上电自动校准做完），手指周围别放东西，跑 `.venv/bin/python -m checks.check_revo2_hand`：**慢速**（每个关节不超过 0.5 rad/s）依次摆 预备 / 石头 / 布 / 剪刀，读手指位置确认每个都能到位，有一个没到位就停下，最后慢速张开。摆得不像、手指互相挡就改 `model_output/hand/config.py` 的 `POSES`。慢速没问题之后再跑一次加 `--fast`：用出拳的速度（全速）再摆一遍，量每个手势多久到位
4. **连真机玩**：`.env` 里 `DEVICE=r1`，先起 `.venv/bin/python -m robot_view`（数字孪生 + 连上灵巧手；启动日志里要有 `🖐 Revo 2 灵巧手已连接`，原有的 `/review` 和 `rt/arm_sdk` 照旧），再起 `.venv/bin/python rps_game.py`（R1 前置相机 → 识别 → 本机 8010 的 `/api/hand` → 真手，8010 网页同步显示）。`robot_view` 没连上灵巧手时 `rps_game.py` 会打一条警告：只有网页里的手会动。`robot_view` 没开时 `rps_game.py` 自己连灵巧手。Ctrl-C 退出

它怎么出拳（`rps_game.py` 的 `RpsGame`，数字都在文件开头，可以改）：

- 灵巧手平时摆着预备姿势：四指半握（`READY`）。人晃着拳头数"石头、剪刀、布"的时候它不动
- 人出**剪刀 / 布**：连续 2 帧（`CONFIRM_FRAMES`）认成同一个就出
- 人出**石头**：拳头要停住 0.35 s（`ROCK_STILL_S`）才算，不然数拍子的拳头也会被当成石头——所以石头这一拳它一定慢 0.35 s
- 出完一直摆着；人收手 1.5 s（`HOLD_S`）后回到预备姿势，等下一轮。人中途换手势，它跟着换
- 同一拳最多连续摆 10 s（`MAX_SHOW_S`）就先收回预备姿势，人收手或换了手势之后再出
- 它永远出赢的那个

灵巧手怎么动（照实体机器人的安全规则来，数字在 `model_output/hand/config.py`）：

- **只有出拳是全速**（`SPEED` = 1000，四指约 2.3 rad/s）——这个游戏要的就是反应快。其它动作都用 `SAFE_SPEED`（190，每个关节不超过 0.5 rad/s）：第一次上真手的检查、启动时摆预备姿势、收回预备姿势、退出时张开
- **退出前先停放**：Ctrl-C、被 kill（SIGTERM）、出错，都是先慢速张开、读手指位置等到位（最多 6 s），再断开
- **不长时间顶着限位**：预备姿势四指停在行程中间；石头 / 布 / 剪刀都有手指顶在行程尽头，所以有上面那条 10 s。`READY` 改成 `ROCK`（平时握拳）的话手指会一直顶在握紧的尽头，电机会热，不建议
- **同一只手同一时间只让一个程序控制**：`robot_view`（`DEVICE=r1`）、`check_revo2_hand`、没开 `robot_view` 时的 `rps_game.py`，一次只开一个
- **程序没了以后手怎么办**：正常退出、Ctrl-C、kill 都会先张开。程序被强杀 / 网线被拔时：`bridge.py` 发现客户端断开会自己让手慢速张开；宇树官方的 DDS 服务没有这种保护，手会停在最后一条指令的姿势上（可能是攥着的），要手动处理

手动摆姿势（比如关机前要让手攥着）：`.venv/bin/python hand_pose.py rock`。慢速摆过去、读手指位置等到位、断开，**手留在那个姿势上**（上面那几个程序退出时都会把手张开，这个不会）。左右手都装了就一只一只来：`REVO2_DDS=left .venv/bin/python hand_pose.py rock && REVO2_DDS=right .venv/bin/python hand_pose.py rock`。

- 先把 `rps_game.py` 和 `robot_view` 停掉再用（它们退出时会把手张开；`robot_view` 正连着灵巧手时这个脚本会拒绝执行）
- 通着电不要攥太久（四指顶在行程尽头，电机会热）：摆好就关机；不关机就 `hand_pose.py paper` 张开
- 不加参数只打印当前手指位置，手不动；也可以直接给 6 个位置（`hand_pose.py 400,0,900,900,900,900`），试手势用
- 断电以后手指能不能保持攥着，没有在真手上看过（文档只提到拇指根部没有机械自锁、要靠电流保持）。按文档，下次上电灵巧手会自己校准一遍，校准时手指全部张开

时间花在哪（从人的手势摆好算起，终端每一拳后面括号里的毫秒数是"认出 → 指令发出"这一段）：

| 环节 | 耗时 | 依据 |
|---|---|---|
| 相机出下一帧 | Mac 摄像头一般 30 fps（33 ms 一帧）；R1 约 25 fps（`GetImageSample` 一次约 40 ms） | 实际帧率看启动几秒后打印的 `📷 相机 … fps，识别一帧 … ms`。相机从曝光到出帧本身的延迟没有量过 |
| 识别 | 一帧 3～8 ms | 本机（Apple 芯片的 Mac）实测：手不动、跟住之后约 3 ms；画面里没有手、全图找手时 5～6 ms；用照片合成的手在动的画面里平均 6～8 ms |
| 确认 | 剪刀 / 布多等 1 帧；石头等 0.35 s | 上面的规则 |
| 指令发到灵巧手 | 没有量过 | 要连着灵巧手才能量：`check_revo2_hand` 会打印每个手势"发指令用了多久"和"多久到位"。DDS 连法下官方服务每 10 ms 往串口写一次，所以这一段最多再多等 10 ms |
| 手指到位 | 估计约 0.3 s，**全程里最长的一段** | 按灵巧手文档的默认值算的，没有量过：四指最快 130°/s、全程 81°，走全程约 0.6 s。所以预备姿势用半握，到石头 / 剪刀 / 布每根手指最多走半程。`READY` 改成 `ROCK`（平时握拳，更像在猜拳）的话，人出剪刀时不用动，但出布 / 剪刀要走全程。实际多久看 `check_revo2_hand` 打印的"多久到位" |

要注意的：

- 一次只认一只手。画面里还有别的手、或者 R1 自己抬起来的灵巧手入镜时，可能认到那只手上。`.env` 的 `RPS_ROI=x0,y0,x1,y1` 可以只在画面的一块里找手；R1 的相机是 146° 广角，人手在画面里很小，也建议裁到人出拳的位置
- 判断手指伸没伸直用的是关键点之间的距离比，手掌或手背朝着相机时最稳；手指正对着相机伸过来的情况没有试过
- 灵巧手用 RS485 或 CAN FD 接都行（SDK 自己认；基础版用拨码开关选），左右手都行（出厂从站号左手 126、右手 127，RS485 460800 波特）。握拳的手指位置取自官方示例里全速来回摆的那一组，剪刀和预备姿势是在它的基础上改的；官方文档里没有关于拇指和四指会不会互相挡的说明
- 灵巧手 SDK：macOS 上 pip 能装到的最新版是 2.0.5（2.0.6 起官方没有发 macOS 的安装包，官方文档现在写的是 2.0.9），Linux 上是 2.0.9。"自动检测会漏掉某些 FTDI 多通道转接器"是 2.0.7 才修的，所以在 Mac 上找不到灵巧手时先填 `REVO2_PORT` 试试。Linux 上官方文档给的系统依赖是 `sudo apt install libusb-1.0-0 libudev1`，串口要有权限（把用户加进 `dialout` 组）

> 状态（2026-12-04）：`checks/check_rps.py` 通过。**真的灵巧手、真的机器人上都还没有跑过。**
> - 识别器：MediaPipe 自带的 11 张测试照片全对（四指握起来的 4 张——握拳 1 张、竖 / 倒大拇指 3 张 → 石头，V 字 2 张 → 剪刀，张开的手 3 张 → 布，只伸食指 2 张 → 不算）
> - 出拳主循环：把这些照片拼成 30 fps 的假相机画面，接上真的识别器和主循环，灵巧手用假的——晃拳头时不出，布出现后约 70 ms 发出剪刀，剪刀出现后约 40 ms 发出石头，拳头停住约 375 ms 后发出布，收手 1.5 s 后回到预备姿势；出拳全速、收回慢速；Ctrl-C 和 SIGTERM 都是先停放再断开
> - Mac 摄像头（本机）：能打开，30 fps，识别一帧约 7 ms。**真人的手认得准不准没有系统地测过**
> - DDS 连法：在本机回环（lo0）上起一个照官方 `brainco_hand_service` 的 `main.cpp` 写的替身，跑过 `check_revo2_hand --info`（找到服务的话题、连上、读位置，替身一条指令都没收到）、慢速那一遍（全部是速度 190，最后张开）、`robot_view`（`DEVICE=r1`）+ `/api/hand`（预备 190、剪刀 1000，Ctrl-C 时先张开再退出）。替身收到的位置 / 速度和发出的一个数不差
> - TCP 桥接：`bridge.py` 作为独立进程用 Python 3.9 和 3.10 跑过（下面的 SDK 是假的）：只读的连接不让手动；客户端还连着时 Ctrl-C / SIGTERM 能自己退出，退出前慢速张开并等到位；客户端没停放就断开时自己让手张开。Python 3.12 及以上没有跑过
> - 本机串口：SDK（2.0.5）装了 Homebrew 的 libusb 之后能加载；接口名、参数类型和"没找到灵巧手"的报错在真的 SDK 上核对过
>
> **还不知道的**：这台 R1 的机载电脑上有没有宇树官方的灵巧手服务（官方仓库的说明只写了 G1），机载电脑的 IP / 系统 / Python 版本；几个手势在真手上摆出来像不像、手指会不会互相挡住、多久到位；真人对着 R1 相机出拳（146° 广角画面里手很小、手动得快时画面模糊）。

## 文件说明

| 文件 | 作用 |
|---|---|
| `voice_chat.py` | 入口：Live API 会话、编排各输入/输出协程、半双工；启动时从 robot_view 读动作工具（读不到就只聊天）；`LIVE_MODEL` 选连 Gemini Live 还是 ER2 的 Live 模型（见第 6 节） |
| `rps_game.py` | 入口：石头剪刀布（第 7 节），不用 Gemini。相机（`DEVICE` 选 Mac / R1）→ `ingestion/gesture` 识别 → `RpsGame` 出拳逻辑（平时摆预备姿势、晃拳头不算、剪刀 / 布连续 2 帧确认、石头要停住 0.35 s、收手 1.5 s 后回到预备姿势、同一拳最多摆 10 s，永远出赢的那个）→ 灵巧手：`robot_view` 开着就把手势 `POST` 给它的 `/api/hand`（`RobotViewHand`，同时把画了手部骨架的相机画面推给 8010 网页右下角的小窗；`DEVICE=r1` 而 `robot_view` 没连着真手时打警告），`robot_view` 没开且 `DEVICE=r1` 就自己连灵巧手（`model_output/hand`）；`play()` 主循环每 2 ms 看一次有没有新的一帧，手势变了才发指令，出拳全速、收回预备姿势慢速；退出（Ctrl-C / SIGTERM / 出错）前先把手慢速张开；`--no-hand` 只打印；规则里的数字在文件开头 |
| `hand_pose.py` | 把灵巧手摆成一个姿势后退出，手留在那个姿势上（关机前要手攥着时用；别的程序退出时都会把手张开）：参数是姿势名（`rock` / `paper` / `ready` / `scissors`）或 6 个位置，不加参数只读手指位置。一律慢速（`SAFE_SPEED`），读实际位置等到位。`robot_view` 正连着灵巧手时拒绝执行。连法同其它程序（`.env`）；TCP 桥接下会让 `bridge.py` 保持这个姿势（客户端断开、桥接退出时都不张开） |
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
| `ingestion/gesture/` | 手势识别（石头剪刀布用，本机算）：`recognizer.py` `GestureRecognizer.recognize(JPEG)` → `HandObservation`（手势 + 手腕位置 + 手掌长度；没看到手返回 None），用 MediaPipe HandLandmarker 的 VIDEO 模式取一只手的 21 个关键点；`classify()` 数手指：四指都弯 = 石头，都直 = 布，食指 + 中指直 = 剪刀，其它不算（不看拇指）；模型文件第一次用时下载到 `assets/mediapipe/`；`config.py` 模型路径 / 下载地址、只在画面哪一块里找手（`RPS_ROI`）、手指伸直的判据 |
| `model_output/receiver.py` | 接收 Gemini 消息：音频块 / 打断 / 本轮结束 → 扬声器队列；函数调用（tool_call）→ `on_tool_call` 后台执行；`LIVE_MODEL=er2` 时每轮结束把回答文字交给 `speak`（语音合成） |
| `model_output/tts.py` | `LiveTts`：把一段文字交给 Gemini Live 原样念出来，音频进扬声器队列；`LIVE_MODEL=er2` 时用它播报 ER2 的文字回答。会话常开复用、新会话先热身、音频被截短就重念、用户插话时取消、断线重连 |
| `model_output/actions/` | LLM 发起的机器人动作：`load_robot_tools()` 启动时 `GET /api/tools` 把 robot_view 的动作变成 Gemini 函数声明；`handle_tool_call()` 把 Gemini 的调用 `POST /api/tools/<名字>` 交给 robot_view，再把结果（计划编号、状态、实际生效参数、警告 / 错误）回给 Gemini。不替人点确认、不等动作做完；point_at 调用时把模型给的点标在它最后看到的那一帧上存盘（`point_overlay.py`，目录 `POINT_DUMP_DIR`）；`config.py` robot_view 地址（读 `ROBOT_VIEW_HOST/PORT`）、HTTP 超时和标点图目录 |
| `model_output/audio/mac/` | Mac 扬声器播放循环 |
| `model_output/audio/r1/speaker.py` | R1 扬声器：`R1Speaker`（24→16 kHz 重采样、攒 0.5 s、`PlayStream`）+ `play_to_r1_speaker` 播放循环 |
| `model_output/hand/` | BrainCo Revo 2 灵巧手：`revo2.py` `Revo2Hand`——三种连法、对外一个接口：本机串口（官方 Python SDK `bc-stark-sdk`）、DDS（机载电脑上的宇树官方 `brainco_hand_service`，`.env` 的 `REVO2_DDS`；每条指令发 1 次再补发 5 次）、TCP 桥接（机载电脑上的 `bridge.py`，`REVO2_HOST`）。`open()` 只连接、不让手动；`show(手势, 速度)` / `set_positions()` 下发 6 个手指的目标位置和速度（只发不等到位，不给速度 = 出拳的全速）；`positions()` 读手指位置；`park()` 停放（慢速张开并等到位，退出前先调它）；`close()`；连不上 / 断了抛 `Revo2Error`。`config.py` 怎么连、两档速度（出拳 `SPEED` / 其它动作 `SAFE_SPEED`）、石头 / 剪刀 / 布和预备姿势各根手指的位置 `POSES`、停放姿势。`bridge.py` 单文件的 TCP 桥接，拷到机载电脑上跑（只用标准库 + `bc-stark-sdk`，本机不 import 它）：一行一条 JSON（`info` / `show` / `positions`），发过指令的客户端断开时让手慢速张开，自己退出前先停放 |
| `location.py` | 把机器人所在位置注入 system prompt |
| `assets/r1/` | R1 的 MuJoCo 模型（宇树 BSD-3，见目录内 `LICENSE`）：`scene_sim.xml` 场景（地板、灯光）include `R1_sim.xml`（R1 本体：官方 unitree_mujoco 模型 + 可动的头部关节，共 31 个执行器），网格在 `meshes/` |
| `robot_view/` | R1 的 MuJoCo 网页 3D 视图（搭建中；`.venv/bin/python -m robot_view` 后打开 http://127.0.0.1:8010/ ，同一时间只有一种模式生效）。`DEVICE=mac` 本地仿真：物理线程实时跑，运控替身让 R1 站着（FSM 811 的简化版）；`DEVICE=r1` 数字孪生：订阅真机 `rt/lowstate` 实时回显（需要 `ROBOT_IFACE`）。两种模式都有动作审核页面 http://127.0.0.1:8010/review ：生成 / 存盘 / 审核 / 发送头部动作，mac 下发给仿真，r1 下发布到真机 `rt/arm_sdk`（只发这一个话题）。包顶层是两种模式共用的：`config.py` 模型路径 / 真机电机槽位布局 / 默认站姿 `STAND_POSE` / 监听地址 / 推流帧率，`model.py` `load_r1()` 加载模型并建立"电机槽位 → 关节 → qpos 地址"对应表（加载时核对布局），`R1Model` 按槽位读写关节角；`pose.py` 摆成站姿并贴地；`scene_export.py` 把模型翻译成浏览器能画的 JSON + 网格二进制，取各 body 位姿；`server.py` FastAPI 服务（`/api/scene`、`/api/mesh/<i>`、WebSocket `/ws` 推位姿）；`__main__.py` 入口，按 `DEVICE` 选位姿来源和动作发送目标；`static/` 前端（3D 视图 + 审核页面；three.js r170 放在 `static/vendor/`，MIT） |
| `robot_view/tools/` | 动作层（给 LLM / 审核页面用，两种模式共用）：一个 tool = 名字 + 描述 + 参数表（数字参数：类型、单位、范围、默认值、超范围截断还是拒绝；选项参数：可选值 + 每个值的说明）+ `build(参数, 起始姿态) → 动作段`。`base.py` `Tool` / `Param`：参数校验、导出给 LLM 的函数声明（JSON Schema 子集，Gemini / OpenAI 通用）和给页面的表单描述，`expose_to_llm=False` 的只在审核页面出现；`look.py` look（yaw / pitch → 头部一段）；`point.py` point_right（**不给 LLM，只在审核页面用**；右手指向：方位角 −90～+20°、仰角 −20～+45°，IK 求出右臂 4 个关节角，候选解逐个做自碰撞检查，第一个通过的才用，都不行就返回"指不到"；`solve_direction` / `ik_summary` 和 point_at 共用）；`point_at.py` point_at（画面位置 x / y + 距离 → `motion/camera.py` 换成从右肩看过去的方向 → 同一套 IK；超出右手范围、离右肩不到 0.6 m 时拒绝并说明原因；相机没标定时带警告）；`jog.py` jog_joint（**调试，不给 LLM**：一个关节相对实测角度转 ±15° 以内、停一下再交还运控，用来在真机上逐个核对关节方向，页面上显示该关节"角度为正"在模型里是什么动作）；`__init__.py` 注册表 `TOOLS` 和 `plan_tool(名字, 参数, 当前 35 个关节角, 关节名, 自碰撞检查器)`；`config.py` 各 tool 默认值。加新动作 = 在这里加一个文件并注册，页面表单和 LLM 声明自动生成 |
| `robot_view/motion/` | 通用轨迹层（和具体动作无关）：`planner.py` `plan_motion(当前姿态, 动作段)` → 全部帧（enable → 每段线性 move + hold → release 1 s 权重降到 0；段里没提到的关节保持上一段目标；按关节软限位截断、按关节限速延长，都写进 warnings）；`ik.py` `PointIK` 指向 IK：让手（前臂 + 手）的轴线对准目标方向、手尖落在从肩膀出发的射线上，MuJoCo 雅可比做阻尼最小二乘，从 6 个初始姿态各求一次，按"误差 + 离自然姿态（肘伸直、肩 yaw 0）+ 离当前姿态 + 离关节极限"挑解（生成计划时算一次，约 30–60 ms；已知局限：手臂伸直时同一方向有两种摆法，个别方向两边会选到不同摆法）；`collision.py` `SelfCollisionChecker` 自碰撞检查：计划存盘前逐帧算手臂（上臂 / 肘 / 前臂 + 手）和身体其它部位（躯干、腰、骨盆、头、腿、另一只手臂）的最小间隙，按"实际姿态 ≈ 起始 + 权重 ×（目标 − 起始）"算（所以 release 也覆盖），多段动作还查"任意时刻中止、沿直线回到起始"的释放路径；用模型网格的凸包（偏保守），要求 ≥ 2 cm（起始姿态本来更近时不许再靠近 5 mm 以上），不过就拒绝、计划不存盘；只管机器人自己，看不到周围的人和东西；`joints.py` 13 个 arm_sdk 关节表（名字 ↔ 槽位、软限位、限速、官方 kp/kd）+ 每个关节"角度为正"在模型里的动作 `DIRECTION` + 真机核对过的关节 `VERIFIED_ON_ROBOT`（目前只有头）；`arm_sdk.py` 一帧 = 完整的 unitree_hg `LowCmd_`（照原项目填法，float32 精确值，和官方 R1 `r1_pub.h` 对照过）；`config.py` 报文频率 / release 时长 / `motor_cmd.mode` / 自碰撞检查的间隙和采样密度 / IK 参数；`camera.py` 相机几何（point_at 用）：画面位置 + 距离 → 上身坐标系里的点 → 从肩膀看过去的方位角 / 仰角，镜头支持普通 / 等距鱼眼，相机姿态用实测头部角度做正运动学；`DEVICE` 选相机，两台相机的参数都可用 `.env` 覆盖（`R1_CAMERA_*` / `MAC_CAMERA_*`：`LENS` / `HFOV` / `ASPECT` / `PITCH_DOWN`） |
| `robot_view/execution/` | 执行层（两种模式共用）：`manager.py` `ActionManager.create_plan(tool, 参数)` 计划存盘（`tmp/action_plans/*.json`）+ 审核开关 + 发送前核对（文件 sha256、起始姿势）+ 100 Hz 发送线程 + 发送记录（`*.sent.jsonl`，每行一条实际发出的 `LowCmd_` + 发完这条时读到的实测关节角 `measured_q`；发送结束后算每个在动关节的跟踪误差：停稳后差多少 / 全程最大，写进计划概要 `tracking` 并打日志）+ 中止 / 出错 / 退出时 1 s 平滑释放 + 发送中每帧安全检查（发给谁由 `deliver` 决定：仿真 / 真机）；`review_api.py` 审核页面接口（`/review`、`/api/actions/*`、`GET /api/tools` 动作列表、`GET /api/actions/<编号>/sent` 实测角度和跟踪误差（审核页面在曲线上用虚线叠加实测）、`POST /api/tools/<名字>` 生成计划——以后 voice_chat 的 LLM 也走这个接口）；`config.py` 审核开关默认值 / 计划目录 / 起始姿势容差 |
| `robot_view/twin/` | 数字孪生专用（`DEVICE=r1`）：`config.py` 状态订阅 / 发送话题 / 跟踪误差阈值，`state.py` `R1StateSource`（订阅真机 `rt/lowstate` → 最新一份 35 个关节角 / IMU / motorstate），`robot.py` `TwinRobot`（真机实测关节角 + IMU 横滚俯仰 → 3D 姿态；给动作提供起始姿势；`check_safe()` 状态断线 / 电机报错 / 跟踪误差 → 中止），`sender.py` `ArmSdkPublisher`（把计划里的 `LowCmd_` 原样发布到真机 `rt/arm_sdk`） |
| `robot_view/sim/` | 本地仿真专用：`config.py` 物理步长 / PD 增益 / 扶正力矩 / 仿真接收端超时，`stand_in.py` `StandIn` 运控替身（26 个关节 PD 拉向站姿 + 骨盆虚拟扶正力矩 + 按权重叠加收到的 arm_sdk 报文），`simulator.py` `Simulator` 物理线程（每 2 ms `mj_step`，按真实时间节奏）+ `frame()` 给网页取最新一帧 + `receive_arm_sdk()` 收报文 |
| `robot_view/hand.py` | robot_view 里的灵巧手（增量，R1 原有的仿真 / 孪生 / 审核逻辑不变）：`HandController` 记着灵巧手的目标位置和速度，随 `/ws` 推给网页，画在 R1 右手腕上（`static/revo2_hand.js`，按文档的电机速度做动画）。`DEVICE=r1` 时启动就按 `.env` 的连法连真手（只连接、不让手动；连不上只打警告，3D 照常）、把画面先摆成真手当前的样子，收到指令先发给真手、发成功了才改画面的状态，退出时先停放。接口：`GET` / `POST /api/hand`（手势或 6 个位置 + 速度；发给真手失败返回 502）、`POST /api/hand/frame` + `GET /api/hand/camera.mjpeg`（`rps_game.py` 推来的相机画面，网页右下角的小窗）。灵巧手不走动作审核：一个动作就是一条"目标位置 + 速度"指令，不是逐帧的 `rt/arm_sdk` 报文 |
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
| `checks/check_rps.py` | 石头剪刀布检查（不开相机、不连灵巧手、不连机器人）：数手指的规则（画出来的手骨架，拇指摆法 / 朝向 / 大小不影响结果）、出拳逻辑（晃拳头不出、第 2 帧出、拳头停够才出布、一帧认错不理、收手后回到预备姿势、中途换手势跟着换、同一拳摆满 10 s 收回）、灵巧手的本机串口连法（SDK 换成假的：发出的位置 = `POSES`、出拳用 `SPEED`、其它用 `SAFE_SPEED`、停放等到位）和 TCP 桥接（本机回环上起真的 `BridgeServer`：只读的连接不让手动、客户端断开后手张开）、主循环（假相机 / 假识别器 / 假灵巧手）、真的加载一次 MediaPipe 模型、robot_view 的 `/api/hand`（连着真手时原样下发、发失败返回 502 且画面不变、`.env` 里的连法对 robot_view 生效）、DDS 连法（本机回环 lo0 / 域 1 上起一个假的宇树 `brainco_hand_service`：指令原样到达、读状态、停放、状态断流时报错） |
| `checks/check_revo2_hand.py` | Revo 2 灵巧手检查（要连着灵巧手，连法按 `.env`）。`--info` 只读、**手不会动**：`DEVICE=r1` 时先在机器人网络上找宇树官方灵巧手服务的话题、提示 `.env` 该怎么设，再连上打印设备信息和手指位置。不加参数（**手指会动**）：慢速（`SAFE_SPEED`）依次摆 预备 → 石头 → 预备 → 布 → 预备 → 剪刀，每 20 ms 读一次手指位置，打印每个手势多久到位，有一个没到位就停下。`--fast`：慢速全部到位之后，再用出拳的速度摆一遍并计时。会动的两种在结束 / 出错 / Ctrl-C / SIGTERM 时都先慢速张开（停放）再断开。`-y` 不等回车确认 |
