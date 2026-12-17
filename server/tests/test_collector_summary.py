import importlib.util
import json
import sys
import time
from pathlib import Path


def _load_collector(tmp_path, monkeypatch):
    monkeypatch.setenv("ANIME115_COLLECTOR_DIR", str(tmp_path / "collector"))
    monkeypatch.setenv("ANIME115_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("ANIME115_COLLECTOR_DB", str(tmp_path / "collector" / "index.sqlite"))
    path = Path(__file__).resolve().parents[2] / "collector" / "collector_v3.py"
    spec = importlib.util.spec_from_file_location("collector_v2_p38", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    mod.DB.parent.mkdir(parents=True, exist_ok=True)
    mod.META_DIR.mkdir(parents=True, exist_ok=True)
    return mod


def test_collector_summary_zh_prefers_tmdb_and_skips_non_chinese(tmp_path, monkeypatch):
    mod = _load_collector(tmp_path, monkeypatch)
    db = mod.db_rw()
    now = int(time.time())
    with db:
        db.execute(
            "INSERT INTO tmdb_overview(kind,tmdb_id,lang,overview,fetched_at) VALUES('tv',100,'zh-CN',?,?)",
            ("这是一个来自 TMDB 的中文简介。", now),
        )
        db.execute(
            "INSERT INTO tmdb_overview(kind,tmdb_id,lang,overview,fetched_at) VALUES('tv',101,'zh-CN',?,?)",
            ("これは日本語のあらすじです。", now),
        )
    assert mod._looks_chinese("这是中文简介")
    assert not mod._looks_chinese("これは日本語のあらすじです")
    assert not mod._looks_chinese("This is an English overview.")
    text, source = mod.resolve_summary_zh(db, {"summary": "日本語のあらすじです"}, [{"kind": "tv", "id": 100}], "", {})
    assert (text, source) == ("这是一个来自 TMDB 的中文简介。", "tmdb")
    text2, source2 = mod.resolve_summary_zh(db, {"summary": "这是 Bangumi 自带的中文简介"}, [], "", {})
    assert (text2, source2) == ("这是 Bangumi 自带的中文简介", "bangumi")
    text3, source3 = mod.resolve_summary_zh(db, {"summary": "日本語のあらすじです"}, [{"kind": "tv", "id": 101}], "", {})
    assert (text3, source3) == ("", "original")


def test_collector_v3_ranks_each_language_by_votes_then_size(tmp_path, monkeypatch):
    mod = _load_collector(tmp_path, monkeypatch)
    rows = [
        ("", "/low-votes.jpg", 600, 900, 9.5, 1),
        ("", "/high-votes.jpg", 1000, 1500, 5.5, 99),
    ]
    assert sorted(rows, key=lambda r: mod._art_key("poster", r))[0][1] == "/high-votes.jpg"
    same_votes = [
        ("en", "/small.jpg", 300, 450, 8.0, 10),
        ("en", "/large.jpg", 1000, 1500, 7.0, 10),
    ]
    assert sorted(same_votes, key=lambda r: mod._art_key("poster", r))[0][1] == "/large.jpg"
    wrong_orientation = [
        ("ja", "/wide-poster.jpg", 1600, 900, 9.9, 500),
        ("ja", "/portrait-poster.jpg", 600, 900, 7.0, 2),
    ]
    assert sorted(wrong_orientation, key=lambda r: mod._art_key("poster", r))[0][1] == "/portrait-poster.jpg"
    backdrop_rows = [
        ("zh", "/bd-small.jpg", 1280, 720, 8.0, 5),
        ("zh", "/bd-large.jpg", 1920, 1080, 8.0, 5),
    ]
    assert sorted(backdrop_rows, key=lambda r: mod._art_key("backdrop", r))[0][1] == "/bd-large.jpg"


def test_collector_export_index_picks_best_per_language_and_zh_summary(tmp_path, monkeypatch):
    mod = _load_collector(tmp_path, monkeypatch)
    db = mod.db_rw()
    bgm = 9001
    subject = {
        "name": "日本語タイトル",
        "name_cn": "中文标题",
        "summary": "日本語のあらすじです。",
        "images": {"large": "https://example.com/bgm.jpg"},
        "rating": {"score": 8.1},
        "tags": [],
    }
    with db:
        db.execute("CREATE VIEW IF NOT EXISTS effective_mikan AS SELECT bgm, bgm AS id FROM scope WHERE 0")
        db.execute("INSERT INTO scope(bgm,source,updated_at) VALUES(?,?,?)", (bgm, "test", 1))
        db.execute(
            "INSERT INTO bgm_meta(bgm,kind,payload,fetched_at) VALUES(?,?,?,?)",
            (bgm, "subject", json.dumps(subject, ensure_ascii=False), 1),
        )
        db.execute(
            "INSERT INTO summary_cache(bgm,summary_zh,source,updated_at) VALUES(?,?,?,?)",
            (bgm, "这是中文简介。", "tmdb", 1),
        )
        rows = [
            ("tv/100/season/1", "poster", "", "/p-low.jpg", 600, 900, 1.0, 1),
            ("tv/100/season/1", "poster", "", "/p-high.jpg", 1000, 1500, 9.0, 99),
            ("tv/100/season/1", "poster", "zh", "/pzh-bad.jpg", 1000, 500, 9.0, 99),
            ("tv/100/season/1", "poster", "zh", "/pzh-good.jpg", 1000, 1500, 8.0, 10),
            ("tv/100/season/1", "backdrop", "", "/b-low.jpg", 1280, 720, 1.0, 1),
            ("tv/100/season/1", "backdrop", "", "/b-high.jpg", 1920, 1080, 8.0, 50),
        ]
        db.executemany(
            "INSERT INTO paths(scope,category,lang,path,w,h,vote,votes) VALUES(?,?,?,?,?,?,?,?)", rows
        )
    (mod.META_DIR / ("%d.json" % bgm)).write_text("{}", "utf-8")
    monkeypatch.setattr(mod, "tmdb_targets", lambda _db, _bgm: [{"kind": "tv", "id": 100, "season": 1}])
    mod.export_index(db)
    idx = json.loads((mod.META_DIR / "index.json").read_text("utf-8"))
    item = idx["items"][str(bgm)]
    assert item["poster_langs"][""] == "/p-high.jpg"
    assert item["poster_tl"] == "/p-high.jpg"
    assert item["poster_langs"]["zh"] == "/pzh-good.jpg"
    assert item["backdrop_langs"][""] == "/b-high.jpg"
    assert item["backdrop_tl"] == "/b-high.jpg"
    assert item["summary"] == "这是中文简介。"
    assert item["summary_zh"] == "这是中文简介。"