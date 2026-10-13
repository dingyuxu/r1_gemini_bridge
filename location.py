"""
机器人当前位置（R1 没有 GPS，用其它来源代替）。

优先级:
  1. .env ROBOT_LOCATION（自由文本，如 "上海市浦东新区"）—— 最可靠，Jetson 部署时也用这个
  2. macOS CoreLocation（Wi-Fi 定位，街区级；可选，需 pip install pyobjc-framework-CoreLocation
     且在你自己的 Terminal 里授权过定位；best-effort，拿不到就跳过）
  3. IP 定位（城市级；开 VPN 时会错，仅兜底）

对外只暴露 get_location() -> Location | None，结果在进程内缓存。
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import urllib.request
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("location")

_HERE = Path(__file__).resolve().parent


@dataclass
class Location:
    place: str                 # 给人/模型看的地名，如 "上海市 浦东新区"
    lat: float | None
    lng: float | None
    source: str                # env / corelocation / ip

    def prompt_text(self) -> str:
        coords = f" (lat {self.lat:.4f}, lng {self.lng:.4f})" if self.lat is not None else ""
        return (
            f"The robot is currently located in {self.place}{coords}. "
            "When the user asks about weather, nearby places, local time or anything location-dependent "
            "without naming a place, assume this location and do not ask them where they are."
        )


_cache: Location | None | str = "unset"


def get_location(timeout: float = 10.0) -> Location | None:
    global _cache
    if _cache != "unset":
        return _cache  # type: ignore[return-value]
    loc = _from_env() or _from_corelocation(timeout) or _from_ip(timeout)
    if loc:
        log.info("📍 位置: %s (来源 %s)", loc.place, loc.source)
    else:
        log.warning("📍 未能确定位置；可在 .env 设置 ROBOT_LOCATION")
    _cache = loc
    return loc


# ---------------------------------------------------------------- sources
def _from_env() -> Location | None:
    place = os.getenv("ROBOT_LOCATION", "").strip()
    if not place:
        return None
    lat = lng = None
    try:
        if os.getenv("ROBOT_LAT") and os.getenv("ROBOT_LNG"):
            lat, lng = float(os.environ["ROBOT_LAT"]), float(os.environ["ROBOT_LNG"])
    except ValueError:
        pass
    return Location(place, lat, lng, "env")


def _from_corelocation(timeout: float) -> Location | None:
    """macOS Wi-Fi 定位（需 pyobjc-framework-CoreLocation，且终端已获定位授权）。best-effort。"""
    if os.uname().sysname != "Darwin":
        return None
    try:
        import CoreLocation  # type: ignore
        from Foundation import NSDate, NSRunLoop  # type: ignore
    except ImportError:
        return None
    res: dict = {}

    class _D(CoreLocation.NSObject):  # type: ignore[misc]
        def locationManager_didUpdateLocations_(self, m, locs):
            c = locs[-1].coordinate()
            res["lat"], res["lng"] = c.latitude, c.longitude
            m.stopUpdatingLocation()

        def locationManager_didFailWithError_(self, m, e):
            res["err"] = str(e)

    try:
        mgr = CoreLocation.CLLocationManager.alloc().init()
        delegate = _D.alloc().init()
        mgr.setDelegate_(delegate)
        mgr.requestWhenInUseAuthorization()
        mgr.startUpdatingLocation()
        import time
        t0 = time.time()
        while not res and time.time() - t0 < min(timeout, 6):
            NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.2))
        if "lat" not in res:
            log.debug("corelocation 不可用: %s", res.get("err", "timeout/未授权"))
            return None
        place = _reverse_geocode(mgr, res["lat"], res["lng"]) or f"{res['lat']:.3f},{res['lng']:.3f}"
        return Location(place, res["lat"], res["lng"], "corelocation")
    except Exception as e:  # noqa: BLE001
        log.debug("corelocation 异常: %s", e)
        return None


def _reverse_geocode(mgr, lat: float, lng: float) -> str | None:
    """用 CLGeocoder 把经纬度变成 国家 省 市 区。"""
    try:
        import CoreLocation  # type: ignore
        from Foundation import NSDate, NSRunLoop  # type: ignore
        out: dict = {}

        def cb(marks, err):
            if marks:
                p = marks[0]
                out["place"] = " ".join(x for x in (p.country(), p.administrativeArea(), p.locality(), p.subLocality()) if x)
            out["done"] = True

        loc = CoreLocation.CLLocation.alloc().initWithLatitude_longitude_(lat, lng)
        CoreLocation.CLGeocoder.alloc().init().reverseGeocodeLocation_completionHandler_(loc, cb)
        import time
        t0 = time.time()
        while "done" not in out and time.time() - t0 < 4:
            NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.2))
        return out.get("place")
    except Exception:  # noqa: BLE001
        return None


def _from_ip(timeout: float) -> Location | None:
    try:
        with urllib.request.urlopen("https://ipinfo.io/json", timeout=timeout) as r:
            d = json.load(r)
        lat, lng = (float(x) for x in d["loc"].split(","))
        place = " ".join(p for p in (d.get("country"), d.get("region"), d.get("city")) if p)
        if _vpn_active():
            log.warning("📍 检测到 VPN，IP 定位 (%s) 可能不准，建议在 .env 设置 ROBOT_LOCATION", place)
        return Location(place, lat, lng, "ip")
    except Exception as e:  # noqa: BLE001
        log.debug("ip 定位失败: %s", e)
        return None


def _vpn_active() -> bool:
    try:
        out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=3).stdout
        return any(l.startswith(("utun", "tun", "ppp", "ipsec")) and "RUNNING" in l for l in out.splitlines())
    except Exception:  # noqa: BLE001
        return False


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    from dotenv import load_dotenv
    load_dotenv(_HERE / ".env")
    loc = get_location()
    print(json.dumps(loc.__dict__, ensure_ascii=False, indent=2) if loc else "None")
