"""真的 CameraService＋PhotoTaker＋duckd 插座；只有鏡頭畫面是合成的（mock）。"""
import json, os, signal, sys, time
from pathlib import Path
from duck_perception import eyes_gate
SOCK = Path(os.environ["DUCKD_SOCKET"])
assert "/run/duckd" not in str(SOCK)
eyes_gate.DUCKD_SOCKET = SOCK
_q = eyes_gate.request_duckd
eyes_gate.request_duckd = lambda payload, path=None, timeout_s=0.5: _q(payload, SOCK, timeout_s)
from duck_perception.camera_service import CameraService, CameraServiceConfig, read_privacy
from duck_perception.front_service import FrontObstacleService
from duck_perception.photo import PhotoTaker, ReadySender, deliver_to_duckd
from duck_perception.synthetic import SyntheticPerson, SyntheticStereoSource
from duck_perception.uvc import CameraBlocked
CTL = Path(os.environ["CAM_CTL"])
def ctl():
    try: return json.loads(CTL.read_text())
    except Exception: return {}
class Src(SyntheticStereoSource):
    def __init__(self):
        c = ctl()
        if c.get("fail") == "ring": raise CameraBlocked("ring", "ring_not_shown")
        if c.get("fail") == "eyes": raise CameraBlocked("eyes", "eyes_down")
        super().__init__(people=[SyntheticPerson(0.0, 0.0, 1.5)], stereo=False, noise_sigma=c.get("noise", 2.0), seed=int(time.time()*1000) % 100000)
        self.t_open = time.monotonic(); print("CAM open", flush=True)
    @property
    def ring_confirmed(self): return time.monotonic() - self.t_open > ctl().get("ring_s", 1.6)
    def grab(self): time.sleep(0.05); return True
    def read(self): time.sleep(0.05); self.set_pose(time.monotonic(), 0, 0); return super().read()
    def close(self): print("CAM close", flush=True); super().close()
ready = ReadySender(lambda m: eyes_gate.request_duckd({**m, "mock": True}))
front = FrontObstacleService(None, lambda: None, lambda: None, lambda m: None)
svc = CameraService(front, lambda: eyes_gate.request_duckd({"cmd": "status"}), lambda: read_privacy(Path(os.environ["SETTINGS"])),
    lambda: False, lambda m: None, cfg=CameraServiceConfig(), photo=PhotoTaker(Src, deliver_to_duckd), send_photo_ready=ready)
stop = []; signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
svc.run(lambda: bool(stop)); print("CAM counters", svc.photo.counters, flush=True)
