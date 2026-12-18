"""标题文本匹配工具单测：不依赖 Engine 实例。"""

from anime115.service import textmatch as tm


def test_sanitize_strips_illegal_chars_and_truncates():
    assert tm.sanitize('葬送的芙莉莲 / Frieren: Beyond Journey\'s End?') == "葬送的芙莉莲 Frieren Beyond Journey's End"
    assert tm.sanitize("") == "Unknown"
    assert len(tm.sanitize("あ" * 400)) == 150


def test_levenshtein_basic_cases():
    assert tm.levenshtein("frieren", "frieren") == 0
    assert tm.levenshtein("frieren", "frierem") == 1
    assert tm.levenshtein("abc", "ac") == 1
    assert tm.levenshtein("", "abc") == 3


def test_fuzzy_score_prefers_exact_then_prefix_then_substring():
    assert tm.fuzzy_score("frieren", "frieren") == 100
    assert tm.fuzzy_score("frieren", "frieren season 2") == 92
    assert 70 < tm.fuzzy_score("frieren", "sousou no frieren") < 84
    assert tm.fuzzy_score("frieren", "bocchi the rock") == 0


def test_fuzzy_score_rejects_too_short_query_and_far_matches():
    assert tm.fuzzy_score("fz", "frieren") == 0
    assert tm.fuzzy_score("frierenn", "bocchi") == 0
    assert tm.fuzzy_score("", "frieren") == 0


def test_search_norm_folds_width_case_and_symbols():
    assert tm.search_norm("Ｓｏｕｓｏｕ　ｎｏ　Ｆｒｉｅｒｅｎ！") == "sousounofrieren"
    assert tm.search_norm("a-b_c") == "abc"


def test_str_tags_and_is_jp_anime():
    assert tm.str_tags([{"name": "日本"}, " 日漫 ", 123]) == ["日本", "日漫"]
    assert tm.is_jp_anime({"region": "jp"}) is True
    assert tm.is_jp_anime({"region": "cn"}) is False
    assert tm.is_jp_anime({"tags": [{"name": "国产"}]}) is False
    assert tm.is_jp_anime({"tags": [{"name": "日本"}]}) is True


def test_same_group_ignores_spaces_and_case():
    assert tm.same_group("LoliHouse", "[LoliHouse] Frieren - 01 [1080p]")
    assert tm.same_group("lolihouse", "[LoliHouse] Frieren - 01 [1080p]")
    assert not tm.same_group("Nekomoe", "[LoliHouse] Frieren - 01 [1080p]")