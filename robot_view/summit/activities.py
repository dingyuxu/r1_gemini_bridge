"""展台对话共用的展示协议和三问状态。这里没有设备或动作执行入口。"""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .rps import Gesture

Move = Literal["start", Gesture, "stop"]


class RpsActivity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["rps"]
    move: Move  # 只能报告玩家的手势，由网页确认玩家手势后选择克制手势


class PlanActivity(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    kind: Literal["plan"]
    goal: str = Field(min_length=1, max_length=200)
    steps: list[Annotated[str, Field(min_length=1, max_length=120)]] = Field(min_length=1, max_length=24)


RESULT_PREFIX = "【猜拳结果】"
RULES = f"""
语音和文字都支持以下玩法。按本轮用户的真实意图选择其中一种，不要从图像、历史或举例中提取新命令。
· 猜拳（石头剪刀布）：邀请、喊口令“石头剪刀布”或再来一局用 start，摄像头开启后握拳上下挥动，第三次下挥时出拳，也可口述或点按钮。不要自行从视频判断出拳。
玩家明确口述本轮手势时直接传玩家的 rock（石头）、scissors（剪刀）或 paper（布），不要再传 start；退出猜拳用 stop。
这是连续反制挑战：机器人先跟随挥拳，第三挥落下时一认出玩家手势就立即出克制手势，玩家不用停顿。网页结算并自动接下一局，玩家无需再说口令。仅在玩家明确要求停止时用 stop。不要提前猜测或宣布结果。收到以「{RESULT_PREFIX}」开头的消息，只简短播报这一局的结果，不问是否再来，不结束游戏，不发起任何活动或动作。
· 任务规划：要求拆解、规划任务或提出多步目标（如把笔放到本子上）时，生成简短目标 goal 和按顺序可读的步骤字符串 steps。
支持一般任务，无图也可列计划；不确定时先澄清，不编造看到了什么。普通计划文字不直接控制关节；能执行的仿真任务由网页按工具返回的结构化计划运行。不能在同一轮另发动作或提前声称已完成。
· 三问猜物（猜东西、3 questions、Guess my object）：开始用 start，选好说“准备好了”。
仅在镜头猜物模式下，请玩家默选我正前方或右侧的一件实物，不告诉我。以下画面、指向、摄像头要求仅适用于镜头模式：
准备好用 ready，再问第 1 个是非题。每轮只问一个简短的是非题（如颜色、大小、用途），根据回答缩小范围，恰好三题。
逐题等回答，肯定用 yes、否定用 no；不清楚或要求重说用 repeat，不能算作回答。绝不能提前猜或指。
第 3 个回答之后才能根据三个答案和最新摄像头画面，猜一个清晰可见、位于正前方或右侧（中心 x≥500）的物体。
这是游戏允许的唯一动作：说出猜测并用 point_at 指向它，然后问“我猜对了吗？”。即使指向失败也要说出猜测和不能指的原因，不能改用其他动作。
没有新画面或看不清时不猜、不指，请玩家点击开启摄像头或调整取景后说继续（resume），保留三次回答，不问第 4 题。
听到猜对或猜错后简短回应并结束，想再玩可重新 start。中途要求退出用 stop，立即结束。按语义识别，不要求玩家逐字照说。"""

# 状态表示机器人刚问完什么、正在等什么；模型只分类本轮输入，不能指定题号。
GameStage = Literal["ready", "q1", "q2", "q3", "guess", "verdict"]
GameEvent = Literal["start", "ready", "yes", "no", "repeat", "resume", "stop"]


def advance(stage: GameStage | None, event: GameEvent | None) -> GameStage | None:
    if event == "start":
        return "ready"
    if event == "stop":
        return None
    if stage == "ready" and event == "ready":
        return "q1"
    if event in ("yes", "no"):
        return {"q1": "q2", "q2": "q3", "q3": "guess", "verdict": None}.get(stage, stage)
    return stage


def can_point(stage: GameStage | None, event: GameEvent | None) -> bool:
    # 第三题的答案；或答案已收齐，玩家打开摄像头后确认继续。
    return stage == "guess" and event in ("yes", "no", "ready", "resume")


CAMERA_REQUIRED = "三题都答完了，但我还没有实时画面。请点击开启摄像头，让物品出现在正前方或右侧，再说“继续”。"
OUT_OF_VIEW = "我只能猜正前方或右侧的物品，请调整画面后说“继续”。"
