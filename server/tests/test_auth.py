import json
import time

import pytest

from anime115 import auth


def test_user_setup_login_and_session_sliding(tmp_path):
    auth.init(tmp_path)
    assert auth.need_setup() is True
    auth.create_user("admin", "secret123")
    assert auth.need_setup() is False
    assert auth.verify_login("admin", "secret123") == (True, "admin")
    assert auth.verify_login("admin", "wrong") == (False, "")
    assert auth.verify_login("nobody", "secret123") == (False, "")

    token = auth.create_session("admin")
    assert auth.get_session_user(token) == "admin"
    assert auth.get_session_user("bad-token") is None

    # 超过续期间隔后自动滑动续期并持久化
    import json

    sess_file = tmp_path / "sessions.json"
    data = json.loads(sess_file.read_text("utf-8"))
    key = next(iter(data["sessions"]))
    data["sessions"][key]["last_renew"] = int(time.time()) - 7200
    data["sessions"][key]["expires"] = int(time.time()) + 100
    old_expires = data["sessions"][key]["expires"]
    sess_file.write_text(json.dumps(data), "utf-8")
    assert auth.get_session_user(token) == "admin"
    renewed = json.loads(sess_file.read_text("utf-8"))
    assert renewed["sessions"][key]["expires"] > old_expires

    auth.revoke_session(token)
    assert auth.get_session_user(token) is None


def test_expired_session_rejected(tmp_path):
    auth.init(tmp_path)
    auth.create_user("admin", "secret123")
    token = auth.create_session("admin")
    import json

    sess_file = tmp_path / "sessions.json"
    data = json.loads(sess_file.read_text("utf-8"))
    for rec in data["sessions"].values():
        rec["expires"] = int(time.time()) - 10
    sess_file.write_text(json.dumps(data), "utf-8")
    assert auth.get_session_user(token) is None


def test_validate_rules():
    for bad in [("abc", "1234"), ("admin", ""), ("admin", "   "), ("a" * 65, "1234")]:
        try:
            auth.validate(*bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"should reject {bad}")


def test_change_password_keeps_current_session_and_revokes_others(tmp_path):
    auth.init(tmp_path)
    auth.create_user("admin", "oldpass1")
    users_before = json.loads((tmp_path / "users.json").read_text("utf-8"))
    old_hash = users_before["users"][0]["password_hash"]
    keep = auth.create_session("admin")
    other1 = auth.create_session("admin")
    other2 = auth.create_session("admin")

    revoked = auth.change_password("admin", "oldpass1", "newpass2", keep_token=keep)
    assert revoked == 2
    assert auth.get_session_user(keep) == "admin"
    assert auth.get_session_user(other1) is None
    assert auth.get_session_user(other2) is None

    assert auth.verify_login("admin", "oldpass1") == (False, "")
    assert auth.verify_login("admin", "newpass2") == (True, "admin")
    users_after = json.loads((tmp_path / "users.json").read_text("utf-8"))
    rec = users_after["users"][0]
    assert rec["password_hash"] != old_hash
    assert "newpass2" not in json.dumps(users_after)
    assert rec.get("updated_at")


def test_change_password_wrong_old_has_no_side_effects(tmp_path):
    auth.init(tmp_path)
    auth.create_user("admin", "oldpass1")
    token = auth.create_session("admin")
    users_before = (tmp_path / "users.json").read_text("utf-8")
    sessions_before = (tmp_path / "sessions.json").read_text("utf-8")

    with pytest.raises(ValueError, match="原密码不正确"):
        auth.change_password("admin", "wrongpass", "newpass2", keep_token=token)
    with pytest.raises(ValueError, match="原密码不正确"):
        auth.change_password("nobody", "oldpass1", "newpass2", keep_token=token)

    assert (tmp_path / "users.json").read_text("utf-8") == users_before
    assert (tmp_path / "sessions.json").read_text("utf-8") == sessions_before
    assert auth.verify_login("admin", "oldpass1") == (True, "admin")
    assert auth.get_session_user(token) == "admin"


def test_change_password_validation(tmp_path):
    auth.init(tmp_path)
    auth.create_user("admin", "oldpass1")
    token = auth.create_session("admin")
    users_before = (tmp_path / "users.json").read_text("utf-8")
    for bad_new, msg in [("abc", "最低 4 位"), ("    ", "不能全为空白"), ("oldpass1", "不能与原密码相同")]:
        with pytest.raises(ValueError, match=msg):
            auth.change_password("admin", "oldpass1", bad_new, keep_token=token)
    assert (tmp_path / "users.json").read_text("utf-8") == users_before
    assert auth.get_session_user(token) == "admin"
    assert auth.verify_login("admin", "oldpass1") == (True, "admin")