"""duckd ↔ 步態 host 的本機通道（duckd/gait_link.py）：真的 UNIX datagram socket，不碰硬體。"""
import json
import shutil
import tempfile
from pathlib import Path

import pytest

from duckd import gait_link as gl


@pytest.fixture
def run_dir():
    d = Path(tempfile.mkdtemp(prefix="gl", dir="/tmp"))  # UNIX socket 路徑有長度上限
    yield d
    shutil.rmtree(d, ignore_errors=True)


def test_validate_walk_and_reject_bad_messages():
    m = gl.validate({"kind": "walk", "vx": 0.1, "vy": 0, "yaw": 0, "ttl_ms": 500}, gl.TO_HOST)
    assert m["vx"] == 0.1 and m["vy"] == 0.0
    for bad in ({"kind": "walk", "vx": float("nan"), "ttl_ms": 500}, {"kind": "walk", "vx": 0, "ttl_ms": 9000},
                {"kind": "walk", "vx": True, "ttl_ms": 500}, {"kind": "status"}, {"kind": "nope"}, [1, 2]):
        with pytest.raises(gl.LinkError):
            gl.validate(bad, gl.TO_HOST)


def test_round_trip_both_ways(run_dir):
    d, h = gl.duckd_endpoint(run_dir), gl.host_endpoint(run_dir)
    try:
        assert d.send({"kind": "lease"}) and d.send({"kind": "walk", "vx": 0.05, "vy": 0, "yaw": 0, "ttl_ms": 300})
        got = h.recv_all()
        assert [m["kind"] for m in got] == ["lease", "walk"] and got[1]["seq"] == 2
        assert h.send({"kind": "status", "paused": True})
        assert d.recv_all()[0]["paused"] is True
        assert d.recv_all() == []  # 非阻塞
    finally:
        d.close()
        h.close()


def test_invalid_datagrams_are_counted_not_raised(run_dir):
    d, h = gl.duckd_endpoint(run_dir), gl.host_endpoint(run_dir)
    try:
        h.sock.sendto(b"not json", str(run_dir / gl.DUCKD_SOCK))
        h.sock.sendto(json.dumps({"kind": "walk"}).encode(), str(run_dir / gl.DUCKD_SOCK))  # 方向不對
        assert d.recv_all() == [] and d.invalid == 2
    finally:
        d.close()
        h.close()


def test_send_without_peer_only_counts(run_dir):
    d = gl.duckd_endpoint(run_dir)
    try:
        assert not d.send({"kind": "lease"}) and d.send_failed == 1
    finally:
        d.close()
