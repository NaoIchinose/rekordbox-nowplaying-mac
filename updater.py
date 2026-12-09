#!/usr/bin/env python3
"""NOW PLAYING 自動更新 (差分配信)。

GitHub 上の version.json を見て新しい版があれば、app/ 配下だけの
差分ZIPをダウンロードし、SHA-256 を検証してからアプリ内に適用する。
重い Python 本体は差し替えないので、更新は数秒で終わる。
大きな変更で差分にできない版は version.json の full_install_required で
知らせ、手動インストールに誘導する (このモジュールでは適用しない)。
"""
import hashlib
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile

MANIFEST_URL = ("https://raw.githubusercontent.com/NaoIchinose/"
                "rekordbox-nowplaying-mac/main/version.json")
_UA = {"User-Agent": "RekordboxNowPlaying-Updater"}
CHECK_INTERVAL = 600  # 秒

_cache = {"info": None, "at": 0.0}
_lock = threading.Lock()


def parse_version(v):
    parts = []
    for p in str(v or "").strip().split("."):
        try:
            parts.append(int(p))
        except ValueError:
            parts.append(0)
    return tuple(parts) or (0,)


def fetch_manifest(timeout=5):
    req = urllib.request.Request(MANIFEST_URL, headers=_UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def check(current_version, force=False):
    """更新情報を返す。結果は CHECK_INTERVAL 秒キャッシュする。"""
    now = time.time()
    with _lock:
        if (not force and _cache["info"] is not None
                and now - _cache["at"] < CHECK_INTERVAL):
            return _cache["info"]
    info = {"available": False, "version": None, "notes": "",
            "delta_url": None, "sha256": None,
            "full_install_required": False, "error": None,
            "checked_at": now}
    try:
        m = fetch_manifest()
        latest = str(m.get("version") or "")
        info["version"] = latest or None
        info["notes"] = str(m.get("notes") or "")
        info["delta_url"] = m.get("delta_url") or None
        info["sha256"] = (m.get("sha256") or "").lower() or None
        info["full_install_required"] = bool(m.get("full_install_required"))
        info["available"] = bool(latest) and \
            parse_version(latest) > parse_version(current_version)
    except Exception as e:
        info["error"] = str(e)
    with _lock:
        _cache["info"] = info
        _cache["at"] = now
    return info


def cached_info():
    with _lock:
        return _cache["info"]


# ---------- アプリ本体の場所 ----------

def app_dir():
    """このファイルのあるフォルダ (= Resources/app)"""
    return os.path.dirname(os.path.abspath(__file__))


def bundle_path():
    """*.app バンドルのパス。アプリ版でなければ None。"""
    contents = os.path.dirname(os.path.dirname(app_dir()))
    bundle = os.path.dirname(contents)
    exe = os.path.join(contents, "MacOS", "RekordboxNowPlaying")
    if bundle.endswith(".app") and os.path.isfile(exe):
        return bundle
    return None


def _plist_path():
    contents = os.path.dirname(os.path.dirname(app_dir()))
    return os.path.join(contents, "Info.plist")


# ---------- 適用 ----------

def apply_update(info):
    """差分ZIPをダウンロード・検証して app/ に適用する。
    成功したら True。呼び出し側で再起動すること。"""
    if not info.get("delta_url"):
        raise ValueError("差分ZIPのURLがありません")
    if not info.get("sha256"):
        raise ValueError("検証用のSHA-256がありません")
    tmp = tempfile.mkdtemp(prefix="np-update-")
    try:
        zpath = os.path.join(tmp, "delta.zip")
        req = urllib.request.Request(info["delta_url"], headers=_UA)
        with urllib.request.urlopen(req, timeout=120) as r, \
                open(zpath, "wb") as f:
            shutil.copyfileobj(r, f)
        h = hashlib.sha256()
        with open(zpath, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        if h.hexdigest().lower() != info["sha256"]:
            raise ValueError("SHA-256 が一致しません (ダウンロード破損の可能性)")
        stage = os.path.join(tmp, "stage")
        with zipfile.ZipFile(zpath) as z:
            for name in z.namelist():
                parts = name.replace("\\", "/").split("/")
                if name.endswith("/"):
                    continue
                if parts[0] != "app" or ".." in parts or name.startswith("/"):
                    raise ValueError(f"想定外のファイルが含まれています: {name}")
            z.extractall(stage)
        src = os.path.join(stage, "app")
        if not os.path.isdir(src):
            raise ValueError("差分ZIPに app/ がありません")
        dst = app_dir()
        backup = dst + ".bak"
        if os.path.isdir(backup):
            shutil.rmtree(backup)
        shutil.copytree(dst, backup)
        try:
            for root, _dirs, files in os.walk(src):
                rel = os.path.relpath(root, src)
                os.makedirs(os.path.join(dst, rel), exist_ok=True)
                for fn in files:
                    shutil.copy2(os.path.join(root, fn),
                                 os.path.join(dst, rel, fn))
            _bump_plist(str(info.get("version") or ""))
        except Exception:
            # 失敗したらバックアップから戻す
            shutil.rmtree(dst)
            shutil.copytree(backup, dst)
            raise
        return True
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _bump_plist(version):
    if not version:
        return
    p = _plist_path()
    if not os.path.isfile(p):
        return
    with open(p, "rb") as f:
        pl = plistlib.load(f)
    pl["CFBundleShortVersionString"] = version
    pl["CFBundleVersion"] = version
    with open(p, "wb") as f:
        plistlib.dump(pl, f)


def schedule_restart(delay_exit_sec=1.0):
    """アプリ版なら、終了後に新しい版で起動し直すヘルパーを仕掛ける。
    呼び出し側はこの後プロセスを終了すること。

    ヘルパーは (1) 旧プロセスの応答が消えるまで待ち、(2) macOS の通常の
    起動方法 (open) でアプリを開き、(3) サーバーの応答を確認する。
    応答がなければランチャーの直接実行にフォールバックする。"""
    bundle = bundle_path()
    if not bundle:
        return False
    exe = os.path.join(bundle, "Contents", "MacOS", "RekordboxNowPlaying")
    lines = [
        "#!/bin/sh",
        "# NOW PLAYING update relaunch helper",
        "URL=http://127.0.0.1:8765/",
        "for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do",
        "  /usr/bin/curl -s -o /dev/null --max-time 1 $URL || break",
        "  sleep 1",
        "done",
        "sleep 1",
        "/usr/bin/open \"%s\"" % bundle,
        "for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do",
        "  if /usr/bin/curl -s -o /dev/null --max-time 2 $URL; then exit 0; fi",
        "  sleep 2",
        "done",
        "exec \"%s\"" % exe,
        "",
    ]
    script = os.path.join(tempfile.gettempdir(), "np-relaunch.sh")
    with open(script, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    os.chmod(script, 0o755)
    log = open(os.path.join(tempfile.gettempdir(), "np-relaunch.log"), "ab")
    subprocess.Popen(["/bin/sh", script], start_new_session=True,
                     stdout=log, stderr=log)
    return True
