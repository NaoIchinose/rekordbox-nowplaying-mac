#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
履歴ポーリング検証スクリプト (Mac で単体実行する)

目的: Rekordbox が再生した曲を master.db の履歴 (djmdHistory /
djmdSongHistory) に「いつ書き込むか」を測る。画面読みを使わずに
曲名が取れるかどうかの分かれ目になる検証。
  - 再生開始と同時に書かれる → 履歴ポーリングで曲名が取れる
  - 曲が終わってから / 次の曲をロードしてから書かれる → 曲名の取得が遅れる
  - Rekordbox 終了時にまとめて書かれる → 履歴は使えない

前提: pyrekordbox (pip3 install pyrekordbox)。先生の Mac は Python 3.9 +
pyrekordbox 0.4.4 で、db_probe.py と同じフォールバックで開く。
get_history / get_history_songs は pyrekordbox 0.5.0 で確認済み。
0.4.4 に無ければ、利用可能な get_* を一覧表示して HISTORY_NG で終わる。

安全策: dbmeta.py / db_probe.py と同じく、master.db は必ず一時コピー
(-wal/-shm 含む) を開く。本体には一切書き込まない。

使い方:
  # 1. まず現状を確認 (今日の履歴と入っている曲を一覧表示)
  python3 history_probe.py --once

  # 2. 検証本番 (Rekordbox を開いた状態で実行し、別途 1 曲を再生する)
  python3 history_probe.py --watch 180
  # → 5 秒ごとに履歴を読み直し、新しい曲が現れた時刻を
  #    「HISTORY_NEW <時刻> <曲名>」で表示する。
  #    再生開始の時刻 (PLAY を押した時刻) と見比べて、何秒で書かれたかを見る。
  #    180 秒経つか Ctrl+C で終了。結果の最後にまとめが出る。

注意:
  - 履歴テーブルに曲ごとの時刻は無い (あるのはプレイリスト単位の
    DateCreated と曲の並び順 TrackNo のみ)。だから「何時に書かれたか」は
    ポーリングで出現を捉えるしかない。
  - デッキ番号と再生位置は履歴に無い。履歴が使えても位置は MIDI 時計
    (PLAY からの経過時間) との組み合わせになる。
  - 履歴は日付単位のプレイリスト。日をまたいで再生すると
    「今日の履歴」が切り替わるので、--once でまず確認すること。
"""
import os
import shutil
import sys
import tempfile
import time

POLL_SEC = 5


def _open_db():
    """master.db の一時コピーを開いて db オブジェクトを返す。"""
    try:
        from pyrekordbox import MasterDatabase  # 0.5.0+
    except ImportError:
        from pyrekordbox import Rekordbox6Database as MasterDatabase  # 0.4.x
    from pyrekordbox.config import get_config

    cfg = get_config("rekordbox7") or get_config("rekordbox6")
    src = str((cfg or {}).get("db_path") or "")
    if not src or not os.path.exists(src):
        print("HISTORY_NG: master.db が見つかりません")
        sys.exit(1)
    db_dir = os.path.dirname(src)
    tmp = tempfile.mkdtemp(prefix="np-history-")
    dst = os.path.join(tmp, "master.db")
    shutil.copy2(src, dst)
    for suffix in ("-wal", "-shm"):
        if os.path.exists(src + suffix):
            try:
                shutil.copy2(src + suffix, dst + suffix)
            except Exception:
                pass
    db = MasterDatabase(path=dst, db_dir=db_dir)
    return db, tmp


def _snapshot():
    """最新の履歴プレイリストとその曲一覧を返す。

    戻り値: (history_name, history_date, [(track_no, title, artist), ...])
    """
    db, tmp = _open_db()
    try:
        if not hasattr(db, "get_history") or not hasattr(db, "get_history_songs"):
            print("HISTORY_NG: この pyrekordbox には get_history がありません")
            print("  使える get_*:",
                  [m for m in dir(db) if m.startswith("get_")])
            sys.exit(1)
        histories = list(db.get_history())
        if not histories:
            return None, None, []
        # DateCreated (日付文字列) が最大のものを「今日の履歴」とみなす。
        # 同日の複数プレイリストは Seq が大きい方を優先する。
        histories.sort(key=lambda h: (str(h.DateCreated or ""),
                                      int(h.Seq or 0)))
        latest = histories[-1]
        print(f"[履歴一覧] 最新3件:")
        for h in histories[-3:]:
            n = len(list(db.get_history_songs(HistoryID=h.ID)))
            print(f"  - {h.Name} (作成 {h.DateCreated}, {n}曲)")
        contents = {}
        try:
            for c in db.get_content():
                contents[c.ID] = (c.Title or "(無題)",
                                  "")  # アーティストは別途不要なら省略
        except Exception:
            contents = {}
        artists = {}
        try:
            artists = {a.ID: a.Name for a in db.get_artist()}
        except Exception:
            artists = {}
        songs = []
        for s in db.get_history_songs(HistoryID=latest.ID):
            title, _ = contents.get(s.ContentID, ("(不明)", ""))
            songs.append((int(s.TrackNo or 0), title, s.ContentID))
        songs.sort()
        return latest.Name, latest.DateCreated, songs
    finally:
        try:
            db.close()
        except Exception:
            pass
        shutil.rmtree(tmp, ignore_errors=True)


def cmd_once():
    name, date, songs = _snapshot()
    if name is None:
        print("HISTORY_OK: 履歴プレイリストがまだありません")
        return
    print(f"HISTORY_OK: 最新の履歴「{name}」(作成 {date}) に {len(songs)} 曲")
    for no, title, _cid in songs:
        print(f"  {no:>3}. {title}")


def cmd_watch(seconds):
    print(f"[監視開始] {seconds} 秒間、{POLL_SEC} 秒ごとに履歴を確認します")
    print("  → いまから Rekordbox で 1 曲を再生してください")
    print("  → PLAY を押した時刻をメモしておいてください")
    t0 = time.time()
    seen = {}
    first = True
    try:
        while time.time() - t0 < seconds:
            loop_start = time.time()
            name, date, songs = _snapshot_quiet()
            now = time.strftime("%H:%M:%S")
            if first:
                print(f"[{now}] 開始時の履歴「{name}」({date}): {len(songs)} 曲")
                for no, title, _cid in songs:
                    seen[_cid] = title
                first = False
            else:
                for no, title, cid in songs:
                    if cid not in seen:
                        elapsed = time.time() - t0
                        print(f"HISTORY_NEW [{now}] 開始から {elapsed:.0f} 秒後: "
                              f"#{no} {title}")
                        seen[cid] = title
            wait = POLL_SEC - (time.time() - loop_start)
            if wait > 0:
                time.sleep(wait)
    except KeyboardInterrupt:
        print("\n[中断] Ctrl+C で停止しました")
    print(f"[終了] 監視時間 {time.time() - t0:.0f} 秒、"
          f"開始時 {len(seen)} 曲を把握 (HISTORY_NEW が出た曲が検証結果)")


def _snapshot_quiet():
    """_snapshot と同じだが履歴一覧の表示を出さない。"""
    import io
    from contextlib import redirect_stdout
    buf = io.StringIO()
    with redirect_stdout(buf):
        name, date, songs = _snapshot()
    return name, date, songs


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--once" in args:
        cmd_once()
    elif "--watch" in args:
        try:
            sec = int(args[args.index("--watch") + 1])
        except (ValueError, IndexError):
            sec = 180
        cmd_watch(sec)
    else:
        print(__doc__)
        print("使い方: python3 history_probe.py --once")
        print("       python3 history_probe.py --watch 180")
