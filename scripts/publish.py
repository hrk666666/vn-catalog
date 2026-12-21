#!/usr/bin/env python3
"""发布 vn-catalog：校验 source/catalog.json → 生成内容寻址清单 → 提交推送 → purge。

用法：
  python3 scripts/publish.py                # 校验 + 生成 catalog.<hash8>.json（不提交）
  python3 scripts/publish.py --push         # 上面 + 两次提交 + 推送 + purge version.json 缓存
  python3 scripts/publish.py --check        # 只校验，不写文件

环境变量：GITHUB_TOKEN（--push 时必需，只用于本次 git push 的 URL，不写入任何文件）
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

try:
    import blake3

    def hash8(data: bytes) -> str:
        return blake3.blake3(data).hexdigest()[:8]

    HASH_NAME = "blake3"
except ImportError:  # 退化为 sha256，README 已注明不要混用
    import hashlib

    def hash8(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()[:8]

    HASH_NAME = "sha256"

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "source" / "catalog.json"
VERSION = ROOT / "version.json"
OWNER = "hrk666666"
REPO = "vn-catalog"
BRANCH = "main"

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


class PublishError(Exception):
    pass


def load_source() -> dict:
    try:
        raw = SOURCE.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise PublishError(f"缺少源文件：{SOURCE}")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PublishError(f"source/catalog.json 不是有效 JSON：{exc}")
    return data


def content_addressed_path(game_id: str, stem: str, suffix: str, data: bytes) -> str:
    """构造内容寻址相对路径：games/<id>/<stem>.<hash8><suffix>"""
    return f"games/{game_id}/{stem}.{hash8(data)}{suffix}"


def check_file(game_id: str, rel: str, stem: str, suffix: str) -> None:
    """校验相对路径指向的文件存在、命名与内容 hash 一致。"""
    path = ROOT / rel
    if not path.is_file():
        raise PublishError(f"{game_id}: 缺少文件 {rel}")
    expected_prefix = f"games/{game_id}/{stem}."
    if not rel.startswith(expected_prefix) or not rel.endswith(suffix):
        raise PublishError(f"{game_id}: 路径不符合内容寻址命名：{rel}")
    actual = hash8(path.read_bytes())
    if f".{actual}{suffix}" not in rel:
        raise PublishError(f"{game_id}: {rel} 的 hash 与内容不符（应为 {stem}.{actual}{suffix}）")


DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
NOTICE_LEVELS = ("info", "important", "critical")
BUTTON_ACTIONS = ("link", "browse", "update", "dismiss", "snooze", "copy")
BUTTON_STYLES = ("primary", "tonal", "text")


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_date(where: str, value: object) -> None:
    if value is None:
        return
    if not isinstance(value, str) or not DATE_RE.match(value):
        raise PublishError(f"{where} 必须是 YYYY-MM-DD 日期")


def validate_app(app: object) -> None:
    """应用更新信息（手机端检查更新用）。整段可选，缺省表示暂无更新说明。"""
    if app is None:
        return
    if not isinstance(app, dict):
        raise PublishError("app 必须是对象")
    if not str(app.get("package") or "").strip():
        raise PublishError("app.package 不能为空")
    if not str(app.get("versionName") or "").strip():
        raise PublishError("app.versionName 不能为空")
    if not _is_int(app.get("versionCode")) or app["versionCode"] <= 0:
        raise PublishError("app.versionCode 必须是正整数")
    min_code = app.get("minSupportedVersionCode")
    if min_code is not None and (not _is_int(min_code) or min_code < 0):
        raise PublishError("app.minSupportedVersionCode 必须是非负整数")
    if app.get("force") is not None and not isinstance(app.get("force"), bool):
        raise PublishError("app.force 必须是布尔值")
    if not str(app.get("url") or "").startswith(("http://", "https://")):
        raise PublishError("app.url 必须是 http(s) 网盘外链")
    if app.get("notes") is not None and not isinstance(app.get("notes"), str):
        raise PublishError("app.notes 必须是 markdown 字符串")
    _check_date("app.publishedAt", app.get("publishedAt"))


def validate_notices(notices: object) -> None:
    """公告列表（手机端公告中心与启动弹窗用）。每条的 buttons 决定弹窗按钮。"""
    if notices is None:
        return
    if not isinstance(notices, list):
        raise PublishError("notices 必须是数组")
    seen: set[str] = set()
    for idx, notice in enumerate(notices):
        where = f"notices[{idx}]"
        if not isinstance(notice, dict):
            raise PublishError(f"{where} 必须是对象")
        nid = notice.get("id")
        if not isinstance(nid, str) or not ID_RE.match(nid):
            raise PublishError(f"{where}.id 不合法：{nid!r}")
        if nid in seen:
            raise PublishError(f"重复的公告 id：{nid}")
        seen.add(nid)
        if not str(notice.get("title") or "").strip():
            raise PublishError(f"{nid}: title 不能为空")
        body = notice.get("body")
        if not isinstance(body, str) or not body.strip():
            raise PublishError(f"{nid}: body（markdown）不能为空")
        _check_date(f"{nid}: publishedAt", notice.get("publishedAt"))
        level = notice.get("level", "info")
        if level not in NOTICE_LEVELS:
            raise PublishError(f"{nid}: level 必须是 {'/'.join(NOTICE_LEVELS)}")
        if notice.get("pinned") is not None and not isinstance(notice.get("pinned"), bool):
            raise PublishError(f"{nid}: pinned 必须是布尔值")
        for key in ("minVersionCode", "maxVersionCode"):
            val = notice.get(key)
            if val is not None and (not _is_int(val) or val < 0):
                raise PublishError(f"{nid}: {key} 必须是非负整数")
        buttons = notice.get("buttons", [])
        if not isinstance(buttons, list):
            raise PublishError(f"{nid}: buttons 必须是数组")
        if len(buttons) > 4:
            raise PublishError(f"{nid}: buttons 最多 4 个（弹窗放不下）")
        for bidx, button in enumerate(buttons):
            bwhere = f"{nid}.buttons[{bidx}]"
            if not isinstance(button, dict):
                raise PublishError(f"{bwhere} 必须是对象")
            if not str(button.get("label") or "").strip():
                raise PublishError(f"{bwhere}.label 不能为空")
            action = button.get("action")
            if action not in BUTTON_ACTIONS:
                raise PublishError(f"{bwhere}.action 必须是 {'/'.join(BUTTON_ACTIONS)}")
            if action == "link" and not str(button.get("url") or "").startswith(("http://", "https://")):
                raise PublishError(f"{bwhere}: action=link 时必须提供 http(s) url")
            style = button.get("style", "text")
            if style not in BUTTON_STYLES:
                raise PublishError(f"{bwhere}.style 必须是 {'/'.join(BUTTON_STYLES)}")


def validate(catalog: dict) -> None:
    if not isinstance(catalog, dict):
        raise PublishError("清单根节点必须是对象")
    if catalog.get("schema") != 2:
        raise PublishError(f"schema 必须为 2（当前 {catalog.get('schema')!r}）")
    if not isinstance(catalog.get("games"), list):
        raise PublishError("games 必须是数组")
    validate_app(catalog.get("app"))
    validate_notices(catalog.get("notices"))
    seen: set[str] = set()
    for idx, game in enumerate(catalog["games"]):
        where = f"games[{idx}]"
        if not isinstance(game, dict):
            raise PublishError(f"{where} 必须是对象")
        gid = game.get("id")
        if not isinstance(gid, str) or not ID_RE.match(gid):
            raise PublishError(f"{where}.id 不合法：{gid!r}")
        if gid in seen:
            raise PublishError(f"重复的作品 id：{gid}")
        seen.add(gid)
        if not str(game.get("title") or "").strip():
            raise PublishError(f"{gid}: title 不能为空")
        for key, stem, suffix in (("cover", "cover", ".webp"), ("metaUrl", "meta", ".json")):
            rel = game.get(key)
            if not isinstance(rel, str) or not rel:
                raise PublishError(f"{gid}: {key} 不能为空")
            check_file(gid, rel, stem, suffix)
        if not str(game.get("packageUrl") or "").startswith(("http://", "https://")):
            raise PublishError(f"{gid}: packageUrl 必须是 http(s) 外链")
        pkg = game.get("package")
        if not isinstance(pkg, dict):
            raise PublishError(f"{gid}: 缺少 package")
        if not isinstance(pkg.get("size"), int) or pkg["size"] <= 0:
            raise PublishError(f"{gid}: package.size 必须是正整数")
        if not isinstance(pkg.get("fileCount"), int) or pkg["fileCount"] <= 0:
            raise PublishError(f"{gid}: package.fileCount 必须是正整数")
        if not HEX64_RE.match(str(pkg.get("blake3") or "")):
            raise PublishError(f"{gid}: package.blake3 必须是 64 位小写十六进制")
        if not str(pkg.get("encryption") or "").strip():
            raise PublishError(f"{gid}: package.encryption 不能为空")
        if not str(pkg.get("keyId") or "").strip():
            raise PublishError(f"{gid}: package.keyId 不能为空")


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=False
    )
    if check and proc.returncode != 0:
        raise PublishError(f"git {' '.join(args)} 失败：{proc.stderr.strip()}")
    return proc


def has_changes() -> bool:
    return bool(git("status", "--porcelain").stdout.strip())


def main() -> int:
    parser = argparse.ArgumentParser(description="发布 vn-catalog 清单")
    parser.add_argument("--push", action="store_true", help="提交、推送并 purge 缓存")
    parser.add_argument("--check", action="store_true", help="只校验，不写文件")
    parser.add_argument("--no-purge", action="store_true", help="跳过 jsDelivr purge")
    args = parser.parse_args()

    catalog = load_source()
    validate(catalog)
    body = json.dumps(catalog, ensure_ascii=False, indent=2) + "\n"
    digest = hash8(body.encode("utf-8"))
    name = f"catalog.{digest}.json"
    target = ROOT / name

    old_version = {}
    if VERSION.exists():
        try:
            old_version = json.loads(VERSION.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            old_version = {}

    print(f"源清单校验通过（hash 算法 {HASH_NAME}）")
    print(f"清单文件：{name}（{len(catalog['games'])} 部作品）")
    if args.check:
        return 0

    if target.exists():
        print("内容寻址文件已存在（内容未变），跳过写入")
    else:
        target.write_text(body, encoding="utf-8")
        print(f"已写入 {name}")

    if not args.push:
        print("未指定 --push，仅生成文件")
        return 0

    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        raise PublishError("--push 需要 GITHUB_TOKEN 环境变量")

    if has_changes():
        git("add", "-A")
        git(
            "-c", "user.name=hrk666666",
            "-c", "user.email=hrk666666@users.noreply.github.com",
            "commit", "-m", f"catalog: {name}",
        )
    sha = git("rev-parse", "HEAD").stdout.strip()
    version = {
        "schema": 2,
        "v": int(old_version.get("v") or 0) + 1,
        "sha": sha,
        "file": name,
        "updated": datetime.date.today().isoformat(),
    }
    if old_version.get("file") != name or old_version.get("sha") != sha:
        VERSION.write_text(
            json.dumps(version, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        git("add", "version.json")
        git(
            "-c", "user.name=hrk666666",
            "-c", "user.email=hrk666666@users.noreply.github.com",
            "commit", "-m", f"release: v{version['v']} -> {name}",
        )
    else:
        print("version.json 已指向当前清单，无需更新")

    remote = f"https://x-access-token:{token}@github.com/{OWNER}/{REPO}.git"
    git("push", remote, f"HEAD:{BRANCH}")
    print(f"已推送 {sha[:8]}（v{version['v']}）")

    if not args.no_purge:
        purge = f"https://purge.jsdelivr.net/gh/{OWNER}/{REPO}@{BRANCH}/version.json"
        try:
            with urllib.request.urlopen(purge, timeout=20) as resp:
                print(f"jsDelivr purge：{resp.status}")
        except Exception as exc:  # 网络失败不影响发布结果
            print(f"jsDelivr purge 失败（可稍后手动重试）：{exc}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except PublishError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        sys.exit(1)
