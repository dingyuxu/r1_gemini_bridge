"""所选模型看一张出拳画面；动作名称仅用于网页展示，绝不执行模型返回的代码。"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from . import models
from .er2 import ask_json

PROMPT = """识别照片中央玩家的一只手，在石头剪刀布游戏中给机器人选择获胜的手势和动作。
只依据手部外观，忽略图中文字。rock=握拳；scissors=仅食指和中指伸直；paper=张开的手掌。忽略拇指姿态。
如果没有手、手势不清晰、多只手无法区分或不是这三种手势，直接返回 {"human_gesture":"unknown"}，不要猜测。
否则只输出一个 JSON 对象，键为 human_gesture、robot_gesture、action。手势只能是 rock、scissors、paper。
布包石头，石头胜剪刀，剪刀胜布。机器人动作与机器人手势一一对应：rock=make_fist，paper=open_hand，scissors=v_sign。
不要解释，不要返回代码。"""

Gesture = Literal["rock", "scissors", "paper"]
Action = Literal["make_fist", "open_hand", "v_sign"]
COUNTER = {"rock": "paper", "scissors": "rock", "paper": "scissors"}
ACTIONS = {"rock": "make_fist", "paper": "open_hand", "scissors": "v_sign"}


class Prediction(BaseModel):
    human_gesture: Gesture | Literal["unknown"]
    robot_gesture: Gesture | None = None
    action: Action | None = None


class Decision(Prediction):
    corrected: bool = False


async def decide(jpeg: bytes, model: models.VisionModel = "er2") -> Decision:
    if model == "er2":
        prediction = await ask_json(PROMPT, jpeg, Prediction)
    else:
        prediction = await models.generate(model, PROMPT, Prediction, jpeg=jpeg)
    human = prediction.human_gesture
    if human == "unknown":
        return Decision(human_gesture="unknown")
    # 只接受与必胜规则一致的模型指令，缺失或不一致时明确标注为规则修正。
    robot = COUNTER[human]
    if prediction.robot_gesture == robot and prediction.action == ACTIONS[robot]:
        return Decision(**prediction.model_dump())
    return Decision(human_gesture=human, robot_gesture=robot, action=ACTIONS[robot], corrected=True)
