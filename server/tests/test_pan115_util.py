"""115 云下载判定工具单测。"""

from anime115.service import pan115_util as u


def test_classify_offline_state_numeric_enum():
    assert u.classify_offline_state(2, "") == "done"
    assert u.classify_offline_state("3", "") == "failed"
    assert u.classify_offline_state(4, "") == "canceled"
    assert u.classify_offline_state(1, "") == "downloading"
    assert u.classify_offline_state(0, "") == "pending"


def test_classify_offline_state_text_fallback():
    assert u.classify_offline_state(None, "下载完成") == "done"
    assert u.classify_offline_state(None, "任务失败") == "failed"
    assert u.classify_offline_state(None, "已取消") == "canceled"
    assert u.classify_offline_state(None, "排队中") == "pending"


def test_pick_115_driver_prefers_cookie_driver():
    assert u.pick_115_driver(["115 Open", "115 Cloud"]) == "115 Cloud"
    assert u.pick_115_driver(["115 Open"]) == ""
    assert u.pick_115_driver(["115Share"]) == ""
    assert u.pick_115_driver(["115"]) == "115"


def test_split_root():
    assert u.split_root("anime") == ["anime"]
    assert u.split_root("/anime/2026/") == ["anime", "2026"]
    assert u.split_root("") == ["anime"]
    assert u.split_root("a\\b/c") == ["a", "b", "c"]


def test_describe_light_falls_back_to_type_name():
    assert u.describe_light(ValueError("boom")) == "boom"
    assert u.describe_light(ValueError()) == "ValueError"