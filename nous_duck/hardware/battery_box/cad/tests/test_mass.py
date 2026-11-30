def test_box_weight_budget(result):
    """新電池盒（含電池匣、頂蓋）實心體積上限：上游 body_back 的 1.15 倍；「往後 10 mm」版本 1.25 倍。"""
    total = sum(e["solid_volume_cm3"] for e in result.summary["parts"])
    limit = 1.25 if result.shift else 1.15
    assert total <= result.summary["upstream_body_back_solid_cm3"] * limit
