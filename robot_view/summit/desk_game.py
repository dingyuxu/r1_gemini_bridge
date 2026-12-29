"""Virtual desktop for three questions. The calibrated pick-and-place layout is separate."""
from __future__ import annotations

from math import cos, sin

# ID → label, color, size (m), centre (m), yaw (rad). Only visual props, never motion targets.
ITEMS = {
    'plant': ('绿色盆栽', '#279452', (.125, .125, .155), (.370, -.438), 0),
    'cup': ('绿色马克杯', '#13a46c', (.090, .090, .101), (.382, -.217), 1.48),
    # Leave an approach lane for the wrist when reaching over the tall bottle.
    'bottle': ('蓝色水瓶', '#3789ed', (.076, .076, .174), (.335, -.089), 0),
    'gift': ('紫色礼盒', '#9757e9', (.114, .114, .113), (.385, .171), .10),
    'eraser': ('粉色橡皮', '#ff729c', (.084, .044, .028), (.591, -.410), 1.28),
    'pen': ('蓝色笔', '#185fea', (.159, .019, .019), (.585, -.224), 1.12),
    'ball': ('橙色篮球', '#ee721d', (.104, .104, .104), (.590, -.033), -.38),
    'book': ('黄色笔记本', '#ffcb24', (.186, .135, .020), (.575, .163), .04),
}

# A path appends one bit per answer. Every question splits its candidates evenly.
QUESTIONS = {
    '': '它的主色是蓝色或者绿色吗？',
    '1': '它是用来喝水或装饮料的吗？',
    '11': '它有一个能用手指勾住的杯把吗？',
    '10': '它有叶子吗？',
    '0': '它是文具吗？',
    '01': '它能一页一页地翻开吗？',
    '00': '它可以像球一样滚动和弹跳吗？',
}
ANSWERS = {'111': 'cup', '110': 'bottle', '101': 'plant', '100': 'pen',
           '011': 'book', '010': 'eraser', '001': 'ball', '000': 'gift'}


def layout(sample: dict) -> dict:
    table = sample['table']
    surface = table['pos'][2] + table['size'][2] / 2
    objects, poses = [], {}
    for key, (label, color, size, xy, yaw) in ITEMS.items():
        objects.append({'id': key, 'label': label, 'color': color, 'size': size})
        poses[key] = [*xy, surface + size[2] / 2, cos(yaw / 2), 0, 0, sin(yaw / 2)]
    return {'table': table, 'objects': objects, 'poses': poses, 'sample': sample}


def instruction(stage: str | None, path: str, event: str) -> str:
    if stage is None:
        if event == 'stop':
            return '已退出桌面猜物，简短回应。'
        if event == 'yes':
            label = ITEMS[ANSWERS[path]][0]
            return f'玩家确认猜对了。网页将演示拿起{label}，自然地邀请玩家看一下，不声称已经拿到，不再调用工具。'
        return '玩家说猜错了，请他揭晓答案吧。'
    if stage == 'ready':
        return '请玩家从屏幕桌上的八件物品中默选一件，选好说“准备好了”。不用开摄像头，不要提前问第一题。'
    if stage == 'verdict':
        label = ITEMS[ANSWERS[path]][0]
        return f'桌面已标出{label}。说出你的猜测“{label}”，问是否猜对，不要调用动作工具。'
    return f'第 {len(path)+1} 问，只问这一题，保持判断条件和肯否方向不变：{QUESTIONS[path]}等玩家回答，不要透露候选或答案。'
