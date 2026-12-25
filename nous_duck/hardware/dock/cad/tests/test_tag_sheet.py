"""上椅背標籤的列印檔：尺寸、編號、位置，repo 裡的 PDF 和程式一致。沒有真的列印。"""

import re

import numpy as np

from dock_cad import params as P
from dock_cad import tag_sheet as T
from dock_cad.build import OUT_DIR
from dock_cad.tag import detect_id

PDF = OUT_DIR.parent / "tags" / "dock_tags_A_v1_A4.pdf"


def _committed() -> str:
    return PDF.read_bytes().decode("ascii")


def test_committed_pdf_has_the_same_pattern():
    assert T.pattern_stream() in _committed()


def test_page_is_a4_and_not_scaled():
    s = _committed()
    w, h = map(float, re.search(r"/MediaBox \[0 0 ([\d.]+) ([\d.]+)\]", s).groups())
    assert abs(w * 25.4 / 72 - 297) < 0.01 and abs(h * 25.4 / 72 - 210) < 0.01
    assert "/PrintScaling /None" in s


def test_drawn_tags_read_back_with_the_right_size_and_side():
    """照 PDF 裡的長方形畫回格子：左 100、右 101，黑框 75 mm、中心相距 100 mm，四周一格白邊。"""
    text = _committed()
    cells = np.ones((10, 2, 10), dtype=np.uint8)
    boxes = [[], []]
    for q in re.findall(r"^([\d.]+) ([\d.]+) ([\d.]+) ([\d.]+) re$", text, re.M):
        x, y, w, h = map(float, q)
        k = int(x > T.PAGE[0] / 2)
        c, n = round((x - T.X0 - k * T.PITCH_MM) / T.CELL_MM), round(w / T.CELL_MM)
        cells[round((T.Y1 - y) / h) - 1, k, c:c + n] = 0
        boxes[k].append((x, y, x + w, y + h))
    assert [detect_id(cells[:, k]) for k in (0, 1)] == [[100], [101]]
    mids = []
    for b in map(np.array, boxes):
        lo, hi = b[:, :2].min(0), b[:, 2:].max(0)
        assert np.allclose(hi - lo, 75.0, atol=0.01)
        mids.append((lo + hi) / 2)
    assert np.allclose(mids[1] - mids[0], (100.0, 0.0), atol=0.01)
    assert cells[0].all() and cells[-1].all() and cells[:, :, 0].all() and cells[:, :, -1].all()


def test_strip_fits_the_upper_backrest_as_described():
    """貼法寫的數字：左右各約 3 mm、上下各 33 mm，中心離地 340 mm。"""
    side = P.BACK_HALF_W - T.STRIP_W / 2
    top, bottom = P.UPPER_TOP_Z - P.TAG_CENTER_Z - T.STRIP_H / 2, P.TAG_CENTER_Z - T.STRIP_H / 2 - P.MID_TOP_Z
    assert round(side) == 3 and round(top) == round(bottom) == 33 and P.TAG_CENTER_Z == 340.0
