#!/usr/bin/env python3
"""anime115 账号 / 会话管理脚本（宿主机上直接运行，只需 python3 + bcrypt）。

用法：
  ANIME115_ACCOUNT_DIR=/data/state/app python3 manage.py user set <username> <password> [--force]
  ANIME115_ACCOUNT_DIR=/data/state/app python3 manage.py user list
  ANIME115_ACCOUNT_DIR=/data/state/app python3 manage.py session clear

- user set：首次（无任何账号）时创建；已有账号时默认拒绝（退出码 2），加 --force 覆盖并清空全部会话。
- 只把 bcrypt 哈希（cost 12）写入 users.json，不落明文。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from anime115 import auth, paths  # noqa: E402


def cmd_user_set(args: argparse.Namespace) -> int:
    auth.init(paths.ACCOUNT_DIR)
    need_setup = auth.need_setup()
    if not need_setup and not args.force:
        print("已有账号，拒绝覆盖（如需重置请加 --force）", file=sys.stderr)
        return 2
    try:
        user = auth.create_user(args.username, args.password, replace=not need_setup or args.force)
    except ValueError as exc:
        print("错误：%s" % exc, file=sys.stderr)
        return 2
    cleared = auth.clear_sessions() if args.force else 0
    print(json.dumps({"ok": True, "user": user, "sessions_cleared": cleared, "need_setup": False}, ensure_ascii=False))
    return 0


def cmd_user_list(_args: argparse.Namespace) -> int:
    auth.init(paths.ACCOUNT_DIR)
    print(json.dumps({"account_dir": str(paths.ACCOUNT_DIR), "users": auth.list_users()}, ensure_ascii=False))
    return 0


def cmd_session_clear(_args: argparse.Namespace) -> int:
    auth.init(paths.ACCOUNT_DIR)
    cleared = auth.clear_sessions()
    print(json.dumps({"ok": True, "sessions_cleared": cleared}, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="manage.py", description="anime115 账号 / 会话管理")
    sub = parser.add_subparsers(dest="group", required=True)

    user = sub.add_parser("user", help="账号管理")
    user_sub = user.add_subparsers(dest="action", required=True)
    set_p = user_sub.add_parser("set", help="创建或重置账号")
    set_p.add_argument("username")
    set_p.add_argument("password")
    set_p.add_argument("--force", action="store_true", help="覆盖已有账号并清空全部会话")
    set_p.set_defaults(func=cmd_user_set)
    list_p = user_sub.add_parser("list", help="列出账号")
    list_p.set_defaults(func=cmd_user_list)

    session = sub.add_parser("session", help="会话管理")
    session_sub = session.add_subparsers(dest="action", required=True)
    clear_p = session_sub.add_parser("clear", help="清空全部会话")
    clear_p.set_defaults(func=cmd_session_clear)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())