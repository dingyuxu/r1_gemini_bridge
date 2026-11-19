"""
cyclonedds 0.10.2 多线程初始化竞态的规避：在主线程里提前把宇树 SDK 的消息类型初始化好。

为什么需要：
    本项目固定用 cyclonedds==0.10.2（11.x 会让 R1 运控零力矩，见 requirements.txt）。0.10.2 的消息类型是
    "第一次用到时才初始化"（建 Topic 时调 __idl__.populate() + __idl__.fill_type_data()），而这一步没有加锁：
    populate() 一开始就把 _populated 置 True，后面才填 version_support / 序列化器 / XTypes 类型信息。
    两个线程同时第一次用同一个类型时，后到的线程拿到半成品，报
        AttributeError: 'NoneType' object has no attribute 'SupportsBasic'
    或者 DDSException: [DDS_RETCODE_BAD_PARAMETER] ... cyclonedds.topic.Topic。
    voice_chat 里就是这样：相机线程建 VideoClient、扬声器同时建 AudioClient，两者都用 unitree_api 的
    Request_ / Response_（cyclonedds 11.x 加了锁，所以以前没出过问题）。

做法：
    在启动任何线程之前（主线程里）调一次 warm_up_dds_types()，把类型初始化做完；之后各线程只读不写，就没有竞态。
    纯 Python 计算，不建 DDS 实体、不碰网络、不需要网卡，DEVICE=mac 时调用也无害。

    本机复现（两个线程同时建 VideoClient + AudioClient，各 30 次）：不预热 30/30 失败；预热后 0/30。

用法:
    from dds_compat import warm_up_dds_types
    warm_up_dds_types()
"""
from __future__ import annotations

import importlib
import inspect
import logging

log = logging.getLogger("dds_compat")

# 要预热的 IDL 包：RPC（Request_/Response_，音频 / 相机 Client 用）、std_msgs（rt/audio_msg）、hg（lowstate / arm_sdk）
_IDL_MODULES = (
    "unitree_sdk2py.idl.unitree_api.msg.dds_",
    "unitree_sdk2py.idl.std_msgs.msg.dds_",
    "unitree_sdk2py.idl.unitree_hg.msg.dds_",
)

_done = False


def warm_up_dds_types() -> int:
    """在当前线程初始化上面几个包里的全部 IDL 类型；返回预热的类型数。没装 unitree_sdk2py 时返回 0。重复调用无副作用。"""
    global _done
    if _done:
        return 0
    try:
        from cyclonedds.idl import IdlStruct
    except ImportError:
        return 0
    n = 0
    for name in _IDL_MODULES:
        try:
            mod = importlib.import_module(name)
        except ImportError:
            continue
        for _, cls in inspect.getmembers(mod, inspect.isclass):
            if issubclass(cls, IdlStruct) and cls is not IdlStruct:
                cls.__idl__.populate()
                cls.__idl__.fill_type_data()
                n += 1
    _done = True
    log.debug("预热了 %d 个 DDS 消息类型", n)
    return n
