#!/usr/bin/env python3
"""构建可对外分发的 anime115 发布包（只含公开代码、构建产物、测试与脱敏模板）。

用法：
  python tools/build_release.py [--version 2.9.0] [--out dist/release]
产出：
  <out>/anime115-<version>/...（干净目录）
  <out>/anime115-<version>.tar.gz
  <out>/anime115-<version>.zip
  <out>/MANIFEST.txt（文件列表与 sha256）
排除：node_modules、test-results、.auth-state.json、__pycache__、本地工作目录、中间产物、reference、isolation、临时脚本与日志等。
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import os
import shutil
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 根目录白名单（只收这些公开文件/目录）
ROOT_FILES = [".gitignore", "README.md", "README.en.md", "CHANGELOG.md"]
ROOT_DIRS = [".github", "server", "ab-ui", "collector", "deploy"]
TOOLS_FILES = ["ci.sh", "ci.ps1", "build_release.py"]

# 所有目录通用排除
ALWAYS_EXCLUDE_DIRS = {
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    "test-results",
    "playwright-report",
    ".venv",
    "venv",
}
ALWAYS_EXCLUDE_FILES = {
    ".DS_Store",
    "Thumbs.db",
    ".auth-state.json",
    "app.zip",
}
# 额外前缀/通配排除
ALWAYS_EXCLUDE_GLOBS = ["*.pyc", "*.pyo", "*.log", "*.tgz", "*.zip", "*.bak", "*.bak-*"]


def _skip(rel: Path) -> bool:
    parts = rel.parts
    if any(p in ALWAYS_EXCLUDE_DIRS for p in parts):
        return True
    name = rel.name
    if name in ALWAYS_EXCLUDE_FILES:
        return True
    if "e2e" in parts and rel.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
        return True  # 视觉回归基线含页面截图，不随发布包分发
    if any(fnmatch.fnmatch(name, pat) for pat in ALWAYS_EXCLUDE_GLOBS):
        # server/requirements.in / deploy 等不匹配；仅排除散落的 zip/log/bak
        return True
    return False


def copy_tree(src: Path, dst: Path) -> None:
    if not src.exists():
        return
    for cur, dirs, files in os.walk(src):
        cur_p = Path(cur)
        rel_cur = cur_p.relative_to(src)
        dirs[:] = [d for d in dirs if not _skip(rel_cur / d)]
        target_dir = dst / rel_cur
        target_dir.mkdir(parents=True, exist_ok=True)
        for f in files:
            rel = rel_cur / f
            if _skip(rel):
                continue
            shutil.copy2(cur_p / f, target_dir / f)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build(version: str, out: Path) -> None:
    out = out.resolve()
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)
    pkg = out / f"anime115-{version}"
    pkg.mkdir()

    for name in ROOT_FILES:
        src = ROOT / name
        if src.is_file():
            shutil.copy2(src, pkg / name)
    for name in ROOT_DIRS:
        copy_tree(ROOT / name, pkg / name)
    tools_dir = pkg / "tools"
    tools_dir.mkdir(exist_ok=True)
    for name in TOOLS_FILES:
        src = ROOT / "tools" / name
        if src.is_file():
            shutil.copy2(src, tools_dir / name)

    # 清单
    files = sorted(p for p in pkg.rglob("*") if p.is_file())
    manifest_lines = [f"{sha256(p)}  {p.relative_to(pkg).as_posix()}" for p in files]
    (out / "MANIFEST.txt").write_text("\n".join(manifest_lines) + "\n", encoding="utf-8")

    # tar.gz
    tar_path = out / f"anime115-{version}.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        tf.add(pkg, arcname=pkg.name)

    # zip
    zip_path = out / f"anime115-{version}.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in files:
            zf.write(p, f"{pkg.name}/{p.relative_to(pkg).as_posix()}")

    print(f"release dir: {pkg}")
    print(f"files: {len(files)}")
    print(f"tar.gz: {tar_path} ({tar_path.stat().st_size} bytes)")
    print(f"zip: {zip_path} ({zip_path.stat().st_size} bytes)")
    print(f"manifest: {out / 'MANIFEST.txt'}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", default="4.4.3")
    ap.add_argument("--out", default="dist/release")
    args = ap.parse_args()
    build(args.version, (ROOT / args.out) if not Path(args.out).is_absolute() else Path(args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())