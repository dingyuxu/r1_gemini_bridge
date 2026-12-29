"""Compile virtual desk requests into bounded operations, not free-form model code."""
from __future__ import annotations

from dataclasses import dataclass, replace
import re

from .desk_game import ITEMS

DESTINATIONS = ('floor', 'table', 'show', 'book')
STATIONERY = ('pen', 'eraser')
_ALIASES = {**{spec[0]: key for key, spec in ITEMS.items()},
            '篮球': 'ball', '球': 'ball', '杯子': 'cup', '马克杯': 'cup', '水杯': 'cup',
            '水瓶': 'bottle', '瓶子': 'bottle', '笔': 'pen', '蓝笔': 'pen', '圆珠笔': 'pen',
            '橡皮': 'eraser', '橡皮擦': 'eraser', '本子': 'book', '笔记本': 'book',
            '礼盒': 'gift', '礼物': 'gift', '盒子': 'gift', '盆栽': 'plant', '绿植': 'plant'}
_ITEM = r'(?:桌子?上|地面上|地上|桌面上?)?的?(?:这|那|一)?(?:个|支|只|块|本|盆|颗)?(' + '|'.join(_ALIASES) + r'|它)'
_NOTEBOOK = re.compile(
    r'(?:把|将)?' + _ITEM + r'(?:拿起(?:来)?|夹起(?:来)?|抓起(?:来)?)?(?:然后|再)?'
    r'(?:放置?|移动?|拿|搁|摆|挪)(?:到|在|至|上|于)?(?:这|那|一)?(?:个|本)?'
    r'(?:黄色?的?)?(?:笔记本|本子|笔记簿)(?:的?封面)?(?:上面?|上去)?(?:吧|一下)?')
_PLACE = re.compile(r'(?:把|将)?' + _ITEM + r'(?:拿起(?:来)?(?:然后|再)?|抓起(?:来)?(?:然后|再)?)?(?:放|移|拿|搬|挪|送)(?:置)?(?:到|在|回|回到|至)?(地上|地面|地板|桌子上|桌面|桌上|原位|原处)(?:上|面|去|吧|一下)*')
_SHOW = re.compile(r'(?:(?:拿起|举起|抓起|展示|抬起)' + _ITEM + r'|(?:把|将)?' + _ITEM + r'(?:举|抓|拿|抬)起(?:来)?)(?:给我看|看看|吧|一下)*')
_RESUME = re.compile(r'(?:那|现在|好|好的)?(?:你|就|你就)?(?:帮我)?(?:按(?:照)?(?:刚才|上面)?的?计划)?(?:执行|做|动手|开始|试)(?:起来|一下|一次|一遍|一做|一试|吧|啊|呀|它|这个计划|刚才的计划)*')
_PREVIEW = re.compile(r'只(?:要|用|需)?(?:规划|计划|列|展示|说)|(?:先|暂时)?(?:别|不要|不必|不用|不)(?:执行|动手|动|操作)|怎么|如何|步骤|先规划|先计划')


@dataclass(frozen=True)
class Task:
    item: str
    destination: str
    preview: bool = False

    def program(self, number: int) -> dict:
        label = ITEMS[self.item][0]
        if self.destination == 'book':
            # Use the calibrated, verified two-world MuJoCo rollout, not a generic drop.
            if self.item not in STATIONERY:
                raise ValueError('只有蓝笔和橡皮有放到本子上的轨迹')
            return {'kind':'plan', 'id':number, 'item':self.item, 'destination':'book',
                    'preview':self.preview, 'goal':f'把{label}放到黄色笔记本上'}
        goal = {'floor': f'把{label}放到地上', 'table': f'把{label}放回桌面',
                'show': f'拿起{label}展示'}[self.destination]
        destination = '桌外的地面' if self.destination == 'floor' else '桌面原位'
        ops = [('locate', f'定位{label}'), ('grasp', '伸手并合拢手指'), ('lift', f'提起{label}')]
        if self.destination == 'show':
            ops += [('show', '举起展示'), ('replace', '放回原位并收手')]
        else:
            ops += [('carry', f'移到{destination}上方'), ('lower', '下蹲并轻放' if self.destination == 'floor' else '对准原位并放下'),
                    ('release', '松开手指'), ('stow', '收手并确认落点')]
        return {'kind': 'desk', 'id': number, 'item': self.item, 'destination': self.destination,
                'preview': self.preview, 'goal': goal, 'steps': [{'op': op, 'label': text} for op, text in ops]}


def compact(text: str) -> str:
    return re.sub(r'[\s，。！、,.!：:]', '', text)


def only_plan(text: str) -> bool:
    return bool(_PREVIEW.search(text) or re.search(r'[?？]|吗[。！]*$', text))


def blocked(text: str) -> bool:
    return bool(re.search(r'真机|现实中|真实的|摄像头|镜头|照片|不要把|别把|不要放|别放|不要拿|别拿|不要移|别移|禁止', text))


def parse(text: str, last: Task | None = None) -> Task | str | None:
    """Narrow fallback for explicit commands, never search the model's prose for code."""
    if not text or blocked(text):
        return None
    value = re.sub(r'^(?:请你|请|麻烦你|帮我|帮忙|机器人|你|给我|再|现在)*', '', compact(text))
    if value in ('停', '停下', '停下来', '停止', '停止执行', '取消任务', '停止动作', '取消执行'):
        return 'stop'
    if _RESUME.fullmatch(value):
        return 'resume' if last else None
    if last and value in ('放回去', '放回原位', '放回桌上', '把它放回去', '把它放回原位'):
        return replace(last, destination='table', preview=False)
    preview = only_plan(value)
    value = re.sub(r'^(?:只规划|先规划|规划|请规划|只列步骤|先别执行|不要执行)(?:一下)?', '', value)
    value = re.sub(r'(?:先别执行|只列步骤|不要执行|先不要动|的步骤)$', '', value)
    if match := _NOTEBOOK.fullmatch(value):
        name, destination = match[1], 'book'
    elif match := _PLACE.fullmatch(value):
        name, where = match.groups()
        destination = 'floor' if where.startswith('地') else 'table'
    elif match := _SHOW.fullmatch(value):
        name, destination = match[1] or match[2], 'show'
    else:
        return None
    item = last.item if name == '它' and last else _ALIASES.get(name)
    if destination == 'book' and item not in STATIONERY:
        return None
    return Task(item, destination, preview) if item else None


def resolve(words: str, goal: str, last: Task | None, item: str | None, destination: str | None,
            mode: str | None) -> Task | str | None:
    if blocked(words) or blocked(goal):
        return None
    # The actual user command outranks an abbreviated goal or a generic 'table' slot.
    explicit = parse(words, last)
    request = explicit or parse(goal, last)
    if request is None and destination == 'book' and item in STATIONERY:
        request = Task(item, 'book')
    if isinstance(request, Task) and request.destination == 'book':
        preview = request.preview or only_plan(words) or (not explicit and (mode == 'preview' or only_plan(goal)))
        return replace(request, preview=preview)
    # Never approximate a different unsupported destination by placing on the table.
    if re.search(r'(?:放置?|挪|移动?)(?:到|在|至).{0,6}(?:本子|笔记本|杯子|盒子|抽屉|垃圾桶|书架|柜子)', words or goal):
        return None
    if destination == 'book' and item not in STATIONERY:
        return None
    if request in ('stop', 'resume'):
        if request == 'resume' and (only_plan(words) or only_plan(goal)):
            return None
        return request
    if request is None and item in ITEMS and destination in DESTINATIONS:
        request = Task(item, destination)
    if request and (mode == 'preview' or only_plan(words) or only_plan(goal)):
        return replace(request, preview=True)
    return request
