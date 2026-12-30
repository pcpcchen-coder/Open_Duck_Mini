"""投影指令（ADR-0040）格式不對時，標題、內文與圖片不能出現在回覆或 log。"""
import json
import logging

import pytest

from conftest import make_harness

SECRET = "只有家人能看的字"


def bad(**params):
    return {"protocol_version": "0.1", "type": "command", "sent_at_ms": 1, "request_id": "req_show_0001", "action": "show", "ttl_ms": 5000, "params": params}


@pytest.mark.parametrize("msg", [
    bad(kind="card", title=SECRET, later=1), bad(kind="card", title=[SECRET]), bad(kind="card", lines=SECRET), bad(kind="card", title=SECRET * 40),
    bad(kind="card", title="a", icon=SECRET), bad(kind=SECRET), bad(kind="image", jpeg_b64=SECRET),
    {**bad(kind="card", title=SECRET), "action": "shou"}, {**bad(kind="card", title=SECRET), "protocol_version": "9"},
])
def test_format_errors_do_not_quote_the_content(msg, caplog):
    caplog.set_level(logging.DEBUG)
    h = make_harness()
    h.core.on_open(h.t) if not h.core.connected else None
    out = h.core.on_text(json.dumps(msg, ensure_ascii=False), h.t)
    acks = [m for m in out if m["type"] == "ack"]
    assert len(acks) == 1 and acks[0]["status"] == "rejected"
    assert SECRET[:4] not in json.dumps(acks, ensure_ascii=False) + caplog.text
