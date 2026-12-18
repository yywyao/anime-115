import pytest

from anime115.service import naming

# 12 条真实标题样本：前两条为回归用例，其余取自真实采集标题
REAL_TITLES = [
    "[沸班亚马制作组] 葬送的芙莉莲 第一季 [IQIYI WebRip 2160p HEVC OPUS][简繁内封字幕]",
    "[银色子弹字幕组][名侦探柯南][第132-134集 魔术爱好者杀人事件][BDRIP][简繁日多语MKV][PGS][1080P]",
    "[悠哈璃羽字幕社&西农YUI汉化组&LoliHouse] 高分少女Ⅱ / High Score Girl II - 07-09 [WebRip 1080p HEVC-10bit AAC][简繁内封字幕]",
    "【悠哈璃羽字幕社&西农YUI汉化组】[高分少女Ⅱ_High Score Girl II][07-09][x264 1080p][CHT]",
    "【喵萌奶茶屋】★10月新番★[高分少女 II/ハイスコアガール II/Hi Score Girl 2][24][1080p][繁体]",
    "【MMSUB】★10月新番★[高分少女 第2季 / ハイスコアガール II / High Score Girl II][09][END][WebRip 1080p AVC-8bit AAC][简繁外挂字幕]",
    "高分少女 第一季 High Score Girl 1-15 [BD 1920x1080 HEVC x265 10bit][简体内封字幕]",
    "[LoliHouse] 葬送的芙莉莲 / Sousou no Frieren - 01 [WebRip 1080p HEVC-10bit AAC][简繁内封字幕]",
    "[ANi] 药屋少女的呢喃 第二季 - 24 [1080P][Baha][WEB-DL][AAC AVC][CHT][MP4]",
    "[桜都字幕组] 迷宫饭 / Dungeon Meshi [01][1080p][简繁内嵌]",
    "[星空字幕组][我推的孩子][第01话][1080P][简日双语]",
    "[DMG&VCB-Studio] 紫罗兰永恒花园 / Violet Evergarden [01-13][Ma10p 1080p][x265 flac]",
]


def test_sample_titles_parse_without_error():
    for t in REAL_TITLES:
        info = naming.parse_release(t)
        assert info.raw == t
        assert info.resolution, t


def test_chinese_season_parses():
    info = naming.parse_release(REAL_TITLES[0])
    assert info.season == 1
    assert info.episode is None
    assert info.resolution == "2160p"
    assert info.group == "沸班亚马制作组"

    info2 = naming.parse_release(REAL_TITLES[5])
    assert info2.season == 2
    assert info2.episode == 9

    info3 = naming.parse_release(REAL_TITLES[6])
    assert info3.season == 1


def test_chinese_episode_range_parses():
    info = naming.parse_release(REAL_TITLES[1])
    assert info.episode == 132
    assert info.episode_end == 134
    assert info.resolution == "1080p"
    assert info.group == "银色子弹字幕组"


def test_dash_range_and_episode():
    info = naming.parse_release(REAL_TITLES[2])
    assert info.group.startswith("悠哈璃羽字幕社")
    assert info.resolution == "1080p"
    assert info.episode is not None


def test_single_episode_chinese():
    info = naming.parse_release(REAL_TITLES[10])
    assert info.group == "星空字幕组"
    assert info.episode == 1
    assert info.resolution == "1080p"


@pytest.mark.parametrize(
    "title,expected",
    [
        ("葬送的芙莉莲 第一季", 1),
        ("高分少女 第2季", 2),
        ("进击的巨人 第三季", 3),
        ("Mushoku Tensei 2nd Season", 2),
        ("Some Show Season 4", 4),
        ("Some Show S02", 2),
        ("[Group] Show - 01 [1080p]", None),
    ],
)
def test_season_from_title(title, expected):
    assert naming.season_from_title(title) == expected


def test_rss_season_helper_unified():
    from anime115 import rss

    assert rss._season_from_title("葬送的芙莉莲 第一季") == 1
    assert rss._season_from_title("Some Show Season 4") == 4


def test_subtitle_detection_and_language_tag():
    assert naming.is_subtitle("[FSD粉雪社] 名侦探光之美少女 - 01 [CHS].ass")
    assert naming.is_subtitle("[Group] Show - 01.sc.srt")
    assert not naming.is_video("[FSD粉雪社] 名侦探光之美少女 - 01 [CHS].ass")
    info = naming.parse_release("[FSD粉雪社][名侦探光之美少女][01][简日双语].ass")
    assert info.ext == ".ass" and info.episode == 1 and info.title_hint == "名侦探光之美少女"
    assert naming.subtitle_lang_tag("Show - 01 [CHS].ass") == "CHS"
    assert naming.subtitle_lang_tag("Show - 01 [CHT].ass") == "CHT"
    assert naming.subtitle_lang_tag("Show - 01 [JPSC].ass") == "CHS&JP"
    assert naming.subtitle_lang_tag("Show - 01 [zh-Hant].ass") == "CHT"

def test_season_from_title_without_episode_marker():
    """标题里只有「第二季」、集号在独立括号里时也要识别季数（采集器与服务端一致）。"""
    info = naming.parse_release("【幻樱字幕组】【4月新番】【间谍过家家 第二季】【01】【BIG5_MP4】【1280X720】")
    assert info.season == 2
    assert info.episode == 1
    assert naming.season_from_title("药屋少女的呢喃 第2季") == 2
    assert naming.season_from_title("Spy x Family Season 2") == 2
