"""test_dock_tag 用：假鏡頭跑看標籤程式的主流程，收到信號或時間到時印出有沒有關鏡頭（mock，不開真鏡頭）。"""
import sys
import time
from types import SimpleNamespace

from duck_perception import camera_service, dock_tag_check, eyes_gate, front_calib, uvc


class FakeSource:
    ring_confirmed = False

    def grab(self):
        print("grab", flush=True)
        time.sleep(0.05)

    def read(self):
        return None

    def close(self):
        print("closed", flush=True)


uvc.UvcStereoSource = FakeSource
front_calib.load_calib = lambda path: (SimpleNamespace(mock=True), None)
camera_service.read_privacy = lambda: SimpleNamespace(camera=True, mode="normal")
eyes_gate.request_duckd = lambda msg: None
if len(sys.argv) > 1:  # 時間上限改短，測自己停
    dock_tag_check.collect.__defaults__ = (dock_tag_check.FRAMES, float(sys.argv[1]), time.monotonic)
sys.exit(dock_tag_check.main(["--calib", "x", "--tag", "100:0.075"]))
