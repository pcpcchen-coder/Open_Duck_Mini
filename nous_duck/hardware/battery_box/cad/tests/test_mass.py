def test_box_weight_budget(result):
    """新電池盒（含電池匣、頂蓋）實心體積不超過上游 body_back 的 1.15 倍（2026-11-30 加了螺柱補強塊）。"""
    total = sum(e["solid_volume_cm3"] for e in result.summary["parts"])
    assert total <= result.summary["upstream_body_back_solid_cm3"] * 1.15
