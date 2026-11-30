def test_box_not_heavier_than_upstream(result):
    """新電池盒（含電池匣、頂蓋）實心體積不超過上游 body_back。"""
    total = sum(e["solid_volume_cm3"] for e in result.summary["parts"])
    assert total <= result.summary["upstream_body_back_solid_cm3"]
