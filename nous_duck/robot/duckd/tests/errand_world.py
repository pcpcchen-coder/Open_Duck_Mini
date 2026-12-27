"""委託單整段串接測試的假世界（全部 mock）：一台機器、不連 Pi、不開音效裝置。

| 真的程式 | 假的 |
|---|---|
| duckd 核心、控制迴圈、履帶層、委託單排程、`ErrandLauncher`、`LocalCaller`、本機指令埠、UDP 感知埠 | 舵機匯流排、陀螺儀、傾角、供電旗標 |
| `python -m duck_nav.tapgo` 子行程（places、pose、check、run），參數由 duckd 自己組 | 時鐘與埠號（`e2e_shim/`） |
| 聲音服務 `VoiceService` 與叫人規則 | 麥克風、喇叭、關鍵詞引擎；音檔是合成檔 |
| 感知端收請求與判斷頭停穩的 `TagFinder` | 畫面與標籤辨識（用幾何算）、前方障礙 |
| | 車身（`tracks_sim.TrackedBody` 平面運動學）、合成的家、插座的讀值 |

時間：平常由測試推進，每 20 ms 一圈，跑得比真的快很多。`tapgo` 每次 `sleep` 才往前推，兩邊不會各走各的。聲音服務用真的時間，所以
叫人的那一段改成照真的時間跑（`realtime`），其他時候每送一則心跳就等它回覆。
"""
import contextlib
import io
import json
import math
import random
import select
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace

from conftest import ROOT, make_harness
from test_errand_call import Service
from test_head_real import SpyBus
from test_tracks import T3_CAL
from test_tracks_heading import FakeGyro

from duckd import __main__ as main_mod
from duckd import localctl
from duckd import voice_mission as vm
from duckd.errand_gate import BLOCKING, SMOOTH_RUNS_NEEDED, digest
from duckd.errand_service import build
from duckd.head_real import HEAD_IDS, HeadBody
from duckd.limits import Limits
from duckd.percept import PerceptInput
from duckd.tracks import DRIVE_IDS, TrackDrive
from duckd.voice_out import PresenceRelay

from servo_console.body_profile import LEGLESS_REMOVED_IDS, LEGLESS_TORQUE_LOCKED_IDS, load_body_profile

ROBOT = ROOT.parent
NAV, SHIM = ROBOT / "navigation", Path(__file__).with_name("e2e_shim")
FIXTURE_CLIP = ROBOT / "audio" / "fixtures" / "call_qichuangle_synthetic_fixture.wav"
DT = 0.02
T0_MS = 1_800_000_000_000
#: 一次等待最多用多少真實時間（s），只防測試卡死：CI 上最久的一條整條約 35.5 s（2026-12-25），取 4 倍以上
REAL_WAIT_S = 150.0
PORTS = (8796, 8797, 8798)  # 前方障礙、抬頭看的請求、抬頭看的回覆
S = -math.pi / 2
ROUTE_TAGS = [(2.7, 2.949, S, 0.9), (2.2, 3.949, S, 0.9)]
CLOSED_DOOR = (1.2, 3.97, 2.0, 4.03)
#: 近處、房間門內側（門關著時到不了）、房間裡側（去得了，回程被出發前檢查擋下）
PLACES = {"living_near": ("living_room", 1.4, 2.2), "brother_inside": ("brother_room", 1.6, 4.4), "brother_far": ("brother_room", 2.6, 4.8)}


#: 系統自動配號（綁 0、直接送封包）不會用到的範圍：Linux 預設從 32768 開始，macOS 從 49152 開始
PORT_RANGE = (20000, 32000)


def reserve_port():
    """給子行程之後才綁的 UDP 埠：回 (埠號, 保留用的 socket)，保留到 socket 關掉為止。

    不能「綁 0、記下號碼、放掉」：放掉之後到 tapgo 去綁之前，任何自動配號的 socket 都可能拿到同一個號碼，tapgo 就以
    `front_camera_unavailable` 結束（2026-12-27 主線 CI 偶發失敗）。這裡佔住**同號的 TCP 埠**當記號：TCP 和 UDP 的埠號各自獨立，
    不影響 tapgo 綁 UDP，但同時跑的另一個測試會看到號碼有人用、改挑別的。"""
    for port in random.SystemRandom().sample(range(*PORT_RANGE), 200):
        hold = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            hold.bind(("127.0.0.1", port))
            _udp(port).close()  # UDP 那邊也要是空的
        except OSError:
            hold.close()
            continue
        return port, hold
    raise RuntimeError("找不到可以用的埠")


def _udp(port=0):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", port))
    s.setblocking(False)
    return s


def import_siblings(monkeypatch):
    """導航、履帶模擬、感知端。這個 CI job 沒有 OpenCV：標籤辨識本來就是假的，用空模組代替就能載入收送的規則。"""
    for p in (ROBOT / "perception", ROBOT.parent / "sim", NAV):
        monkeypatch.syspath_prepend(str(p))
    try:
        import cv2  # noqa: F401
    except ModuleNotFoundError:
        monkeypatch.setitem(sys.modules, "cv2", ModuleType("cv2"))
        for name in ("tag_detect", "tag_look"):  # 用空模組載入的，測試結束要一起丟掉
            monkeypatch.setitem(sys.modules, f"duck_perception.{name}", ModuleType(name))
            monkeypatch.delitem(sys.modules, f"duck_perception.{name}")


class WheelBus(SpyBus):
    """輪子的位置由世界照時間推進，不是每讀一次走一步。"""

    def _wheel_init(self):
        super()._wheel_init()
        self.drive_dt = 0.0

    def steps(self, i):
        raw = self.speed_reg[i]
        v = -(raw & 0x7FFF) if raw & 0x8000 else raw
        return float(v) if self.torque[i] and self.mode[i] == 1 else 0.0

    def advance(self, dt):
        for i in DRIVE_IDS:
            self.wheel_pos[i] += self.steps(i) * dt


class Wheels:
    """`TrackedBody` 的驅動來源：duckd 真的寫進匯流排的速度（斜坡、轉速回饋都是 duckd 做的，這裡不重做）。"""

    def __init__(self, bus, cfg):
        self.bus, self.cfg = bus, cfg

    def command(self, *a):
        return True

    def update(self, t):
        k = self.cfg.steps_per_meter
        a, b = self.bus.steps(40) * self.cfg.left_sign / k, self.bus.steps(41) * self.cfg.right_sign / k
        return SimpleNamespace(left_mps=a, right_mps=b, target_left=a, target_right=b, clamped=False)


class BodyGyro(FakeGyro):
    def __init__(self, bus, cfg, car):
        super().__init__(bus, cfg)
        self.car, self.epoch = car, 1

    def raw_rate(self):
        return self.car.gyro_z


class SyncRelay(PresenceRelay):
    """真的 `PresenceRelay`；每送一則心跳就等聲音服務回覆，因為測試的時間走得比它快。"""

    def __init__(self, addr, percept):
        super().__init__(addr)
        self.got, self.cv, feed = {}, threading.Condition(), percept.feed
        self.last = None

        def counted(data):
            feed(data)
            kind = json.loads(data).get("kind")
            with self.cv:
                self.got[kind] = self.got.get(kind, 0) + 1
                self.cv.notify_all()

        percept.feed = counted

    def _wait(self, kind, n, sent):
        with self.cv:
            if sent:
                self.cv.wait_for(lambda: self.got.get(kind, 0) > n, 0.5)
        return sent

    def mission(self, mid, active, origin, now, force=False):
        n = self.got.get("mission_ack", 0)
        sent = super().mission(mid, active, origin, now, force)
        if sent:
            self.last = (mid, origin) if active else None
        return self._wait("mission_ack", n, sent) if active else sent

    def call(self, msg):
        kind = {"call_ready": "call_ready_result", "call": "call_ack"}.get(msg["kind"])
        n = self.got.get(kind, 0)
        sent = super().call(msg)
        return self._wait(kind, n, sent) if kind and msg.get("active", True) else sent

    def keepalive(self):
        """測試的時間停著等子行程時，真的時間照走：心跳要繼續送，不然聲音服務以為任務結束。"""
        if self.last is not None:
            self._sock.sendto(json.dumps({"v": 1, "kind": "mission", "id": self.last[0], "active": True, "origin": self.last[1],
                                          "ttl_s": 1.0}).encode(), self.addr)


class World:
    def __init__(self, tmp_path, monkeypatch, *, clip=True, door_closed=False, return_home=True, find_tags=True, dock_align=True, talk=(5, 20), plug_sees=True, low_tags=False):
        self.low_tags = low_tags
        import_siblings(monkeypatch)
        from duck_nav import tapgo as T
        from duck_nav.geometry import Pose2D, compose
        from duck_nav.mapfile import load_map
        from duck_nav.mock_sensors import HeadTagCamera, MockDockContact, MockFrontCamera
        from duck_nav.navigator import BASE_TO_CONTACT_M
        from duck_perception import tag_look as TL
        from duck_perception.tag_detect import TagPose
        from tracks_sim.body import SlipConfig, TrackedBody

        self.t, self.goal_t, self.realtime, self.runs, self.checks = 100.0, 100.0, False, [], []
        self.tmp, self.looks, self.plug_reads = tmp_path, [], []
        self.plug_sees = plug_sees  # False：車停在座上，插座也一直讀不到充電
        self.dir = Path(tempfile.mkdtemp(prefix="duck-e2e-", dir="/tmp"))  # unix socket 的路徑長度有上限
        self.map_path, doc = self._make_map(T, compose, Pose2D)
        m, _ = T.resolve_target(load_map(self.map_path), return_home=True, dock_installed=True, home=doc)

        # 身體：假匯流排＋平面車身
        ids = sorted(HEAD_IDS | LEGLESS_TORQUE_LOCKED_IDS | DRIVE_IDS)
        self.bus = WheelBus(ids)
        self.bus._wheel_init()
        for i in DRIVE_IDS:
            self.bus.mode[i] = 1
        cfg = tmp_path / "duck_config.json"
        cfg.write_text(json.dumps({"joints_offsets": {}}))
        body = HeadBody(Limits(), lambda: self.bus, cfg, clock=lambda: self.t, mock=True, torque_locked_ids=LEGLESS_TORQUE_LOCKED_IDS,
                        drive_ids=DRIVE_IDS, absent_ids=LEGLESS_REMOVED_IDS)
        d = T.dock_base(m.dock)
        self.car = TrackedBody(m, Pose2D(d.x, d.y, d.yaw), seed=1, slip=SlipConfig(yaw_eff=0.61, rate_loop=False, gyro_bias=0.001, gyro_sigma=0.001))
        tracks = TrackDrive(body.drive_io, calibration=T3_CAL, tilt=lambda: (2.0, self.t))
        tracks.core.set_heading(BodyGyro(self.bus, tracks.cfg, self.car), required=True)
        self.car.drive = Wheels(self.bus, tracks.cfg)
        self.plug = MockDockContact(m, BASE_TO_CONTACT_M)
        self.start = self.xy()

        # 聲音服務：真的 VoiceService，麥克風、喇叭、關鍵詞引擎是假的
        self.percept = PerceptInput(lambda: self.t, ("127.0.0.1", 0))
        self.percept.start()
        self._use_clip(monkeypatch, clip)
        self.voice = Service(tmp_path, monkeypatch, self.percept._sock.getsockname()[1], None)
        self.relay = SyncRelay(("127.0.0.1", self.voice.port), self.percept)

        # duckd：照正式的啟動參數接線
        self.h = make_harness(body=body, engage=False, percept=self.percept, voice=self.relay)
        self.core = c = self.h.core
        c.body_profile, c.tracks, c.read_throttled = load_body_profile(override="legless"), tracks, lambda: 0
        # 對話姿勢用鴨子現在的設定（ADR-0031：脖子 5°、頭 20°，頭會夾在 17.2°）；duckd 的預設是 −16°、0°
        c.apply_settings({"head.talk_neck_pitch_deg": talk[0], "head.talk_pitch_deg": talk[1]})
        c.awake.period = lambda now: ("awake", "test")
        c.features.update(head_auto_engage=True, awake_head_up=False)
        real_check = vm.default_check
        c.missions.spawn = self._spawn
        c.missions.check = lambda cmd, env=None: self.checks.append((cmd, out := real_check(cmd, self._env(env)))) or out
        self.args = args = SimpleNamespace(
            errands=True, nav_places=True, voice_go_to=False, nav_map=self.map_path, nav_python=sys.executable, nav_dir=NAV,
            nav_state_dir=tmp_path / "state", nav_odom_cal=None, settings_dir=tmp_path, nav_front_camera=True, dock_installed=True,
            errand_launch=True, errand_call=True, errand_return_home=return_home, errand_find_tags=find_tags, errand_door_look=False,
            errand_dock_align=dock_align, voice_port=self.voice.port, no_percept=False)
        main_mod.check_errand_args(None, args)
        main_mod.apply_nav(c, args)
        self.svc = build(c, tmp_path / "errands", self.map_path, main_mod.launch_config(c, args), main_mod.errand_caller(c, args))
        c.errands = self.svc
        self.svc.clock = self.svc.launcher.clock = lambda: self.t
        self.svc.wall_ms = lambda: T0_MS + round((self.t - 100.0) * 1000)
        self.svc.probes.clock_synced = lambda: True
        monkeypatch.setattr(localctl, "time", SimpleNamespace(monotonic=lambda: self.t, sleep=time.sleep))
        self.ctl = localctl.LocalControl(c, None, self.dir / "ctl")
        self.ctl.start()

        # 感知端：請求與頭的判斷是真的 TagFinder，標籤用幾何算
        held = {p: reserve_port() for p in PORTS}
        self.ports, self.holds = {p: n for p, (n, _) in held.items()}, [s for _, s in held.values()]
        self.tx, self.rx = _udp(), _udp(self.ports[8797])
        walls = [(s.rect, 2.0) for s in m.structures if s.kind != "dock"] + ([(CLOSED_DOOR, 2.0)] if door_closed else [])
        self.walls = [r for r, _ in walls]
        if door_closed:
            self.car.extra_boxes = [CLOSED_DOOR]
        self.front = MockFrontCamera(lambda: self.car.pose)
        tagcam = HeadTagCamera(m, seed=3)
        tagcam.extra_boxes = [(CLOSED_DOOR, 2.0)] if door_closed else []

        class Detector:  # 假的標籤辨識
            def prepare(self, img):
                return img

            def too_dark(self, img):
                return False

            def detect(_, img, head, sizes, **_kw):  # 感知端可能多帶找法的選項（例如銳化），幾何算的用不到
                return [TagPose(o.tag_id, o.x, o.y, 0.9, o.yaw, o.sigma_xy, o.sigma_yaw, 1.0, False)
                        for o in tagcam.observe(self.car.pose, head.pitch) if o.tag_id in sizes]

        self.finder = TL.TagFinder(TL.TagLookRequests(self._requests), Detector(), lambda q: (self.looks.append(q), self._send(8798, q)), clock=lambda: self.t)

        # 給 tapgo 子行程用的時鐘
        self.clock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.clock.bind(str(self.dir / "clk"))
        self.clock.listen(8)
        self.conns = {}
        with c.lock:
            c.places.load()
        self.go(2.0)
        self._ready_to_leave()

    # ------------------------------------------------------------ 準備
    def _make_map(self, T, compose, Pose2D):
        from duck_nav import homebase as H

        p = self.tmp / "home.duckmap.json"
        shutil.copy(NAV / "maps" / "synthetic_home.duckmap.json", p)
        with contextlib.redirect_stdout(io.StringIO()):
            assert H.main(["set", "--map", str(p), "--at", "0.3,2.2", "--no-duckd-check"]) == 0
        doc = H.read_home(H.load_map_with_home(p)[1])
        d, dock = json.loads(p.read_text()), T.DockCfg(doc).dock()
        like = next(q for q in d["places"] if q["id"] == "hallway")
        d["places"] += [{**like, "id": i, "room": room, "pose": [x, y]} for i, (room, x, y) in PLACES.items()]
        tags = [(i, *t) for i, t in enumerate(ROUTE_TAGS)]
        # 低的：直接貼在上椅背，椅背正面在觸點平面後 12 mm（`dock_cad.params.BACK_FRONT_X`）；高的是停用的立板，位置是假設
        x_dock, ys, z_dock, size = (-0.012, (-0.05, 0.05), 0.34, 0.075) if self.low_tags else (0.06, (-0.15, 0.15), 0.7, 0.15)
        for i, y in enumerate(ys):
            q = compose(dock.pose, Pose2D(x_dock, y, 0.0))
            tags.append((100 + i, q.x, q.y, q.yaw, z_dock))
        d["tags"] = [{"id": i, "family": "tag36h11", "size_m": size if i >= 100 else 0.15, "pose": {"x": x, "y": y, "z": z, "yaw": yaw}} for i, x, y, yaw, z in tags]
        p.write_text(json.dumps(d))
        return p, doc

    def _use_clip(self, monkeypatch, clip):
        """`clip=True`：把合成檔複製成正式的檔名，假裝正式音檔已經放好（**只有測試這樣做**；服務看檔名分辨合成檔）。
        False：照 v2 現在的樣子，正式音檔不存在。"""
        monkeypatch.syspath_prepend(str(ROBOT / "audio"))
        from duck_audio import voice_service as vs

        path = self.tmp / "sounds" / "call_qichuangle.wav"
        if clip:
            path.parent.mkdir()
            shutil.copy(FIXTURE_CLIP, path)
        cfg = {**json.loads(vs.CALL_CONFIG.read_text(encoding="utf-8")), "clip": str(path)}
        (self.tmp / "call_out.json").write_text(json.dumps(cfg))
        monkeypatch.setattr(vs, "CALL_CONFIG", self.tmp / "call_out.json")

    def _ready_to_leave(self):
        """人說「鴨子在充電座上」（真的命令列）；實機驗證紀錄與 5 趟順利是假的（mock），總開關照正式的入口打開。"""
        nav = self.core.places.cfg
        out = self.background(lambda: vm.default_check(nav.base("pose")[:4] + ["set-dock"] + nav.base("pose")[4:], self._env(nav.env())))
        assert out["ok"], out
        gate = self.svc.gate
        # duckd 現在拿不到這兩項的參數（`errand_service.build`），正式組裝時總開關打不開；只有測試補假的
        assert {n for n in BLOCKING if n not in gate.fingerprints} == {"stop_phrase", "box_stop"}
        gate.fingerprints.update(stop_phrase=lambda: {"mock": 1}, box_stop=lambda: {"mock": 1})
        recs = {n: {"passed": True, "confirmed_at_ms": T0_MS - 1, "test_version": v,
                    "fingerprint": {k: digest(x) for k, x in gate.fingerprints[n]().items()}} for n, v in BLOCKING.items()}
        (self.tmp / "errands").mkdir(exist_ok=True)
        (self.tmp / "errands" / "verifications.json").write_text(json.dumps({"format": 1, "records": recs}))
        for p in PLACES:
            for i in range(SMOOTH_RUNS_NEEDED):
                gate.record_run(f"{p}{i}", p, True, True, T0_MS, gate.route())
                gate.set_verdict(f"{p}{i}", True)
        on = self.svc.handle("errand-switch", {"enabled": True})
        assert on["ok"], on

    # ------------------------------------------------------------ 子行程
    def _env(self, env):
        env = dict(env or {})
        env.update(PYTHONPATH=f"{SHIM}:{env.get('PYTHONPATH', '')}", DUCKD_SOCKET=str(self.dir / "ctl"), DUCK_E2E_CLOCK=str(self.dir / "clk"),
                   DUCK_E2E_PORTS=json.dumps(self.ports))
        return env

    def _spawn(self, cmd, env=None):
        p = vm.default_spawn(cmd, self._env(env))
        self.runs.append(SimpleNamespace(cmd=cmd, p=p, t=self.t))
        return p

    def background(self, fn):
        out = []
        th = threading.Thread(target=lambda: out.append(fn()), name="duckd-tapgo-check", daemon=True)
        th.start()
        while th.is_alive():
            self._serve(0.01)
        return out[0]

    def _busy(self):
        """子行程還在跑（或它的輸出還沒讀完）：時間由它推進。"""
        return any(r.p.poll() is None for r in self.runs) or any(t.name in ("duckd-tapgo-check", "duckd-tapgo-out") for t in threading.enumerate())

    def _serve(self, wait):
        ready, _, _ = select.select([self.clock, *self.conns], [], [], wait)
        for s in ready:
            if s is self.clock:
                c, _ = s.accept()
                self.conns[c] = c.makefile("r")
                continue
            line = self.conns[s].readline()
            if not line:
                self.conns.pop(s)
                s.close()
                continue
            self._advance(float(line))
            try:
                s.sendall(f"{self.goal_t!r}\n".encode())
            except OSError:
                pass
        return bool(ready)

    # ------------------------------------------------------------ 時間
    def _advance(self, dt):
        self.goal_t += dt
        while self.t + DT <= self.goal_t + 1e-9:
            self._tick()

    def _tick(self):
        h = self.h
        h.t = self.t
        if self.t >= h._next_hb:
            h.heartbeat()
            h._next_hb = self.t + 0.5
        h.tick()
        self.t = h.t = round(self.t + DT, 6)
        self.bus.advance(DT)
        self.car.apply(SimpleNamespace(vx=0.0, yaw_rate=0.0, head=SimpleNamespace(head_yaw=0.0)))
        self._perceive()
        n = round(self.t / DT)
        if n % 25 == 0:
            self.svc.step()
        if n % 250 == 0:
            self._plug()

    def _step(self):
        if self._busy():
            if not self._serve(0.1):
                self.relay.keepalive()
            return
        t0 = time.monotonic()
        self._advance(DT)
        if self.realtime:
            time.sleep(max(0.0, DT - (time.monotonic() - t0)))

    def go(self, seconds):
        end = self.t + seconds
        while self.t < end - 1e-9:
            self._step()

    def until(self, cond, seconds, real_s=REAL_WAIT_S):
        """推進到 `cond()` 成立；`seconds` 是測試的時間上限，`real_s` 是真的時間上限。"""
        end, stop = self.t + seconds, time.monotonic() + real_s
        while not cond():
            assert self.t < end and time.monotonic() < stop, f"等太久：{self.where()}"
            self._step()

    # ------------------------------------------------------------ 感測（mock）
    def _send(self, port, msg):
        try:
            self.tx.sendto(json.dumps(msg).encode(), ("127.0.0.1", self.ports[port]))
        except OSError:
            pass

    def _requests(self):
        out = []
        while True:
            try:
                out.append(self.rx.recv(65536))
            except OSError:
                return out

    def _perceive(self):
        n = round(self.t / DT)
        if n % 5 == 0:
            p = self.car.pose
            self.front.boxes = [r for r in self.walls if math.hypot(max(r[0] - p.x, 0, p.x - r[2]), max(r[1] - p.y, 0, p.y - r[3])) < 1.6]
            head = (self.core.head_view(self.t).get("actual_deg") or {}).get("head_pitch", 0.0)
            self.front.mode = "ok" if head < -30 else "head_pose"
            self._send(8796, self.front.message(self.t))
        if n % 10 == 0:
            status = localctl.handle(self.core, None, {"cmd": "status"}, now=self.t)
            if self.finder.update(status):
                self.finder.step(SimpleNamespace(t_capture=self.t, left=None, right=None, mock=True), None, True)

    def _plug(self):
        """假的 Nous 每 5 秒報一次插座（mock）：連兩次一樣才算。"""
        self.plug_reads = [*self.plug_reads, (self.t, self.on_dock() and self.plug_sees)][-2:]
        if len(self.plug_reads) == 2 and self.plug_reads[0][1] == self.plug_reads[1][1]:
            on, age = self.plug_reads[1][1], self.t - self.plug_reads[0][0]
            self.h.cmd("dock_power", {"state": "drawing" if on else "idle", "watts": 5.0 if on else 0.0, "plug_on": True, "source": "lan",
                                      "reading_age_s": 0.1, "evidence_age_s": age, "valid_s": 60})

    def on_dock(self):
        return self.plug.update(self.car.pose)

    # ------------------------------------------------------------ 給測試用
    def xy(self):
        p = self.car.pose
        return p.x, p.y, p.yaw

    def book(self, place):
        """預約一張 1 秒後到點的單子。"""
        return self.svc.book.create(place, self.svc.wall_ms() + 1000, "settings_page", self.svc.wall_ms(), self.svc.probes.places())["id"]

    def errand(self, eid):
        return self.svc.book.get(eid)

    def stage(self):
        r = self.svc.launcher.r
        return None if r is None else r["stage"]

    def where(self):
        return {"t": self.t, "stage": self.stage(), "errands": self.svc.book.all(), "r": self.svc.launcher.r, "xy": self.xy()}

    def until_calling(self, eid, seconds=400):
        """到點、準備、去程，一直到開始叫人；之後照真的時間跑。"""
        self.until(lambda: self.stage() == "calling" or self.errand(eid)["state"] == "ended", seconds)
        assert self.stage() == "calling", (self.errand(eid), [c[1] for c in self.checks])
        self.realtime = True

    def answer(self):
        """第一次叫完、正在聽的時候，有人回答（假引擎認到「起來了」）；之後回到快轉。"""
        call = self.svc.launcher.caller.c
        self.until(lambda: call["phase"] == "listen" and call["ack"]["listening"], 30)
        self.voice.engines["ANSWER"].fire = "ANSWER_QILAILE"
        self.until(lambda: self.stage() != "calling", 5)
        self.realtime = False

    def stop_phrase(self):
        self.voice.engines["STOP"].fire = "STOP_YAZI_TING"

    def until_ended(self, eid, seconds=900):
        self.until(lambda: self.errand(eid)["state"] == "ended", seconds)
        e = self.errand(eid)
        c = self.core
        assert self.svc.launcher.r is None and c.missions.m is None and c.missions.hb is None
        return e["result"], e.get("reason"), e.get("outcome") or {}

    def moved(self):
        x, y, _ = self.xy()
        return math.hypot(x - self.start[0], y - self.start[1])

    def close(self):
        for r in self.runs:
            r.p.kill()
        self.ctl.stop()
        self.voice.close()
        self.percept.stop()
        self.relay.close()
        for s in (self.clock, self.rx, self.tx, *self.holds, *self.conns):
            s.close()
        shutil.rmtree(self.dir, ignore_errors=True)
