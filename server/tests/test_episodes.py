"""季 / 集号解析单测。"""

from anime115.service.episodes import ep_spans


def test_single_episode():
    season, eps = ep_spans("[LoliHouse] Frieren - 12 [1080p]", None)
    assert season == 1
    assert eps == {12}


def test_episode_range_expands():
    season, eps = ep_spans("[Group] Show S02E03-E05 [1080p]", None)
    assert season == 2
    assert eps == {3, 4, 5}


def test_batch_range():
    season, eps = ep_spans("[VCB-Studio] Bocchi the Rock! [01-03][1080p]", 1)
    assert season == 1
    assert eps == {1, 2, 3}


def test_fallback_season_when_title_has_none():
    season, eps = ep_spans("[Group] Show - 07 [1080p]", 4)
    assert season == 4
    assert eps == {7}


def test_chinese_season_from_title():
    season, eps = ep_spans("【幻樱字幕组】【间谍过家家 第二季】【01】【BIG5_MP4】", None)
    assert season == 2
    assert eps == {1}


def test_absurd_range_is_not_expanded():
    _, eps = ep_spans("[Group] Show - 01-900 [1080p]", None)
    assert eps == {1}