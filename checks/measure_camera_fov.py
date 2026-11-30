"""量摄像头的视场角（point_at 把画面位置换成方向要用），算出来写进 .env（R1_CAMERA_* 或 MAC_CAMERA_*）。
R1 用 --r1（经 videohub 抓帧，和 voice_chat 发给模型的是同一路画面），不加就是 Mac 摄像头。

布置（两种镜头都一样）：
    1. 摄像头正对一面墙（光轴垂直于墙），量出镜头到墙的距离 D（米）。R1：机器人站直、头回正，量头部前表面到墙
    2. 墙上贴标记（便利贴的角、胶带十字），都在和镜头同一高度的一条水平线上：
         A  正对镜头：预览画面的黄色十字中心落在 A 上（挪机器人 / 摄像头对准）
         B  在 A 的右边（或左边），离 A 水平距离 W 米
         C  （可选，判断镜头类型用）同一边、离 A 2W 米
       建议 D = 1 m、W = 0.5 m（R1 是 146° 广角，W 可以再大些，B、C 要在画面里）
    3. 运行脚本 → 预览里按空格定格 → 依次点 A、B（、C）→ 回车

怎么算（θ = 标记偏离光轴的真实角度 = atan(到 A 的距离 / D)，r = 画面上离 A 多少像素）：
    普通镜头（pinhole）  r = f · tan θ   →  水平视场角 = 2 · atan(画面宽 / 2 / f)
    等距鱼眼（fisheye）  r = f · θ       →  水平视场角 = 画面宽 / f（弧度）
    点了 C 时还会判断镜头类型：C、B 离 A 的像素比，普通镜头应该 = 2，鱼眼应该 = atan(2W/D) / atan(W/D)（D=1、W=0.5 时 1.69），
    看实测更接近哪个。

准备：
    Mac 自带摄像头：先关掉“人物居中”（控制中心 → 视频效果），开着时画面会自动裁剪、平移
    R1：.env 的 ROBOT_IFACE 是连机器人的网卡；不用开 voice_chat / robot_view

用法（在仓库根目录）:
    .venv/bin/python -m checks.measure_camera_fov --r1 --distance 1.0 --separation 0.5
    .venv/bin/python -m checks.measure_camera_fov --distance 1.0 --separation 0.5 [--index 1]     # Mac 摄像头
    .venv/bin/python -m checks.measure_camera_fov --list                                           # 列出 Mac 摄像头索引
    .venv/bin/python -m checks.measure_camera_fov --r1 --save tmp/r1.jpg                           # 只存一帧 R1 画面
    .venv/bin/python -m checks.measure_camera_fov --distance 1 --separation 0.5 --lens fisheye --image a.jpg --points 640,360 905,361 1090,362
        用存下来的照片和已知像素坐标算（不开摄像头、不开窗口）；点的顺序是 A、B（、C）

镜头模型：--lens 默认 R1 = fisheye、Mac = pinhole；点了 C 时以判断结果为准（会提示）。
voice_chat 发给模型前 Mac 画面会缩到 640 宽，等比缩放不改变视场角，所以在原始分辨率上量就行。
"""
from __future__ import annotations

import argparse
import math
import os
import sys
import time
from fractions import Fraction
from pathlib import Path

import cv2
import numpy as np
from dotenv import load_dotenv

load_dotenv(".env")


# ---------------------------------------------------------------- 画面来源
class MacSource:
    def __init__(self, index):
        src = int(index) if str(index).isdigit() else index
        self.cap = cv2.VideoCapture(src)
        if not self.cap.isOpened():
            raise SystemExit(f"打不开摄像头 {index!r}（用 --list 看有哪些；第一次用要在 系统设置 → 隐私与安全性 → 摄像头 里允许终端）")
        for _ in range(10):                # 刚打开的几帧可能是黑的 / 还在自动曝光
            self.cap.read()

    def read(self):
        ok, frame = self.cap.read()
        return frame if ok else None

    def close(self):
        self.cap.release()


class R1Source:
    """经 videohub（VideoClient.GetImageSample）抓帧：和 voice_chat 的 R1CameraSource 同一路画面。"""

    def __init__(self, iface: str):
        from dds_compat import warm_up_dds_types
        warm_up_dds_types()
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize
        from unitree_sdk2py.go2.video.video_client import VideoClient
        ChannelFactoryInitialize(0, iface)
        self.vc = VideoClient()
        self.vc.SetTimeout(2.0)
        self.vc.Init()
        if self.read() is None:
            raise SystemExit(f"从 R1 抓不到画面（网卡 {iface}）：检查网线 / .env 的 ROBOT_IFACE，机器人开机了没有")

    def read(self):
        for _ in range(3):
            code, data = self.vc.GetImageSample()
            if code == 0 and data:
                img = cv2.imdecode(np.frombuffer(bytes(data), dtype=np.uint8), cv2.IMREAD_COLOR)
                if img is not None:
                    return img
            time.sleep(0.05)
        return None

    def close(self):
        pass


def list_cameras(max_index: int = 5) -> None:
    print("能打开的摄像头（索引 → 分辨率）：")
    found = False
    for i in range(max_index):
        cap = cv2.VideoCapture(i)
        if not cap.isOpened():
            continue
        ok, frame = cap.read()
        cap.release()
        if ok and frame is not None:
            h, w = frame.shape[:2]
            found = True
            print(f"  {i}: {w}×{h}（宽高比 {aspect_text(w, h)}）")
    if not found:
        print("  一个都打不开：检查 系统设置 → 隐私与安全性 → 摄像头 里有没有允许终端")
    print("分不清哪个是哪个的话：用 --index N 打开预览，用手挡一下镜头就知道了")


# ---------------------------------------------------------------- 计算
def aspect_text(w: int, h: int) -> str:
    fr = Fraction(w, h).limit_denominator(20)
    return f"{fr.numerator}:{fr.denominator}"


def hfov_of(lens: str, w: int, f_px: float) -> float:
    return math.degrees(2 * math.atan(w / 2 / f_px)) if lens == "pinhole" else math.degrees(w / f_px)


def vfov_of(lens: str, h: int, f_px: float) -> float:
    return hfov_of(lens, h, f_px)


def f_of(lens: str, r_px: float, theta: float) -> float:
    """离 A（光轴）r 像素、真实偏角 θ（弧度）的标记 → 焦距（像素）。"""
    return r_px / math.tan(theta) if lens == "pinhole" else r_px / theta


def lens_check(r_b: float, r_c: float, distance: float, separation: float) -> tuple[str, float, float, float]:
    """C、B 离 A 的像素比 → 更像哪种镜头。返回（判断, 实测比, 普通镜头应有的比, 鱼眼应有的比）。"""
    tb, tc = math.atan(separation / distance), math.atan(2 * separation / distance)
    ratio, pin, fish = r_c / r_b, math.tan(tc) / math.tan(tb), tc / tb
    return ("pinhole" if abs(ratio - pin) < abs(ratio - fish) else "fisheye"), ratio, pin, fish


def measure(pts, w: int, h: int, distance: float, separation: float, lens: str, prefix: str) -> str:
    """pts = [A, B] 或 [A, B, C]（像素）。打印结果，返回最终用的镜头模型。"""
    a, b = pts[0], pts[1]
    r_b = math.hypot(b[0] - a[0], b[1] - a[1])
    if r_b < 5:
        raise SystemExit("A、B 两个点离得太近了（< 5 像素），重新点")
    off_center = math.hypot(a[0] - w / 2, a[1] - h / 2) / w
    print(f"\n画面 {w}×{h}（{aspect_text(w, h)}），镜头到墙 {distance} m，A→B {separation} m"
          + (f"、A→C {2 * separation} m" if len(pts) > 2 else ""))
    print(f"  A {tuple(round(v) for v in a)}  B {tuple(round(v) for v in b)}  A→B {r_b:.1f} 像素"
          + (f"  C {tuple(round(v) for v in pts[2])}" if len(pts) > 2 else ""))
    if len(pts) > 2:
        r_c = math.hypot(pts[2][0] - a[0], pts[2][1] - a[1])
        guess, ratio, pin, fish = lens_check(r_b, r_c, distance, separation)
        print(f"  镜头判断：C、B 离 A 的像素比 {ratio:.3f}；普通镜头应为 {pin:.3f}，等距鱼眼应为 {fish:.3f} → 更像 {guess}")
        if abs(pin - fish) < 0.1:
            print("  ⚠ 两种镜头的预期比太接近，判断不可靠：把 W 加大（或 D 缩小）再量")
        if guess != lens:
            print(f"  ⚠ 和 --lens {lens} 不一致，下面按判断结果 {guess} 算")
            lens = guess
    theta_b = math.atan(separation / distance)
    f_px = f_of(lens, r_b, theta_b)
    if len(pts) > 2:                       # 有 C 时两个点的焦距取平均，顺便看一致性
        f_c = f_of(lens, math.hypot(pts[2][0] - a[0], pts[2][1] - a[1]), math.atan(2 * separation / distance))
        print(f"  焦距：B 算出 {f_px:.1f} 像素，C 算出 {f_c:.1f} 像素（差 {abs(f_c - f_px) / f_px * 100:.1f}%，"
              f"超过 5% 说明这个镜头模型不太贴合、或标记没量准）")
        f_px = (f_px + f_c) / 2
    hfov, vfov = hfov_of(lens, w, f_px), vfov_of(lens, h, f_px)
    print(f"  按 {lens}：焦距 {f_px:.1f} 像素，水平视场角 {hfov:.1f}°，垂直 {vfov:.1f}°")
    if off_center > 0.03:
        print(f"  ⚠ A 离画面中心 {off_center * 100:.0f}% 画面宽：A 应该正对镜头（落在黄色十字中心），否则角度会算偏")
    print("\n写进 .env：")
    print(f"  {prefix}_LENS={lens}")
    print(f"  {prefix}_HFOV={hfov:.1f}")
    print(f"  {prefix}_ASPECT={aspect_text(w, h)}")
    if not 30 <= hfov <= 200:
        print("  ⚠ 这个视场角不太对劲，检查一下 D / W 是不是量反了、单位是不是米")
    return lens


# ---------------------------------------------------------------- 交互
def _show(win, img, scale):
    h, w = img.shape[:2]
    cv2.imshow(win, cv2.resize(img, (round(w * scale), round(h * scale))) if scale < 1 else img)


def live_freeze(src):
    """实时预览，画中心十字和中间那一行；按空格定格返回这一帧。"""
    win = "measure_camera_fov - aim mark A at the yellow cross, Space = freeze, q = quit"
    while True:
        frame = src.read()
        if frame is None:
            continue
        h, w = frame.shape[:2]
        img = frame.copy()
        cv2.line(img, (0, h // 2), (w, h // 2), (0, 255, 255), 1)
        cv2.line(img, (w // 2, 0), (w // 2, h), (0, 255, 255), 1)
        cv2.circle(img, (w // 2, h // 2), max(6, w // 100), (0, 255, 255), 2)
        _show(win, img, min(1.0, 1400 / w))
        k = cv2.waitKey(1) & 0xFF
        if k in (ord("q"), 27):
            cv2.destroyAllWindows()
            raise SystemExit("退出")
        if k == 32:
            cv2.destroyWindow(win)
            return frame


def click_points(frame) -> list[tuple[int, int]]:
    """在定格的画面上依次点 A、B（、C）；回车 / 空格确认（至少 2 个点），r 重来，q 退出。返回原始分辨率的像素坐标。"""
    pts: list[tuple[int, int]] = []
    h, w = frame.shape[:2]
    scale = min(1.0, 1400 / w)            # 太大的画面缩小显示，点的坐标再换算回原始分辨率

    def on_mouse(event, x, y, *_):
        if event == cv2.EVENT_LBUTTONDOWN and len(pts) < 3:
            pts.append((round(x / scale), round(y / scale)))

    win = "measure_camera_fov - click A (center), B, [C]; Enter = done, r = redo, q = quit"
    cv2.namedWindow(win)
    cv2.setMouseCallback(win, on_mouse)
    while True:
        img = frame.copy()
        cv2.circle(img, (w // 2, h // 2), max(6, w // 100), (0, 255, 255), 2)
        for name, p in zip("ABC", pts):
            cv2.drawMarker(img, p, (0, 0, 255), cv2.MARKER_CROSS, 40, 3)
            cv2.putText(img, name, (p[0] + 12, p[1] - 12), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 255), 2)
        _show(win, img, scale)
        k = cv2.waitKey(30) & 0xFF
        if k in (ord("q"), 27):
            cv2.destroyAllWindows()
            raise SystemExit("退出")
        if k == ord("r"):
            pts.clear()
        if len(pts) >= 2 and k in (13, 10, 32):
            cv2.destroyAllWindows()
            return pts


def parse_point(s: str) -> tuple[float, float]:
    try:
        x, y = s.split(",")
        return float(x), float(y)
    except ValueError:
        raise argparse.ArgumentTypeError(f"点要写成 x,y（像素），收到 {s!r}") from None


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--r1", action="store_true", help="量 R1 前置相机（经 videohub 抓帧）")
    ap.add_argument("--iface", default=os.getenv("ROBOT_IFACE", "en7"), help="连 R1 的网卡（默认 .env 的 ROBOT_IFACE）")
    ap.add_argument("--list", action="store_true", help="列出能打开的 Mac 摄像头")
    ap.add_argument("--index", default=os.getenv("MAC_CAMERA_INDEX", "0").strip() or "0", help="Mac 摄像头索引（默认 .env 的 MAC_CAMERA_INDEX）")
    ap.add_argument("--lens", choices=("pinhole", "fisheye"), help="镜头模型（默认 R1 = fisheye、Mac = pinhole；点了 C 时按判断结果）")
    ap.add_argument("--distance", type=float, help="镜头到墙的距离 D（米）")
    ap.add_argument("--separation", type=float, help="墙上 A 到 B 的水平距离 W（米）；C 在 2W 处")
    ap.add_argument("--image", help="用这张照片代替摄像头")
    ap.add_argument("--points", nargs="+", type=parse_point, metavar="X,Y", help="A、B（、C）的像素坐标（配合 --image，不开窗口）")
    ap.add_argument("--save", help="把定格（或抓到）的那一帧存到这个路径")
    a = ap.parse_args(argv)

    if a.list:
        list_cameras()
        return
    lens = a.lens or ("fisheye" if a.r1 else "pinhole")
    prefix = "R1_CAMERA" if a.r1 else "MAC_CAMERA"
    only_save = a.save and not a.distance

    if a.image:
        frame = cv2.imread(a.image)
        if frame is None:
            raise SystemExit(f"读不了图片 {a.image}")
    else:
        src = R1Source(a.iface) if a.r1 else MacSource(a.index)
        try:
            if only_save:
                frame = src.read()
            else:
                print("对好以后按空格定格：A 对准黄色十字中心，A、B（、C）在中间那条横线上")
                frame = live_freeze(src)
        finally:
            src.close()
        if frame is None:
            raise SystemExit("没抓到画面")
    h, w = frame.shape[:2]
    if a.save:
        Path(a.save).parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(a.save, frame)
        print(f"已存：{a.save}（{w}×{h}）")
    if only_save:
        return
    if not a.distance or a.distance <= 0 or not a.separation or a.separation <= 0:
        ap.error("要给 --distance（镜头到墙 D，米）和 --separation（A 到 B 的距离 W，米）")
    if a.points and not 2 <= len(a.points) <= 3:
        ap.error("--points 要给 2 个（A B）或 3 个（A B C）点")
    pts = a.points if a.points else click_points(frame)
    measure(pts, w, h, a.distance, a.separation, lens, prefix)


if __name__ == "__main__":
    sys.exit(main())
