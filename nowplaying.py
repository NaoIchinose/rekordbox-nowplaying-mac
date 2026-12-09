#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Rekordbox 7 NOW PLAYING (macOS版) v1
仕様:
- 曲情報: Rekordboxの画面要素を macOS アクセシビリティ(osascript) で取得
- ハイブリッド補完: master.db + ANLZ から アルバム・長さ・波形・キュー・ジャケットを付加
        (dbmeta.py / pyrekordbox が必要。使えない環境では自動で従来動作になる)
- MIDI: コントローラーから 再生/停止・CHフェーダー・クロスフェーダーを取得
        (midi_maps/ 内の機種別プロファイル + mido が必要。DDJ-1000 / DDJ-FLX4 など
         接続中の機種を自動判別し、抜き差しすると自動で再接続する)
- オンエア判定: フェーダー位置と再生状態から計算 (MIDIが無い場合は時間表示の進行で判定)
- 配信: ローカル http://localhost:8765/ と /api
        + config.json の relay_url を設定すると、状態JSONをオンライン中継サーバーへ push する
- NEXT: オンエアでない方のデッキにロードされている曲を「NEXT」として配信
依存: 標準ライブラリのみ (MIDIを使う場合のみ mido / python-rtmidi)
"""
import html
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.3.2"

BASE = os.path.dirname(os.path.abspath(__file__))
# アプリパッケージ版では NP_HOME (データ置き場: config/マップ/キャッシュ) と
# コード置き場 (BASE) を分ける。未設定なら従来通り BASE と同一。
DATA = os.environ.get("NP_HOME") or BASE
CONFIG_PATH = os.path.join(DATA, "config.json")
MIDI_MAP_PATH = os.path.join(DATA, "midi_map.json")
MIDI_MAPS_DIR = os.path.join(DATA, "midi_maps")

DEFAULTS = {
    "port": 8765,
    "poll_seconds": 1.0,
    "deck_band_ratio": 0.5,
    "relay_url": "",        # 例: https://example.com/push  (空ならpushしない)
    "relay_token": "",      # relay.py と共有する合言葉
    "push_seconds": 1.0,
    "midi_port_hint": "DDJ-1000",
    "room": "",             # 複数DJで使う場合の部屋名 (半角英数) 例: "nao"。空なら既定の部屋
    "itunes_lookup": True,   # ジャケット未取得時に iTunes Search API で補完する
    "db_metadata": True,     # master.db ハイブリッド補完 (dbmeta.py / pyrekordbox が必要)
    "fast_fetch": True,      # pyobjc直接読み (axfetch.py) を優先し、失敗時は osascript に自動フォールバック
    "youtube_lookup": True,  # 再生曲の YouTube URL を解決して VJ 表示に載せる
}

def load_config():
    cfg = dict(DEFAULTS)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                cfg.update(json.load(f))
        except Exception as e:
            print(f"[warn] config.json 読込失敗: {e}", file=sys.stderr)
    return cfg

CFG = load_config()

# ---------- Rekordbox 画面読み取り ----------

FETCH_SCRIPT = r'''
tell application "System Events"
	if not (exists process "rekordbox") then return "NORUN"
	tell process "rekordbox"
		if (count of windows) is 0 then return "NOWIN"
		-- ツールチップ等の小窓を掴まないよう、一番面積の大きいウィンドウを選ぶ (元ツールの知見)
		set bestWin to missing value
		set bestArea to -1
		repeat with w in windows
			try
				set s to size of w
				set a to (item 1 of s) * (item 2 of s)
				if a > bestArea then
					set bestArea to a
					set bestWin to w
				end if
			end try
		end repeat
		if bestWin is missing value then return "NOWIN"
		set winPos to position of bestWin
		set winSize to size of bestWin
		set outLines to {"WIN\t" & (item 1 of winPos) & "\t" & (item 2 of winPos) & "\t" & (item 1 of winSize) & "\t" & (item 2 of winSize)}
		-- デッキ要素はすべて group 2 の直接の子 (実機プローブで確認)。
		-- 要素を1つずつ読むと1回約0.5〜0.9秒かかるが、一括指定子なら一瞬で返る。
		try
			set g2 to group 2 of bestWin
		on error
			return "NOG2"
		end try
		try
			set vals to value of every static text of g2
			set poss to position of every static text of g2
		on error
			return "BULKFAIL"
		end try
		repeat with i from 1 to count of vals
			try
				set v to item i of vals
				if class of v is string and v is not "" and v is not "有効" and v is not "無効" then
					set p to item i of poss
					set end of outLines to "AXStaticText\t" & v & "\t" & (item 1 of p) & "\t" & (item 2 of p)
				end if
			end try
		end repeat
		-- BPM等の表示は状態により text field として出ることがあるため、そちらも読む
		-- (元ツールが踏んだ「表示形式が変わってBPMだけ消える」問題への備え)
		try
			set fvals to value of every text field of g2
			set fposs to position of every text field of g2
			repeat with i from 1 to count of fvals
				try
					set v to item i of fvals
					if class of v is string and v is not "" and v is not "有効" and v is not "無効" then
						set p to item i of fposs
						set end of outLines to "AXTextField\t" & v & "\t" & (item 1 of p) & "\t" & (item 2 of p)
					end if
				end try
			end repeat
		end try
		if (count of vals) < 5 then
		try
			set tvals to value of every text area of g2
			set tposs to position of every text area of g2
			repeat with i from 1 to count of tvals
				try
					set v to item i of tvals
					if class of v is string and v is not "" then
						set p to item i of tposs
						set end of outLines to "AXTextArea\t" & v & "\t" & (item 1 of p) & "\t" & (item 2 of p)
					end if
				end try
			end repeat
		end try
		end if
		set AppleScript's text item delimiters to linefeed
		set out to outLines as string
		set AppleScript's text item delimiters to ""
		return out
	end tell
end tell
'''

TIME_RE = re.compile(r"^-?\d{1,2}:\d{2}(\.\d)?$")
FRAC_RE = re.compile(r"^\.\d$")
BPM_RE = re.compile(r"^(\d{2,3}\.\d{2})$")
# キー表記は楽曲のメタデータ依存で混在する (Em / Bbm / 8A / 12B / 12M 等)
KEY_RE = re.compile(r"^([A-G](#|b)?m?|(?:1[0-2]|[1-9])[ABMD])$")
LABEL_TEXTS = {"MIX", "LEVEL", "%", "MASTER", "TEMPO", "rekordbox"}


def time_to_seconds(t):
    """'01:23.4' / '-02:57.9' を秒(float)に。符号は呼び出し側で扱う"""
    sign = -1.0 if t.startswith("-") else 1.0
    body = t.lstrip("+-")
    try:
        m, s = body.split(":")
        return sign * (int(m) * 60 + float(s))
    except Exception:
        return None


def parse_times(times):
    """時間表示の組から 経過/残り/長さ/進捗 を作る。
    Rekordboxは 経過(+側) と 残り(-側) を出すので、長さ = 経過 + |残り|"""
    elapsed, remain = None, None
    for t in times:
        v = time_to_seconds(t)
        if v is None:
            continue
        if t.startswith("-"):
            remain = abs(v)
        elif elapsed is None:
            elapsed = v
    duration = None
    if elapsed is not None and remain is not None:
        duration = elapsed + remain
    progress = None
    if duration and duration > 0 and elapsed is not None:
        progress = round(elapsed / duration, 4)
    return {"position_sec": elapsed, "remaining_sec": remain,
            "duration_sec": duration, "progress": progress}

state = {
    "status": "starting",
    "updated_at": None,
    "decks": {1: None, 2: None},
    "on_air": None,
    "next": None,
    "faders": {"ch1": None, "ch2": None, "cross": None},
    "midi_connected": False,
}
state_lock = threading.Lock()
_prev_times = {1: set(), 2: set()}
_time_playing = {1: False, 2: False}
_anchor = {}             # deck -> (sample_ts, position_sec, playing, duration_sec) 位置内挿用
_time_known = {1: False, 2: False}
_last_good = {}          # deck -> (deck_info, timestamp) 部分的に欠けた取得の保持用
_enrich = {}             # (title, artist) -> {"work":..., "artwork":...}  # 時間表示を2回連続で読めたか（読めたときは時間判定を優先）
_midi_playing = {1: None, 2: None}   # MIDIのPLAYボタンで得た状態 (None=未取得)
_faders = {"ch1": None, "ch2": None, "cross": None}


def _parse_fetch_output(out):
    out = (out or "").strip()
    if not out or out == "NORUN":
        return None, "rekordbox-not-running"
    if out == "NOWIN":
        return None, "no-window"
    if out in ("NOG2", "BULKFAIL"):
        return None, "fetch-" + out.lower()
    win, items = None, []
    seen = set()
    for ln in out.splitlines():
        parts = ln.split("\t")
        if parts[0] == "WIN" and len(parts) == 5:
            win = tuple(int(float(x)) for x in parts[1:5])
        elif len(parts) >= 4:
            role = parts[0]
            try:
                x, y = int(float(parts[-2])), int(float(parts[-1]))
            except ValueError:
                x, y = -1, -1
            text = "\t".join(parts[1:-2]).strip()
            sig = (role, text, x, y)
            if text and sig not in seen:
                # 実機では同一要素が二重に列挙されることがあるため重複を除く
                seen.add(sig)
                items.append({"role": role, "text": text, "x": x, "y": y})
    if win is None:
        return None, "parse-error"
    return (win, items), None


def _fetch_via_osascript():
    p = subprocess.run(["osascript", "-e", FETCH_SCRIPT],
                       capture_output=True, text=True, timeout=30)
    return _parse_fetch_output(p.stdout)


_ax_ok = {"checked": False, "ok": False}
_AX_SENTINEL = "__NP_END__"
_ax_daemon = {"proc": None, "queue": None, "lock": threading.Lock()}


def _ax_daemon_stop():
    proc = _ax_daemon["proc"]
    _ax_daemon["proc"] = None
    _ax_daemon["queue"] = None
    if proc is not None:
        try:
            proc.kill()
        except Exception:
            pass


def _ax_daemon_start():
    """axfetch.py --serve を常駐起動する。

    取得のたびに新しい Python プロセスを起こすと、インタプリタと pyobjc の
    起動コスト (実機では数百ms級) を毎回払うことになる。常駐化でそれを消す。
    """
    _ax_daemon_stop()
    try:
        proc = subprocess.Popen(
            [sys.executable, os.path.join(BASE, "axfetch.py"), "--serve"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            text=True, bufsize=1)
    except Exception:
        return False
    q = queue.Queue()

    def _reader():
        try:
            for line in proc.stdout:
                q.put(line.rstrip("\n"))
        except Exception:
            pass
        q.put(None)  # EOF

    threading.Thread(target=_reader, daemon=True).start()
    _ax_daemon["proc"] = proc
    _ax_daemon["queue"] = q
    return True


def _fetch_via_ax():
    """axfetch.py (pyobjc で AX API を直接叩く高速読み) で取得する。

    利用可否は初回に --probe で確認し、以降は常駐プロセスに問い合わせる。
    取得が不調なら None を返して呼び出し側が osascript にフォールバックする。
    """
    if not _ax_ok["checked"]:
        _ax_ok["checked"] = True
        try:
            p = subprocess.run(
                [sys.executable, os.path.join(BASE, "axfetch.py"), "--probe"],
                capture_output=True, text=True, timeout=10)
            _ax_ok["ok"] = (p.returncode == 0 and "AXOK" in (p.stdout or ""))
        except Exception:
            _ax_ok["ok"] = False
        print("[fetch] 高速読み取り (axfetch): "
              + ("有効" if _ax_ok["ok"] else "利用不可のため osascript を使用"))
    if not _ax_ok["ok"]:
        return None
    with _ax_daemon["lock"]:
        proc = _ax_daemon["proc"]
        if proc is None or proc.poll() is not None:
            if not _ax_daemon_start():
                return None
            proc = _ax_daemon["proc"]
        q = _ax_daemon["queue"]
        try:
            proc.stdin.write("FETCH\n")
            proc.stdin.flush()
        except Exception:
            _ax_daemon_stop()
            return None
        lines = []
        deadline = time.time() + 8
        while True:
            remain = deadline - time.time()
            if remain <= 0:
                _ax_daemon_stop()
                return None
            try:
                item = q.get(timeout=remain)
            except queue.Empty:
                _ax_daemon_stop()
                return None
            if item is None:  # 常駐プロセスが落ちた
                _ax_daemon_stop()
                return None
            if item == _AX_SENTINEL:
                break
            lines.append(item)
    got, err = _parse_fetch_output("\n".join(lines))
    if err or got is None or len(got[1]) < 5:
        return None
    return got, None


def fetch_elements():
    if CFG.get("fast_fetch", True):
        got = _fetch_via_ax()
        if got is not None:
            return got
    return _fetch_via_osascript()


def parse_decks(win, items):
    """実機 (Rekordbox 7 / 2Deck Horizontal) のダンプで較正した抽出ルール。

    - デッキ境界はウィンドウ中央 (ボタンにラベルが無く、SYNCアンカーは使えない)
    - タイトル/時間/BPM/キーはデッキヘッダー帯 (上端+150〜+300) にある
    - アーティストはタイトルの真下 (2行目) に出ることがある
    - 時間の小数部 (.2 等) は独立要素なので、直前の mm:ss 要素に結合する
    - BPMはテンポ帯 (上端+330〜+440) の数値が実際の再生BPM。ヘッダー数値は予備
    """
    wx, wy, ww, wh = win
    mid_x = wx + ww / 2
    head_top, head_bottom = wy + 150, wy + 300
    tempo_top, tempo_bottom = wy + 330, wy + 440
    text_roles = ("AXStaticText", "AXTextField", "AXTextArea")
    decks = {}
    for deck_no, in_zone in ((1, lambda x: x < mid_x), (2, lambda x: x >= mid_x)):
        zone = [it for it in items
                if it["role"] in text_roles and it["x"] >= wx and in_zone(it["x"])]
        head = [it for it in zone if head_top <= it["y"] <= head_bottom]
        fracs = [it for it in head if FRAC_RE.match(it["text"])]
        times = []
        for it in head:
            if TIME_RE.match(it["text"]):
                t = it["text"]
                near = [f for f in fracs
                        if abs(f["y"] - it["y"]) <= 4 and 0 < f["x"] - it["x"] <= 70]
                if near:
                    t += min(near, key=lambda f: f["x"] - it["x"])["text"]
                times.append(t)
        bpm = None
        tempo_cands = [it for it in zone
                       if tempo_top <= it["y"] <= tempo_bottom
                       and BPM_RE.match(it["text"])
                       and 50.0 <= float(it["text"]) <= 220.0]
        if tempo_cands:
            bpm = float(min(tempo_cands, key=lambda z: z["y"])["text"])
        key, head_bpms, texts = None, [], []
        for it in sorted(head, key=lambda z: (z["y"], z["x"])):
            t = it["text"]
            if TIME_RE.match(t) or FRAC_RE.match(t):
                continue
            if KEY_RE.match(t):
                if key is None:
                    key = t
                continue
            if BPM_RE.match(t) and 50.0 <= float(t) <= 220.0:
                head_bpms.append(float(t))
                continue
            if t in LABEL_TEXTS or len(t) < 2 or re.match(r"^±\d+$", t):
                continue
            texts.append(it)
        if bpm is None and head_bpms:
            bpm = head_bpms[0]
        title = texts[0]["text"] if texts else None
        artist = None
        if texts:
            title_y = texts[0]["y"]
            for it in texts[1:]:
                if it["y"] >= title_y + 10:
                    artist = it["text"]
                    break
        deck_info = {
            "title": title,
            "artist": artist,
            "bpm": bpm,
            "key": key,
            "times": times,
        }
        deck_info.update(parse_times(times))
        decks[deck_no] = deck_info
    return decks


def compute_on_air(decks):
    """再生状態とフェーダーからオンエアデッキとNEXTを決める。
    時間表示が読めているデッキは時間の進行を優先する（MIDIのPLAYは
    押すたび反転で追うため、Rekordbox側で直接再生/停止するとズレる）。
    時間表示が読めないときだけMIDIのPLAY状態を使う。"""
    playing = {}
    for d in (1, 2):
        if _time_known[d]:
            playing[d] = _time_playing[d]
        elif _midi_playing[d] is not None:
            playing[d] = _midi_playing[d]
        else:
            playing[d] = _time_playing[d]
        if decks.get(d):
            decks[d]["playing"] = playing[d]
    f = _faders
    cur = state.get("on_air")
    if f["cross"] is not None and f["ch1"] is not None and f["ch2"] is not None:
        x = f["cross"] / 127.0
        gain = {
            1: (f["ch1"] / 127.0) * min(1.0, (1.0 - x) * 2),
            2: (f["ch2"] / 127.0) * min(1.0, x * 2),
        }
        # ヒステリシス: 今のオンエアデッキのフェーダーが上がっている間は表示を切り替えない。
        # ミックス中に両方上がっていてもチラつかず、下げ切った時点で切り替わる (元ツールの現場知見)
        if cur in (1, 2) and playing[cur] and gain[cur] > 0.05:
            on_air = cur
        else:
            candidates = [d for d in (1, 2) if playing[d] and gain[d] > 0.05]
            on_air = max(candidates, key=lambda d: gain[d]) if candidates else cur
    else:
        candidates = [d for d in (1, 2) if playing[d]]
        on_air = candidates[0] if len(candidates) == 1 else state.get("on_air")
        if on_air not in (1, 2) and candidates:
            on_air = candidates[0]
    nxt = None
    if on_air in (1, 2):
        other = 2 if on_air == 1 else 1
        if decks.get(other) and decks[other]["title"]:
            nxt = {"deck": other, **{k: decks[other].get(k) for k in ("title", "artist", "bpm", "duration_sec", "work", "artwork", "artwork_data", "album", "youtube_url", "youtube_amv_url")}}
    return on_air, nxt


_prev_read = {}   # deck -> {"ts","pos","bpm","title","rejects"} 妥当性チェック用


def _sanitize_deck(d, info, now_ts):
    """画面読みの位置・BPM の異常値を弾く。

    再生中の位置は単調に増え、進み方は実時間の 1.3 倍を超えない。
    BPM は DB の原曲 BPM に対してピッチ可変域 (±12%) の内側にある。
    条件を外れた読みは前回値を保持する。ただし2回連続で外れた場合は
    シーク/キュー等の正当なジャンプとして新しい値を基準にし直す。
    """
    prev = _prev_read.get(d)
    title = info.get("title")
    pos = info.get("position_sec")
    bpm = info.get("bpm")
    bad = False
    if prev and title and title == prev.get("title"):
        if pos is not None and prev.get("pos") is not None:
            dt = max(0.0, now_ts - prev["ts"])
            if pos < prev["pos"] - 1.5 or pos > prev["pos"] + dt * 1.3 + 3.0:
                bad = True
        db_bpm = info.get("db_bpm")
        if bpm and db_bpm and not (db_bpm * 0.88 <= bpm <= db_bpm * 1.12):
            bad = True
    if bad and prev and prev.get("rejects", 0) < 1:
        if prev.get("pos") is not None:
            info["position_sec"] = prev["pos"]
            dur = info.get("duration_sec")
            if dur:
                info["progress"] = round(prev["pos"] / dur, 4)
        if prev.get("bpm") is not None:
            info["bpm"] = prev["bpm"]
        prev["rejects"] = prev.get("rejects", 0) + 1
        return
    _prev_read[d] = {"ts": now_ts, "pos": pos, "bpm": bpm,
                     "title": title, "rejects": 0}


def poll_loop():
    last_fetch_log = 0.0
    rb_seen = False        # このセッションで Rekordbox の起動を確認したか
    rb_gone_since = None   # 起動確認後に Rekordbox が消えた時刻
    while True:
        interval = float(CFG["poll_seconds"])
        try:
            t0 = time.time()
            got, err = fetch_elements()
            dur = time.time() - t0
            if dur > 5 and time.time() - last_fetch_log > 30:
                print(f"[fetch] 画面読み取りに {dur:.1f} 秒かかっています")
                last_fetch_log = time.time()
            if err:
                with state_lock:
                    state["status"] = err
                    state["updated_at"] = time.time()
                # Rekordbox を一度見た後に終了したら、60秒後にアプリも終了する
                # (アプリを先に起動しただけの状態では終了しない)
                if err == "rekordbox-not-running" and rb_seen:
                    if rb_gone_since is None:
                        rb_gone_since = time.time()
                        print("[auto-exit] Rekordbox の終了を検知しました。"
                              "60秒後にアプリを終了します")
                    elif time.time() - rb_gone_since >= 60:
                        print("[auto-exit] Rekordbox が終了しているため、"
                              "アプリを終了します")
                        try:
                            _ax_daemon_stop()
                        except Exception:
                            pass
                        os._exit(0)
                elif err != "rekordbox-not-running":
                    rb_gone_since = None
            else:
                win, items = got
                decks = parse_decks(win, items)
                now_ts = time.time()
                for d in (1, 2):
                    # position_sec が真だった時刻 (表示側で遅延を補正するための基準)
                    decks[d]["pos_at"] = now_ts
                for d in (1, 2):
                    # 部分的に欠けた取得は「情報なし」として、前回の正常値を少しだけ保持する
                    if decks[d]["title"]:
                        _last_good[d] = (dict(decks[d]), now_ts)
                    elif d in _last_good and now_ts - _last_good[d][1] < 10:
                        kept = _last_good[d][0]
                        for k in ("title", "artist", "bpm", "duration_sec"):
                            decks[d][k] = kept.get(k)
                    enr = _enrich.get(_key(decks[d]["title"], decks[d]["artist"])) or {}
                    decks[d]["work"] = enr.get("work")
                    decks[d]["artwork"] = enr.get("artwork")
                    for k in ("album", "comment", "waveform", "cues", "artwork_data", "youtube_url", "youtube_amv_url"):
                        if enr.get(k) is not None:
                            decks[d][k] = enr[k]
                    if not decks[d].get("duration_sec") and enr.get("db_length"):
                        decks[d]["duration_sec"] = enr["db_length"]
                    if enr.get("db_bpm"):
                        decks[d]["db_bpm"] = enr["db_bpm"]
                    # DBスナップ: 照合できた曲は DB の正確な表記に寄せる
                    if enr.get("db_title"):
                        decks[d]["title"] = enr["db_title"]
                        if enr.get("db_artist"):
                            decks[d]["artist"] = enr["db_artist"]
                for d in (1, 2):
                    _sanitize_deck(d, decks[d], now_ts)
                for d in (1, 2):
                    cur = set(decks[d]["times"])
                    _time_known[d] = bool(cur and _prev_times[d])
                    _time_playing[d] = bool(_time_known[d] and cur != _prev_times[d])
                    _prev_times[d] = cur
                on_air, nxt = compute_on_air(decks)
                rb_seen = True
                rb_gone_since = None
                with state_lock:
                    state["status"] = "ok"
                    state["decks"] = decks
                    state["on_air"] = on_air
                    state["next"] = nxt
                    state["faders"] = dict(_faders)
                    state["updated_at"] = time.time()
                for d in (1, 2):
                    _anchor[d] = (now_ts, decks[d].get("position_sec"),
                                  bool(decks[d].get("playing", _time_playing[d])),
                                  decks[d].get("duration_sec"))
                # 再生中は画面読み取りを密にして、切り替わりの検知遅延を縮める
                if any(_time_playing.values()):
                    interval = 0.15
        except subprocess.TimeoutExpired:
            with state_lock:
                state["status"] = "fetch-timeout"
            if time.time() - last_fetch_log > 30:
                print("[fetch] 画面読み取りが60秒を超えました (タイムアウト)")
                last_fetch_log = time.time()
            time.sleep(5)  # 要求を積み上げないよう少し空ける
        except Exception as e:
            with state_lock:
                state["status"] = f"error:{e}"
        time.sleep(interval)


# ---------- 楽曲メタデータ補完 (作品名・ジャケット) ----------

def _norm(s):
    return re.sub(r"\s+", "", (s or "")).lower()


def _key(title, artist):
    return (_norm(title), _norm(artist))


_catalog = {}
_itunes_cache = {}
_youtube_cache = {}
_YT_CACHE_PATH = os.path.join(DATA, "youtube_cache.json")
_dbmeta = None
_CACHE_PATH = os.path.join(DATA, "artwork_cache.json")


def _load_enrich_sources():
    _load_youtube_cache()
    import csv
    path = os.path.join(DATA, "catalog.csv")
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    _catalog[_key(row.get("title"), row.get("artist"))] = {
                        "work": (row.get("work") or None),
                        "artwork": (row.get("artwork") or None),
                    }
        except Exception as e:
            print(f"[enrich] catalog.csv 読込失敗: {e}", file=sys.stderr)
    if os.path.exists(_CACHE_PATH):
        try:
            with open(_CACHE_PATH, encoding="utf-8") as f:
                for k, v in json.load(f).items():
                    t, a = k.split("\t", 1)
                    _itunes_cache[(t, a)] = v
        except Exception:
            pass


def _load_youtube_cache():
    if os.path.exists(_YT_CACHE_PATH):
        try:
            with open(_YT_CACHE_PATH, encoding="utf-8") as f:
                for k, v in json.load(f).items():
                    t, a = k.split(chr(9), 1)
                    _youtube_cache[(t, a)] = v
        except Exception:
            pass


def _save_youtube_cache():
    try:
        with open(_YT_CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump({chr(9).join(kk): vv for kk, vv in _youtube_cache.items()},
                      f, ensure_ascii=False)
    except Exception:
        pass


def _youtube_lookup(title, artist):
    """再生曲の MV / AMV の YouTube URL を解決する (yt_resolve 使用)。

    曲名が Remix 表記で崩れている場合は原曲に復元してから引く。
    YouTube に到達できなければ None (未確定として次回セッションで再試行)。
    MV が特定できなかった場合は検索結果ページの URL を入れる。
    """
    try:
        import yt_resolve
        v = yt_resolve.resolve_videos(title, artist)
    except Exception:
        return None
    if v is None:
        return None
    out = {}
    if v.get("youtube_url"):
        out["youtube_url"] = v["youtube_url"]
    else:
        q = urllib.parse.urlencode(
            {"search_query": f"{artist or ''} {title}".strip()})
        out["youtube_url"] = "https://www.youtube.com/results?" + q
    if v.get("youtube_amv_url"):
        out["youtube_amv_url"] = v["youtube_amv_url"]
    return out


def _itunes_lookup(title, artist):
    q = urllib.parse.urlencode({
        "term": f"{title} {artist}", "country": "JP",
        "media": "music", "entity": "song", "limit": 5})
    with urllib.request.urlopen(f"https://itunes.apple.com/search?{q}", timeout=6) as r:
        data = json.loads(r.read().decode("utf-8"))
    for item in data.get("results", []):
        # 正規化した完全一致系のみ。部分一致で誤ったジャケットを出さない (元ツールの方針)
        if _norm(item.get("trackName")) == _norm(title) and (
                _norm(artist) in _norm(item.get("artistName"))
                or _norm(item.get("artistName")) in _norm(artist)):
            art = (item.get("artworkUrl100") or "").replace("100x100bb.jpg", "600x600bb.jpg")
            return {"artwork": art or None}
    return {}


def enrich_loop():
    global _dbmeta
    _load_enrich_sources()
    if CFG.get("db_metadata", True):
        try:
            from dbmeta import DbMeta
            _dbmeta = DbMeta()
            _dbmeta.start()
            print("[enrich] master.db ハイブリッド補完を有効化しました")
        except Exception as e:
            print(f"[enrich] dbmeta 初期化失敗 (従来動作を継続): {e}", file=sys.stderr)
            _dbmeta = None
    while True:
        try:
            with state_lock:
                decks = [dict(d) for d in state["decks"].values() if d]
            for d in decks:
                title, artist = d.get("title"), d.get("artist")
                if not title:
                    continue
                k = _key(title, artist)
                if k in _enrich:
                    continue
                entry = {}
                if _dbmeta is not None:
                    try:
                        s = _dbmeta.lookup(title, artist, d.get("duration_sec"))
                    except Exception:
                        s = None
                    if s:
                        entry["album"] = s.get("album")
                        entry["comment"] = s.get("comment")
                        entry["db_length"] = s.get("length")
                        entry["db_title"] = s.get("title")
                        entry["db_artist"] = s.get("artist")
                        entry["db_bpm"] = s.get("bpm")
                        try:
                            entry.update(_dbmeta.payload(s))
                        except Exception:
                            pass
                entry.update(_catalog.get(k) or _itunes_cache.get(k) or {})
                if not entry.get("artwork") and CFG.get("itunes_lookup", True):
                    try:
                        got = _itunes_lookup(title, artist)
                    except Exception:
                        got = None  # 通信失敗は未確定として次回再試行
                    if got is not None:
                        entry.update(got)
                        _itunes_cache[k] = entry
                        try:
                            with open(_CACHE_PATH, "w", encoding="utf-8") as f:
                                json.dump({"\t".join(kk): vv for kk, vv in _itunes_cache.items()},
                                          f, ensure_ascii=False)
                        except Exception:
                            pass
                if CFG.get("youtube_lookup", True):
                    if k in _youtube_cache:
                        entry.update(_youtube_cache[k])
                    else:
                        try:
                            got = _youtube_lookup(title, artist)
                        except Exception:
                            got = None  # 通信失敗は未確定 (次回セッションで再試行)
                        if got is not None:
                            entry.update(got)
                            _youtube_cache[k] = got
                            _save_youtube_cache()
                _enrich[k] = entry
        except Exception:
            pass
        time.sleep(2.0)


# ---------- MIDI ----------

def load_midi_profiles():
    """学習済みプロファイルを [(ポート名の目印, map), ...] で返す。

    midi_maps/*.json (機種別) を優先し、旧形式の midi_map.json も読み込む。
    """
    profiles = []
    seen = set()

    def _add(port_hint, mmap):
        key = (port_hint or "").strip()
        if key and key not in seen:
            seen.add(key)
            profiles.append((key, mmap))

    if os.path.isdir(MIDI_MAPS_DIR):
        for fn in sorted(os.listdir(MIDI_MAPS_DIR)):
            if not fn.endswith(".json"):
                continue
            try:
                with open(os.path.join(MIDI_MAPS_DIR, fn), encoding="utf-8") as f:
                    mmap = json.load(f)
                _add(mmap.get("port") or fn[:-5], mmap)
            except Exception:
                pass
    if os.path.exists(MIDI_MAP_PATH):
        try:
            with open(MIDI_MAP_PATH, encoding="utf-8") as f:
                mmap = json.load(f)
            _add(mmap.get("port") or CFG.get("midi_port_hint", ""), mmap)
        except Exception:
            pass
    return profiles


def _match_profile(profiles, port_name):
    for hint, mmap in profiles:
        if hint and (hint in port_name or port_name in hint):
            return mmap
    return None


def _midi_session(mido, port_name, mmap):
    # FLX4のように「同じ番号・別チャンネル」で送る機種があるため、
    # CC/ノートは必ず (チャンネル, 番号) の組で引く (チャンネルは mido の 0 始まり)
    cc_map = {}
    for k, v in mmap.get("cc", {}).items():
        ch = v.get("channel", 1) - 1
        cc_map[(ch, v["cc"])] = (k, "msb")
        if v.get("cc_lsb") is not None:
            cc_map[(ch, v["cc_lsb"])] = (k, "lsb")
    note_map = {(v.get("channel", 1) - 1, v["note"]): k
                for k, v in mmap.get("note", {}).items()}
    _raw = {}
    with mido.open_input(port_name) as port:
        for msg in port:
            if msg.type == "control_change" and (msg.channel, msg.control) in cc_map:
                key, part = cc_map[(msg.channel, msg.control)]
                if key in _faders:
                    raw = _raw.setdefault(key, {})
                    raw[part] = msg.value
                    if "msb" in raw and "lsb" in raw:
                        # 14bitフェーダー: MSB/LSBを合成して 0-127 スケールに戻す
                        _faders[key] = ((raw["msb"] << 7) | raw["lsb"]) / 16383.0 * 127.0
                    else:
                        _faders[key] = raw.get("msb", msg.value)
            elif msg.type == "note_on" and msg.velocity > 0 and (msg.channel, msg.note) in note_map:
                key = note_map[(msg.channel, msg.note)]
                if key == "play1":
                    _midi_playing[1] = not bool(_midi_playing[1])
                elif key == "play2":
                    _midi_playing[2] = not bool(_midi_playing[2])


def midi_loop():
    """接続中のコントローラーを自動判別し、抜き差しに追従する監視ループ。"""
    try:
        import mido
    except ImportError:
        print("[midi] mido が入っていません: pip3 install mido python-rtmidi")
        return
    announced_wait = False
    while True:
        profiles = load_midi_profiles()
        if not profiles:
            if not announced_wait:
                print("[midi] 学習済みプロファイルが無いため待機中。"
                      "先に midi_learn.py を実行してください (後から追加しても自動で拾います)。")
                announced_wait = True
            time.sleep(10)
            continue
        announced_wait = False
        try:
            names = mido.get_input_names()
        except Exception:
            names = []
        port_name, mmap = None, None
        for n in names:
            m = _match_profile(profiles, n)
            if m is not None:
                port_name, mmap = n, m
                break
        if port_name is None:
            time.sleep(5)
            continue
        print(f"[midi] 接続: {port_name}")
        with state_lock:
            state["midi_connected"] = True
        try:
            _midi_session(mido, port_name, mmap)
        except Exception as e:
            print(f"[midi] 切断されました ({e}) — 再接続を待ちます")
        with state_lock:
            state["midi_connected"] = False
        time.sleep(3)


def ticker_loop():
    """読み取りの合間に、再生中デッキの位置を実時間で進める (位置表示の内挿)。
    画面読み取りは再生中でも1秒以上かかるため、その間も位置と pos_at を
    0.25秒ごとに進め、表示側の遅延をほぼゼロに保つ。実値は次の読み取りで補正される。"""
    while True:
        time.sleep(0.25)
        now = time.time()
        with state_lock:
            decks = state.get("decks") or {}
            for d in (1, 2):
                a = _anchor.get(d)
                dk = decks.get(d) or decks.get(str(d))
                if not a or not dk:
                    continue
                ts, pos, playing, dur = a
                if not playing or pos is None:
                    continue
                np_ = pos + (now - ts)
                if dur:
                    np_ = min(np_, dur)
                dk["position_sec"] = round(np_, 1)
                dk["pos_at"] = now


# ---------- オンライン中継 (push) ----------

def push_loop():
    # relay_url / relay_token は設定ページから実行中に変更できるため、
    # ループのたびに CFG を読み直す (未設定の間は待機し、設定されたら送り始める)
    last_log = 0.0
    last_sig = None
    last_event = None
    last_push = 0.0

    def _event_sig(snapshot):
        # 曲・オンエア・再生状態・フェーダーが変わったら即pushするための署名
        decks = snapshot.get("decks") or {}
        parts = tuple(((decks.get(str(d)) or {}).get("title"),
                       (decks.get(str(d)) or {}).get("playing")) for d in (1, 2))
        fad = snapshot.get("faders") or {}
        fr = tuple(None if fad.get(k) is None else int(round(fad[k]))
                   for k in ("ch1", "ch2", "cross"))
        # オンエアデッキの位置 (0.5秒粒度) も署名に入れ、内挿の進みに連動して送る
        oa = snapshot.get("on_air")
        odeck = decks.get(str(oa)) or {}
        pos_sig = round((odeck.get("position_sec") or 0) * 2) if oa else None
        return (parts, snapshot.get("on_air"),
                (snapshot.get("next") or {}).get("title"), fr,
                snapshot.get("midi_connected"), snapshot.get("status"), pos_sig)

    while True:
        base_url = CFG.get("relay_url") or ""
        if not base_url:
            time.sleep(1.0)
            continue
        try:
            with state_lock:
                snapshot = json.loads(json.dumps(state, ensure_ascii=False))
            ev = _event_sig(snapshot)
            now = time.time()
            # 変化があれば即送信。それ以外は push_seconds 間隔の定期送信 (位置の更新用)
            if ev == last_event and now - last_push < float(CFG["push_seconds"]):
                time.sleep(0.2)
                continue
            decks = snapshot.get("decks") or {}
            sig = tuple((decks.get(str(d)) or {}).get("title") for d in (1, 2)) + \
                ((snapshot.get("next") or {}).get("title"),)
            if sig == last_sig:
                # 曲が変わっていない間はジャケット実データを送らない (表示側で曲ごとに保持)
                for d in decks.values():
                    if d:
                        d.pop("artwork_data", None)
                if snapshot.get("next"):
                    snapshot["next"].pop("artwork_data", None)
            else:
                last_sig = sig
            payload = json.dumps(snapshot, ensure_ascii=False).encode("utf-8")
            # 部屋 (DJ名) は /setup から実行中に変更できるため、送信ごとに組み立てる
            url = base_url
            room = current_room()
            if room:
                url += ("&" if "?" in url else "?") + "room=" + urllib.parse.quote(room)
            req = urllib.request.Request(
                url, data=payload, method="POST",
                headers={"Content-Type": "application/json",
                         "X-Token": CFG.get("relay_token", ""),
                         # Cloudflareが Python-urllib のUAを403で弾くため必須 (実測で確認)
                         "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                                       "Chrome/126.0 Safari/537.36"})
            urllib.request.urlopen(req, timeout=5).read()
            last_event = ev
            last_push = time.time()
        except Exception as e:
            # 失敗を握り潰さない (本番で無音障害にならないよう、間引いて表示する)
            if time.time() - last_log > 20:
                print(f"[push] 送信失敗: {e} (config.json の relay_token を確認してください)")
                last_log = time.time()
        time.sleep(0.2)


# ---------- 部屋 (DJ名) の実行時設定 ----------

_dyn_room = {"room": (CFG.get("room") or "").strip()}
ROOM_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def current_room():
    return _dyn_room["room"]


def set_room(name):
    """DJ名 (部屋名) を検証して即時反映し、config.json にも保存する。

    部屋は中継側に事前登録が要らない (最初の push で自動的に立つ) ので、
    ここで名前を変えるだけで次の送信から新しい部屋に届く。
    空文字は既定の部屋 (main) に戻す。検証NGなら None を返す。
    """
    name = (name or "").strip()
    if name and not ROOM_NAME_RE.match(name):
        return None
    _dyn_room["room"] = name
    CFG["room"] = name
    try:
        data = {}
        if os.path.exists(CONFIG_PATH):
            with open(CONFIG_PATH, encoding="utf-8") as f:
                data = json.load(f)
        data["room"] = name
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[setup] config.json 保存失敗: {e}", file=sys.stderr)
    print(f"[setup] 部屋 (DJ名) を '{name or 'main'}' に設定しました")
    return name


def display_url():
    """VJ に渡す表示ページの URL (今の部屋付き)。"""
    base = CFG.get("relay_url") or ""
    if base.endswith("/push"):
        base = base[:-len("/push")]
    base = base.rstrip("/")
    if not base:
        return ""
    room = current_room()
    if room:
        return base + "/?room=" + urllib.parse.quote(room)
    return base + "/"


def _save_config(updates):
    """config.json に updates をマージ保存し、実行中 CFG にも反映する。"""
    data = {}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = {}
    data.update(updates)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    CFG.update(updates)


def apply_settings(params):
    """設定フォームの内容を検証して保存する。(成否, メッセージ) を返す。"""
    def one(name):
        v = params.get(name)
        return v[0] if v else None

    updates = {}
    for name, lo, hi in (("push_seconds", 0.2, 10.0), ("poll_seconds", 0.2, 10.0)):
        raw = one(name)
        if raw:
            try:
                val = float(raw)
            except ValueError:
                return False, "間隔は数値で入力してください"
            updates[name] = min(hi, max(lo, val))
    raw = one("port")
    if raw:
        try:
            pnum = int(raw)
        except ValueError:
            return False, "ポートは数値で入力してください"
        if not (1024 <= pnum <= 65535):
            return False, "ポートは 1024〜65535 で入力してください"
        updates["port"] = pnum
    url = (one("relay_url") or "").strip()
    if url and not url.startswith(("https://", "http://")):
        return False, "中継URLは https:// で始まるURLを入力してください"
    updates["relay_url"] = url
    token = one("relay_token")
    if token:  # 空欄なら現在のトークンを維持する
        updates["relay_token"] = token.strip()
    hint = one("midi_port_hint")
    if hint is not None:
        updates["midi_port_hint"] = hint.strip()
    for name in ("fast_fetch", "db_metadata", "itunes_lookup", "youtube_lookup"):
        updates[name] = one(name) is not None
    _save_config(updates)
    if "fast_fetch" in updates:
        # 切り替えたら次の取得で再プローブし、常駐プロセスも作り直す
        _ax_ok["checked"] = False
        _ax_daemon_stop()
    room = one("room")
    if room is not None and set_room(room) is None:
        return False, "DJ名に使えるのは半角英数字と - _ だけです（32文字まで）"
    return True, "設定を保存しました"


_SETTINGS_HTML = """<!DOCTYPE html>
<html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>NOW PLAYING 設定</title>
<style>
  body { font-family: "Hiragino Kaku Gothic ProN", "Yu Gothic", sans-serif;
         background:#0b0b12; color:#fff; margin:0; padding:32px 18px; }
  .card { max-width:560px; margin:0 auto; background:rgba(255,255,255,.06);
          border:1px solid rgba(255,255,255,.15); border-radius:16px; padding:24px; }
  h1 { font-size:17px; letter-spacing:.18em; margin:0 0 6px; }
  h2 { font-size:13px; letter-spacing:.12em; color:#ffb86b; margin:26px 0 8px; }
  p, label { font-size:13px; color:rgba(255,255,255,.75); line-height:1.8; }
  .msg { color:#ffb86b; font-weight:700; }
  table { width:100%; border-collapse:collapse; font-size:13.5px; }
  td { padding:5px 4px; border-bottom:1px solid rgba(255,255,255,.08); }
  td.k { color:rgba(255,255,255,.6); width:38%; }
  input[type=text], input[type=password], input[type=number] {
          width:100%; box-sizing:border-box; font-size:15px; padding:10px 12px;
          border-radius:10px; border:1px solid rgba(255,255,255,.3);
          background:rgba(0,0,0,.35); color:#fff; margin:4px 0 12px; }
  .chk { display:block; margin:6px 0; font-size:14px; color:#fff; }
  .chk input { transform:scale(1.25); margin-right:8px; }
  .note { font-size:11.5px; color:rgba(255,255,255,.5); }
  button { font:inherit; font-weight:700; font-size:15px; cursor:pointer;
          color:#0b0b12; background:linear-gradient(90deg,#ffb86b,#ff8c42);
          border:none; border-radius:999px; padding:12px 22px; width:100%; margin-top:18px; }
  .url { word-break:break-all; background:rgba(0,0,0,.35); border-radius:10px;
         padding:11px 12px; font-size:13.5px; margin-top:8px; }
  a { color:#8fd3ff; }
</style></head><body>
<div class="card">
  <h1>NOW PLAYING 設定</h1>
  __MSG__
  <h2>状態</h2>
  <table>
    <tr><td class="k">バージョン</td><td>__VERSION__</td></tr>
    <tr><td class="k">更新</td><td>__UPDATE__</td></tr>
    <tr><td class="k">動作状態</td><td>__STATUS__</td></tr>
    <tr><td class="k">高速読み取り (axfetch)</td><td>__AX__</td></tr>
    <tr><td class="k">MIDI</td><td>__MIDI__</td></tr>
    <tr><td class="k">オンエア中</td><td>__ONAIR__</td></tr>
    <tr><td class="k">オンライン中継</td><td>__RELAY__</td></tr>
  </table>
  <p style="margin-top:14px;">VJ・PAに渡す表示URL（この部屋専用）:</p>
  <div class="url"><a href="__URL__">__URL__</a></div>
  <p class="note">表示ページの「AUTO」にしておくと、再生中のDJの部屋へ自動で切り替わります。</p>

  <form method="post" action="/setup">
  <h2>DJ名（部屋分け）</h2>
  <p>DJ名を入れると、その名前の部屋が自動で立ちます（事前登録は不要です）。
     使えるのは半角英数字と <b>-</b> <b>_</b> だけ、32文字までです。</p>
  <input type="text" name="room" value="__ROOM__" placeholder="例: nao" autocomplete="off">

  <h2>オンライン中継</h2>
  <label>中継URL（/push まで）</label>
  <input type="text" name="relay_url" value="__RELAY_URL__" placeholder="https://…/push" autocomplete="off">
  <label>中継トークン（変更する場合のみ入力。空欄なら今のまま）</label>
  <input type="password" name="relay_token" value="" autocomplete="off">
  <label>送信間隔（秒）</label>
  <input type="number" name="push_seconds" value="__PUSH_SEC__" step="0.1" min="0.2" max="10">

  <h2>読み取り・補完</h2>
  <label>画面の読み取り間隔（秒）</label>
  <input type="number" name="poll_seconds" value="__POLL_SEC__" step="0.1" min="0.2" max="10">
  <label class="chk"><input type="checkbox" name="fast_fetch"__CK_FAST__>高速読み取り (axfetch) を使う</label>
  <label class="chk"><input type="checkbox" name="db_metadata"__CK_DB__>RekordboxのDBで曲情報を補完する <span class="note">※再起動で反映</span></label>
  <label class="chk"><input type="checkbox" name="itunes_lookup"__CK_ITUNES__>ジャケットを iTunes で補完する</label>
  <label class="chk"><input type="checkbox" name="youtube_lookup"__CK_YT__>YouTube の MV / AMV を探す</label>

  <h2>その他</h2>
  <label>MIDIの機種名の目印</label>
  <input type="text" name="midi_port_hint" value="__MIDI_HINT__" autocomplete="off">
  <label>ローカルサーバーのポート <span class="note">※再起動で反映</span></label>
  <input type="number" name="port" value="__PORT__" min="1024" max="65535">
  <button type="submit">設定を保存する</button>
  </form>
</div>
</body></html>"""


_update_busy = {"busy": False}


def _update_check_bg(force=False):
    def run():
        try:
            import updater
            updater.check(VERSION, force=force)
        except Exception:
            pass
    threading.Thread(target=run, daemon=True).start()


def _update_cell():
    try:
        import updater
    except Exception:
        return "利用できません"
    info = updater.cached_info()
    if info is None:
        _update_check_bg()
        return "確認中…（少し待ってから開き直してください）"
    if info.get("error"):
        cell = "確認できませんでした（オフラインの可能性）"
    elif info.get("available") and info.get("full_install_required"):
        cell = (f"新しいバージョン {html.escape(str(info.get('version')))} があります。"
                "この版は手動インストールが必要です。"
                + html.escape(info.get("notes") or ""))
    elif info.get("available"):
        cell = (f"新しいバージョン <b>{html.escape(str(info.get('version')))}</b> があります"
                + (f"<br>{html.escape(info['notes'])}" if info.get("notes") else "")
                + '<form method="post" action="/apply-update">'
                  '<button type="submit" style="width:auto;padding:8px 18px;'
                  'margin-top:8px;font-size:13.5px;">'
                  "今すぐ更新する（自動で再起動します）</button></form>")
        return cell
    else:
        cell = "最新です"
    cell += ('<form method="post" action="/check-update">'
             '<button type="submit" style="width:auto;padding:6px 14px;'
             'margin-top:8px;font-size:12.5px;">更新を確認する</button></form>')
    return cell


def settings_page(msg=""):
    with state_lock:
        st = dict(state)
    if not _ax_ok["checked"]:
        ax_label = "未確認（次の画面取得で判定します）"
    elif _ax_ok["ok"]:
        ax_label = "有効（高速）"
    else:
        ax_label = "無効（osascript で動作中）"
    decks = st.get("decks") or {}
    oa = st.get("on_air")
    cur = decks.get(oa) or {}
    onair_label = "なし"
    if oa in (1, 2) and cur.get("title"):
        onair_label = f"Deck {oa}: {cur['title']}"
    relay_url = CFG.get("relay_url") or ""
    relay_label = ("送信中: " + relay_url) if relay_url else "未設定（ローカルのみ）"

    def ck(name):
        return " checked" if CFG.get(name, True) else ""

    page = _SETTINGS_HTML
    page = page.replace("__MSG__", f'<p class="msg">{html.escape(msg)}</p>' if msg else "")
    page = page.replace("__VERSION__", VERSION)
    page = page.replace("__UPDATE__", _update_cell())
    page = page.replace("__STATUS__", html.escape(str(st.get("status") or "-")))
    page = page.replace("__AX__", ax_label)
    page = page.replace("__MIDI__", "接続中" if st.get("midi_connected") else "未接続")
    page = page.replace("__ONAIR__", html.escape(onair_label))
    page = page.replace("__RELAY__", html.escape(relay_label))
    page = page.replace("__URL__", html.escape(display_url()))
    page = page.replace("__ROOM__", html.escape(current_room()))
    page = page.replace("__RELAY_URL__", html.escape(relay_url))
    page = page.replace("__PUSH_SEC__", str(CFG.get("push_seconds", 1.0)))
    page = page.replace("__POLL_SEC__", str(CFG.get("poll_seconds", 1.0)))
    page = page.replace("__CK_FAST__", ck("fast_fetch"))
    page = page.replace("__CK_DB__", ck("db_metadata"))
    page = page.replace("__CK_ITUNES__", ck("itunes_lookup"))
    page = page.replace("__CK_YT__", ck("youtube_lookup"))
    page = page.replace("__MIDI_HINT__", html.escape(str(CFG.get("midi_port_hint", ""))))
    page = page.replace("__PORT__", str(CFG.get("port", 8765)))
    return page


# ---------- HTTP ----------

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.startswith("/setup") or self.path.startswith("/settings"):
            self._send(200, settings_page(), "text/html; charset=utf-8")
        elif self.path.startswith("/api"):
            with state_lock:
                payload = json.dumps(state, ensure_ascii=False)
            self._send(200, payload, "application/json; charset=utf-8")
        elif self.path == "/" or self.path.startswith("/overlay"):
            try:
                with open(os.path.join(BASE, "overlay.html"), encoding="utf-8") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            except FileNotFoundError:
                self._send(404, "overlay.html not found", "text/plain; charset=utf-8")
        else:
            self._send(404, "not found", "text/plain; charset=utf-8")

    def _apply_update(self):
        try:
            import updater
        except Exception:
            self._send(400, settings_page("更新機能が読み込めませんでした"),
                       "text/html; charset=utf-8")
            return
        if not updater.bundle_path():
            self._send(400, settings_page("自動更新はアプリ版でのみ使えます"),
                       "text/html; charset=utf-8")
            return
        info = updater.check(VERSION, force=True)
        if (not info.get("available") or info.get("full_install_required")
                or not info.get("delta_url")):
            self._send(400, settings_page("適用できる更新がありません"),
                       "text/html; charset=utf-8")
            return
        try:
            updater.apply_update(info)
        except Exception as e:
            self._send(500, settings_page(f"更新に失敗しました: {e}"),
                       "text/html; charset=utf-8")
            return
        self._send(200, settings_page(
            f"v{info['version']} に更新しました。再起動します…"),
            "text/html; charset=utf-8")
        if updater.schedule_restart():
            threading.Timer(1.2, lambda: os._exit(0)).start()

    def do_POST(self):
        if self.path.startswith("/check-update"):
            try:
                import updater
                updater.check(VERSION, force=True)
                msg = "更新の確認をしました"
            except Exception:
                msg = "更新の確認に失敗しました"
            self._send(200, settings_page(msg), "text/html; charset=utf-8")
        elif self.path.startswith("/apply-update"):
            self._apply_update()
        elif self.path.startswith("/setup") or self.path.startswith("/settings"):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            body = self.rfile.read(length).decode("utf-8") if length > 0 else ""
            params = urllib.parse.parse_qs(body)
            ok, msg = apply_settings(params)
            self._send(200 if ok else 400, settings_page(msg),
                       "text/html; charset=utf-8")
        else:
            self._send(404, "not found", "text/plain; charset=utf-8")


def main():
    threading.Thread(target=poll_loop, daemon=True).start()
    threading.Thread(target=ticker_loop, daemon=True).start()
    threading.Thread(target=midi_loop, daemon=True).start()
    threading.Thread(target=enrich_loop, daemon=True).start()
    threading.Thread(target=push_loop, daemon=True).start()
    threading.Thread(target=lambda: (time.sleep(5), _update_check_bg()),
                     daemon=True).start()
    port = int(CFG["port"])
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"NOW PLAYING v{VERSION} server: http://localhost:{port}/")
    print(f"設定ページ: http://localhost:{port}/setup  部屋: {current_room() or 'main'}")
    if os.environ.get("NP_APP") or not current_room():
        # アプリ版では起動のたびに設定ページを開く (状態確認もここでできる)。
        # ターミナル起動時は DJ名が未設定の初回だけ開く
        threading.Timer(1.0, lambda: webbrowser.open(
            f"http://localhost:{port}/setup")).start()
    if CFG.get("relay_url"):
        print(f"オンライン中継: {CFG['relay_url']} へ push 中")
    print("停止: Ctrl+C")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
