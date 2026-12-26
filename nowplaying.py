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
import atexit
import errno
import html
import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.5.4"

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
    "dj_name": "",          # 表示用のDJ名 (日本語可)。空なら部屋名を表示する
    "dj2_name": "",         # B2B相手のDJ名。設定すると「DJ切替」で current_dj を切り替えられる
    "current_dj": "",       # B2Bで今プレイしているDJ (切替時に保存され、再起動後も保持)
    "deck_layout": "auto",  # "auto" (2Deck/4Deck自動判定) / "2" / "4"
    "itunes_lookup": True,   # ジャケット未取得時に iTunes Search API で補完する
    "db_metadata": True,     # master.db ハイブリッド補完 (dbmeta.py / pyrekordbox が必要)
    "fast_fetch": True,      # pyobjc直接読み (axfetch.py) を優先し、失敗時は osascript に自動フォールバック
    "youtube_lookup": True,  # 再生曲の YouTube URL を解決して VJ 表示に載せる
    "display_offset_ms": 40,  # 位置精密化の表示遅延オフセット (ms)。表示が遅れて見えたら増やす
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


def identity_fields():
    """relay へ送る識別情報 (source_id / dj_name / current_dj / vs_names)。

    - F2F: 2台のMacで同じ room、違う dj_name にすると source_id で区別できる
    - B2B: 1台で dj2_name を設定し、current_dj を切り替える
    """
    dj = (CFG.get("dj_name") or "").strip()
    dj2 = (CFG.get("dj2_name") or "").strip()
    room = (CFG.get("room") or "").strip()
    display = dj or room or "main"
    cur = (CFG.get("current_dj") or "").strip()
    if not cur or cur not in (display, dj2):
        cur = display
    return {
        "source_id": dj or room or "main",
        "dj_name": display,
        "current_dj": cur,
        "vs_names": [display, dj2] if dj2 else None,
    }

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
state.update(identity_fields())
_prev_times = {1: set(), 2: set(), 3: set(), 4: set()}
_time_playing = {1: False, 2: False, 3: False, 4: False}
_anchor = {}             # deck -> (sample_ts, position_sec, playing, duration_sec) 位置内挿用
_time_known = {1: False, 2: False, 3: False, 4: False}
_last_good = {}          # deck -> (deck_info, timestamp) 部分的に欠けた取得の保持用
_enrich = {}             # (title, artist) -> {"work":..., "artwork":...}  # 時間表示を2回連続で読めたか（読めたときは時間判定を優先）
_midi_playing = {1: None, 2: None, 3: None, 4: None}   # MIDIのPLAYボタンで得た状態 (None=未取得)
_faders = {"ch1": None, "ch2": None, "ch3": None, "ch4": None, "cross": None}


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


_TEXT_ROLES = ("AXStaticText", "AXTextField", "AXTextArea")
_layout_active = {"value": 2}   # 直近に判定したデッキ構成 (切替ログ用)


def _extract_deck(zone, head_top, head_bottom, tempo_top=None, tempo_bottom=None):
    """1デッキ分のヘッダー帯から 曲名/アーティスト/BPM/キー/時間 を抽出する。

    2Deck・4Deck 共通。tempo 帯が渡された場合 (2Deck) はその数値を実際の
    再生BPMとし、無い場合 (4Deck) はヘッダー帯の数値を使う。
    """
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
    tempo_cands = []
    if tempo_top is not None and tempo_bottom is not None:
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
    return deck_info


def _detect_layout(win, items):
    """デッキ構成を判定して (2|4, [row_y, ...]) を返す。

    auto: 時間表示 (mm:ss) の要素を y の近さ (間隔40px超で別行) で行にまとめ、
    デッキ領域 (上端から高さの80%未満) で左右両側に時間がある行が2行以上
    あれば 4Deck とみなす (上段=Deck1/2、下段=Deck3/4)。
    config の deck_layout が "2"/"4" なら判定を固定する。
    """
    forced = str(CFG.get("deck_layout") or "auto").strip()
    if forced == "2":
        return 2, []
    wx, wy, ww, wh = win
    mid_x = wx + ww / 2
    time_items = [it for it in items
                  if it["role"] in _TEXT_ROLES and TIME_RE.match(it["text"])
                  and wx <= it["x"] < wx + ww
                  and wy <= it["y"] < wy + wh * 0.8]
    rows = []
    for it in sorted(time_items, key=lambda z: (z["y"], z["x"])):
        if not rows or it["y"] - rows[-1][-1]["y"] > 40:
            rows.append([it])
        else:
            rows[-1].append(it)
    qualifying = [min(it["y"] for it in row) for row in rows
                  if any(it["x"] < mid_x for it in row)
                  and any(it["x"] >= mid_x for it in row)]
    if forced == "4":
        if len(qualifying) >= 2:
            return 4, qualifying[:2]
        # 時間表示から行を特定できない場合は推定位置で読む (実機未検証)
        row0 = qualifying[0] if qualifying else wy + 220
        return 4, [row0, row0 + max(160, int(wh * 0.28))]
    if len(qualifying) >= 2:
        return 4, qualifying[:2]
    return 2, []


def parse_decks(win, items):
    """実機 (Rekordbox 7 / 2Deck Horizontal) のダンプで較正した抽出ルール。

    - デッキ境界はウィンドウ中央 (ボタンにラベルが無く、SYNCアンカーは使えない)
    - タイトル/時間/BPM/キーはデッキヘッダー帯 (上端+150〜+300) にある
    - アーティストはタイトルの真下 (2行目) に出ることがある
    - 時間の小数部 (.2 等) は独立要素なので、直前の mm:ss 要素に結合する
    - BPMはテンポ帯 (上端+330〜+440) の数値が実際の再生BPM。ヘッダー数値は予備
    4Deck 時は時間表示の行を基準にヘッダー帯 (行の上70〜下80) を切り替える
    (実機未検証)。
    """
    wx, wy, ww, wh = win
    mid_x = wx + ww / 2
    layout, row_ys = _detect_layout(win, items)
    if layout != _layout_active["value"]:
        _layout_active["value"] = layout
        if layout == 4:
            print("[layout] 4Deckとして読み取っています (実機未検証)")
        else:
            print("[layout] 2Deckとして読み取っています")
    decks = {}
    if layout == 2:
        head_top, head_bottom = wy + 150, wy + 300
        tempo_top, tempo_bottom = wy + 330, wy + 440
        for deck_no, in_zone in ((1, lambda x: x < mid_x), (2, lambda x: x >= mid_x)):
            zone = [it for it in items
                    if it["role"] in _TEXT_ROLES and it["x"] >= wx and in_zone(it["x"])]
            decks[deck_no] = _extract_deck(zone, head_top, head_bottom,
                                           tempo_top, tempo_bottom)
    else:
        for deck_no, left, row_y in ((1, True, row_ys[0]), (2, False, row_ys[0]),
                                     (3, True, row_ys[1]), (4, False, row_ys[1])):
            zone = [it for it in items
                    if it["role"] in _TEXT_ROLES and it["x"] >= wx
                    and (it["x"] < mid_x if left else it["x"] >= mid_x)]
            decks[deck_no] = _extract_deck(zone, row_y - 70, row_y + 80)
    return decks


def compute_on_air(decks):
    """再生状態とフェーダーからオンエアデッキとNEXTを決める。
    時間表示が読めているデッキは時間の進行を優先する（MIDIのPLAYは
    押すたび反転で追うため、Rekordbox側で直接再生/停止するとズレる）。
    時間表示が読めないときだけMIDIのPLAY状態を使う。
    4Deck時は Deck1/3 がクロスフェーダー左 (A)、Deck2/4 が右 (B)。"""
    deck_nos = sorted(d for d in decks.keys() if decks.get(d) is not None)
    playing = {}
    for d in deck_nos:
        if _time_known.get(d):
            playing[d] = _time_playing.get(d, False)
        elif _midi_playing.get(d) is not None:
            playing[d] = _midi_playing[d]
        else:
            playing[d] = _time_playing.get(d, False)
        decks[d]["playing"] = playing[d]
    f = _faders
    cur = state.get("on_air")
    has_fader = (f.get("cross") is not None
                 or any(f.get(f"ch{d}") is not None for d in deck_nos))
    gain = {}
    if has_fader:
        for d in deck_nos:
            ch = f.get(f"ch{d}")
            # 未学習のフェーダーは係数1として扱う (ch無し=クロスのみ、
            # クロス無し=chのみ、両方無し=1)
            g = (ch / 127.0) if ch is not None else 1.0
            if f.get("cross") is not None:
                x = f["cross"] / 127.0
                g *= min(1.0, (1.0 - x) * 2) if d in (1, 3) else min(1.0, x * 2)
            gain[d] = g
        # ヒステリシス: 今のオンエアデッキのフェーダーが上がっている間は表示を切り替えない。
        # ミックス中に両方上がっていてもチラつかず、下げ切った時点で切り替わる (元ツールの現場知見)
        if cur in deck_nos and playing.get(cur) and gain.get(cur, 0) > 0.05:
            on_air = cur
        else:
            candidates = [d for d in deck_nos if playing[d] and gain[d] > 0.05]
            if candidates:
                on_air = max(candidates, key=lambda d: (gain[d], -d))
            else:
                on_air = cur if cur in deck_nos else None
    else:
        candidates = [d for d in deck_nos if playing[d]]
        if len(candidates) == 1:
            on_air = candidates[0]
        elif cur in deck_nos:
            on_air = cur
        elif candidates:
            on_air = candidates[0]
        else:
            on_air = None
    nxt = None
    if on_air in deck_nos:
        others = [d for d in deck_nos
                  if d != on_air and decks[d].get("title")]
        if others:
            # NEXTは「再生中の他デッキ」を優先し、その中でゲイン最大のもの。
            # 再生中が無ければロード済みの中でゲイン最大 (同点は若いデッキ番号)
            pool = [d for d in others if playing.get(d)] or others
            other = max(pool, key=lambda d: (gain.get(d, 0.0), -d))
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



class PositionRefiner:
    """0.1秒刻みの画面表示から再生位置を精密化する (バーニア方式)。

    Rekordbox の時間表示は 0.1 秒で切り捨てられるため、表示値 d を
    読んだ時刻 t では真の位置は [d, d+0.1) の区間にある。再生速度
    rate (ピッチ込み) が分かれば、各サンプルは
    offset = 真位置 - rate*t に対して [d - rate*t, d - rate*t + 0.1)
    という区間制約を与える。複数サンプルの区間を交差させると
    offset の不確かさが 0.1 秒より細かく絞れる (読み取り時刻の
    ばらつきが大きい場合は交差が空になるので中央値へフォールバック)。
    グリッド (PQTZ) がある場合は、推定位置が拍の直近 (±15ms) に
    あるときだけ拍へスナップする (ホットキュー/ループ開始は拍上に
    あるため)。表示遅延の残差は display_offset_ms で補正する。
    """

    def __init__(self):
        self.title = None
        self.samples = []  # [(t_read, disp_pos)]

    def reset(self, title=None):
        self.title = title
        self.samples = []

    def update(self, t_read, disp_pos, rate, playing, title,
               grid=None, offset_ms=40):
        """(精密化位置 t_read 時点, rate) を返す。disp_pos が None なら (None, rate)。"""
        if disp_pos is None:
            return None, rate
        if title != self.title:
            self.reset(title)
        if not playing:
            self.samples = []
            return round(disp_pos, 3), rate
        # シーク/キュージャンプ検知: 前回サンプルからの予測と大きくずれたら仕切り直し
        if self.samples:
            pt, pp = self.samples[-1]
            if abs(disp_pos - (pp + rate * (t_read - pt))) > 1.0:
                self.samples = []
        self.samples.append((t_read, disp_pos))
        self.samples = [(ts, pp) for ts, pp in self.samples
                        if t_read - ts <= 8.0][-24:]
        offsets = [pp - rate * ts for ts, pp in self.samples]
        lo = max(offsets)
        hi = min(o + 0.1 for o in offsets)
        if lo < hi:
            offset = (lo + hi) / 2.0
        else:
            srt = sorted(offsets)
            offset = srt[len(srt) // 2] + 0.05
        pos = offset + rate * t_read
        # 推定が表示値の区間から外れすぎないよう保険をかける
        pos = min(max(pos, disp_pos - 0.05), disp_pos + 0.15)
        pos = self._grid_snap(pos, grid)
        return round(pos + offset_ms / 1000.0, 3), rate

    @staticmethod
    def _grid_snap(pos, grid):
        if not grid or not grid.get("bpm"):
            return pos
        beat_len = 60.0 / float(grid["bpm"])
        first = float(grid.get("first_beat") or 0.0)
        k = round((pos - first) / beat_len)
        beat_t = first + k * beat_len
        if abs(pos - beat_t) <= 0.015:
            return beat_t
        return pos


def beat_phase_of(pos, grid):
    """グリッドから (ビート内フェーズ 0..1, 小節内の拍 1..4) を返す。
    グリッドが無い/位置不明なら (None, None)。位置は曲内秒 (ピッチ前の時間軸)。"""
    if pos is None or not grid or not grid.get("bpm"):
        return None, None
    beat_len = 60.0 / float(grid["bpm"])
    first = float(grid.get("first_beat") or 0.0)
    beats = (pos - first) / beat_len
    phase = beats - int(beats // 1)
    in_bar = int(beats // 1) % 4 + 1
    return round(phase, 3), in_bar


_refiners = {1: PositionRefiner(), 2: PositionRefiner(),
             3: PositionRefiner(), 4: PositionRefiner()}


def _playback_rate(deck):
    """表示BPM (ピッチ込み) / DB BPM から再生速度を推定する。"""
    bpm = deck.get("bpm")
    db_bpm = deck.get("db_bpm") or (deck.get("grid") or {}).get("bpm")
    if bpm and db_bpm:
        return min(1.25, max(0.8, float(bpm) / float(db_bpm)))
    return 1.0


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
                deck_nos = sorted(decks.keys())
                now_ts = time.time()
                for d in deck_nos:
                    # position_sec が真だった時刻 (表示側で遅延を補正するための基準)
                    decks[d]["pos_at"] = now_ts
                for d in deck_nos:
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
                    for k in ("album", "comment", "waveform", "wave_color", "grid", "cues", "artwork_data", "youtube_url", "youtube_amv_url"):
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
                for d in deck_nos:
                    _sanitize_deck(d, decks[d], now_ts)
                for d in deck_nos:
                    cur = set(decks[d]["times"])
                    _time_known[d] = bool(cur and _prev_times[d])
                    _time_playing[d] = bool(_time_known[d] and cur != _prev_times[d])
                    _prev_times[d] = cur
                on_air, nxt = compute_on_air(decks)
                # 位置精密化: 読み取り時刻は取得の中央 (t0+dur/2) とみなし、
                # 精密化位置を now_ts 時点へ外挿して pos_at と揃える
                read_ts = t0 + dur / 2.0
                try:
                    offset_ms = float(CFG.get("display_offset_ms", 40))
                except Exception:
                    offset_ms = 40.0
                for d in deck_nos:
                    rate = _playback_rate(decks[d])
                    refined, rate = _refiners[d].update(
                        read_ts, decks[d].get("position_sec"), rate,
                        bool(decks[d].get("playing")),
                        decks[d].get("title"), grid=decks[d].get("grid"),
                        offset_ms=offset_ms)
                    if refined is not None and decks[d].get("playing"):
                        refined = round(refined + rate * (now_ts - read_ts), 3)
                    decks[d]["position_refined_sec"] = refined
                    decks[d]["pos_rate"] = round(rate, 4)
                    phase, in_bar = beat_phase_of(refined, decks[d].get("grid"))
                    decks[d]["beat_phase"] = phase
                    decks[d]["beat_in_bar"] = in_bar
                rb_seen = True
                rb_gone_since = None
                with state_lock:
                    state["status"] = "ok"
                    state["decks"] = decks
                    state["on_air"] = on_air
                    state["next"] = nxt
                    # 2Deck時は従来通り ch1/ch2/cross のみ送る (ch3/ch4は4Deck時のみ)
                    state["faders"] = {k: v for k, v in _faders.items()
                                       if k == "cross" or int(k[2:]) in deck_nos}
                    state.update(identity_fields())
                    state["updated_at"] = time.time()
                for d in deck_nos:
                    _anchor[d] = (now_ts,
                                  decks[d].get("position_refined_sec")
                                  if decks[d].get("position_refined_sec") is not None
                                  else decks[d].get("position_sec"),
                                  bool(decks[d].get("playing", _time_playing[d])),
                                  decks[d].get("duration_sec"),
                                  decks[d].get("pos_rate") or 1.0,
                                  decks[d].get("grid"))
                # 再生中は画面読み取りを密にして、切り替わりの検知遅延を縮める
                if any(_time_playing[d] for d in deck_nos):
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
                if key in ("play1", "play2", "play3", "play4"):
                    d = int(key[-1])
                    _midi_playing[d] = not bool(_midi_playing[d])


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
            for d in (1, 2, 3, 4):
                a = _anchor.get(d)
                dk = decks.get(d) or decks.get(str(d))
                if not a or not dk:
                    continue
                ts, pos, playing, dur = a[:4]
                rate = a[4] if len(a) > 4 else 1.0
                grid = a[5] if len(a) > 5 else None
                if not playing or pos is None:
                    continue
                np_ = pos + rate * (now - ts)
                if dur:
                    np_ = min(np_, dur)
                dk["position_sec"] = round(np_, 3)
                dk["position_refined_sec"] = round(np_, 3)
                dk["pos_at"] = now
                phase, in_bar = beat_phase_of(np_, grid)
                if phase is not None:
                    dk["beat_phase"] = phase
                    dk["beat_in_bar"] = in_bar


# ---------- オンライン中継 (push) ----------

def push_loop():
    # relay_url / relay_token は設定ページから実行中に変更できるため、
    # ループのたびに CFG を読み直す (未設定の間は待機し、設定されたら送り始める)
    last_log = 0.0
    last_sig = None
    last_event = None
    last_push = 0.0
    fail_backoff = 0.0  # 送信失敗時の待機秒数 (429時に叩き続けない)

    def _event_sig(snapshot):
        # 曲・オンエア・再生状態・フェーダーが変わったら即pushするための署名
        decks = snapshot.get("decks") or {}
        parts = tuple(((decks.get(str(d)) or {}).get("title"),
                       (decks.get(str(d)) or {}).get("playing")) for d in (1, 2, 3, 4))
        fad = snapshot.get("faders") or {}
        fr = tuple(None if fad.get(k) is None else int(round(fad[k]))
                   for k in ("ch1", "ch2", "ch3", "ch4", "cross"))
        return (parts, snapshot.get("on_air"), snapshot.get("current_dj"),
                snapshot.get("source_id"),
                (snapshot.get("next") or {}).get("title"), fr,
                snapshot.get("midi_connected"), snapshot.get("status"))

    def _heartbeat(snapshot):
        # 変化がない間の定期送信間隔。再生中は位置更新のため push_seconds、
        # 停止中は5秒、Rekordbox未起動など非ライブは30秒まで落とす。
        # (2026-12-17: 常時1秒pushで放置24時間=86,400回となり無料枠を圧迫した)
        if snapshot.get("status") != "ok":
            return 30.0
        decks = snapshot.get("decks") or {}
        if any((d or {}).get("playing") for d in decks.values()):
            return float(CFG["push_seconds"])
        return 5.0

    while True:
        base_url = CFG.get("relay_url") or ""
        if not base_url:
            time.sleep(1.0)
            continue
        try:
            with state_lock:
                snapshot = json.loads(json.dumps(state, ensure_ascii=False))
                snapshot.update(identity_fields())
            ev = _event_sig(snapshot)
            now = time.time()
            # 曲・オンエア・フェーダー等の変化は即送信。それ以外は
            # 状態に応じたハートビート間隔で定期送信 (位置の更新用)
            if ev == last_event and now - last_push < _heartbeat(snapshot):
                time.sleep(0.2)
                continue
            decks = snapshot.get("decks") or {}
            sig = tuple((decks.get(str(d)) or {}).get("title") for d in (1, 2, 3, 4)) + \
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
            fail_backoff = 0.0
        except Exception as e:
            # 失敗を握り潰さない (本番で無音障害にならないよう、間引いて表示する)
            # 429等の障害時に0.2秒間隔で叩き続けないよう指数バックオフ (上限60秒)
            fail_backoff = min(60.0, fail_backoff * 2 if fail_backoff else 2.0)
            if time.time() - last_log > 20:
                print(f"[push] 送信失敗: {e} (config.json の relay_token を確認してください)")
                last_log = time.time()
            time.sleep(fail_backoff)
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


def switch_dj():
    """B2Bの現在のDJを dj_name <-> dj2_name で切り替える。(現在のDJ, 切り替えたか)

    current_dj は config.json に保存するので、再起動しても交代状態が残る。
    dj2_name 未設定なら何もしない。
    """
    ident = identity_fields()
    dj2 = (CFG.get("dj2_name") or "").strip()
    if not dj2:
        return ident["current_dj"], False
    new = dj2 if ident["current_dj"] != dj2 else ident["dj_name"]
    try:
        _save_config({"current_dj": new})
    except Exception as e:
        print(f"[setup] current_dj 保存失敗: {e}", file=sys.stderr)
        CFG["current_dj"] = new
    with state_lock:
        state.update(identity_fields())
    print(f"[setup] 現在のDJを '{new}' に切り替えました")
    return new, True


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
    for name in ("dj_name", "dj2_name"):
        raw = one(name)
        if raw is not None:
            val = raw.strip()
            if len(val) > 32:
                return False, "DJ名は32文字までです"
            updates[name] = val
    raw_offset = one("display_offset_ms")
    if raw_offset:
        try:
            oval = float(raw_offset)
        except ValueError:
            return False, "表示遅延オフセットは数値で入力してください"
        updates["display_offset_ms"] = min(500.0, max(-500.0, oval))
    raw_layout = one("deck_layout")
    if raw_layout is not None:
        if raw_layout not in ("auto", "2", "4"):
            return False, "デッキ構成は auto / 2 / 4 のいずれかです"
        updates["deck_layout"] = raw_layout
    room = one("room")
    if room is not None and room.strip() and not ROOM_NAME_RE.match(room.strip()):
        return False, "部屋名に使えるのは半角英数字と - _ だけです（32文字まで）"
    # DJ名を変えたら current_dj が宙に浮かないよう整合させる
    new_dj = updates.get("dj_name", (CFG.get("dj_name") or "").strip())
    new_dj2 = updates.get("dj2_name", (CFG.get("dj2_name") or "").strip())
    new_room = room.strip() if room is not None else current_room()
    display = new_dj or new_room or "main"
    cur = (CFG.get("current_dj") or "").strip()
    if not cur or cur not in (display, new_dj2):
        updates["current_dj"] = display
    _save_config(updates)
    if "fast_fetch" in updates:
        # 切り替えたら次の取得で再プローブし、常駐プロセスも作り直す
        _ax_ok["checked"] = False
        _ax_daemon_stop()
    if room is not None:
        set_room(room)
    with state_lock:
        state.update(identity_fields())
    return True, "設定を保存しました"


# ---------- 表示Test (シミュレーション送信) ----------
# DJしなくても表示確認できるよう、疑似トラックデータをテスト部屋へ push する。
# 本番部屋には触らない。停止時にテスト部屋を中継側から削除する。

_TEST_TRACKS = [
    {"title": "Test Anthem (Extended Mix)", "artist": "Na0 Test",
     "album": "NOW PLAYING Test", "work": "表示テスト", "bpm": 128.0,
     "key": "8A", "duration_sec": 214.0},
    {"title": "Crystal Skyline", "artist": "DJ Sample",
     "album": "Preview Pack", "work": "表示テスト", "bpm": 126.0,
     "key": "9A", "duration_sec": 187.0},
    {"title": "Midnight Bootleg (Test Edit)", "artist": "VJ Check",
     "album": "Preview Pack", "work": "表示テスト", "bpm": 150.0,
     "key": "5A", "duration_sec": 165.0},
    {"title": "Last Train Home", "artist": "Na0 Test",
     "album": "NOW PLAYING Test", "work": "表示テスト", "bpm": 122.0,
     "key": "10A", "duration_sec": 243.0},
]

_test_lock = threading.Lock()
_test = {
    "running": False, "started_at": None, "deck_count": 2,
    "on_air": 1, "cross": 18, "dj_idx": 0,
    "playing": {1: True, 2: False, 3: False, 4: False},
    "pos": {1: 32.0, 2: 0.0, 3: 0.0, 4: 0.0},
    "track": {1: 0, 2: 1, 3: 2, 4: 3},
    "ch": {1: 120, 2: 120, 3: 110, 4: 110},
    "last_push": None, "last_error": None,
}
_TEST_MAX_SECONDS = 30 * 60


def test_room():
    base = current_room() or "np"
    return (base[:27] + "-test") if len(base) > 27 else base + "-test"


def _test_wave(seed):
    """決定的な疑似波形 (単色 0..31 とカラー [h,R,G,B]) を作る。"""
    import math as _math
    mono, color = [], []
    for i in range(360):
        x = i / 360.0
        env = 0.35 + 0.65 * abs(_math.sin(x * _math.pi * (2 + seed)))
        v = env * (0.55 + 0.45 * abs(_math.sin(i * 0.37 + seed * 1.7)))
        if i % 45 < 2:
            v *= 0.25  # ブレイクっぽい谷
        h = max(1, min(31, int(round(v * 31))))
        mono.append(h)
        # 低音=青 / 中音=緑 / 高音=橙 のグラデーション
        r = int(40 + 215 * x)
        g = int(200 - 90 * abs(x - 0.5) * 2)
        b = int(255 - 200 * x)
        color.append([h, r, g, b])
    return mono, color


def _test_names():
    ident = identity_fields()
    name1 = ident["dj_name"]
    name2 = (CFG.get("dj2_name") or "").strip() or "DJ2"
    return name1, name2


def _test_payload():
    now = time.time()
    with _test_lock:
        t = {k: (dict(v) if isinstance(v, dict) else v)
             for k, v in _test.items()}
    decks = {}
    for d in range(1, t["deck_count"] + 1):
        tr = _TEST_TRACKS[t["track"][d] % len(_TEST_TRACKS)]
        dur = tr["duration_sec"]
        pos = min(t["pos"][d], dur)
        mono, color = _test_wave(t["track"][d])
        decks[str(d)] = {
            "title": tr["title"], "artist": tr["artist"],
            "album": tr["album"], "work": tr["work"],
            "bpm": tr["bpm"], "db_bpm": tr["bpm"], "key": tr["key"],
            "duration_sec": dur, "position_sec": round(pos, 1),
            "position_refined_sec": round(pos, 3), "pos_rate": 1.0,
            "pos_at": now, "remaining_sec": round(dur - pos, 1),
            "progress": round(pos / dur, 4) if dur else None,
            "playing": bool(t["playing"][d]),
            "waveform": mono, "wave_color": color,
            "grid": {"bpm": tr["bpm"], "first_beat": 0.0},
            "cues": [
                {"t": 0.0, "k": "hot", "n": 1, "c": "#34d399"},
                {"t": round(dur * 0.25, 1), "k": "hot", "n": 2, "c": "#f59e0b"},
                {"t": round(dur * 0.5, 1), "k": "hot", "n": 3, "c": "#ef4444"},
                {"t": round(dur * 0.75, 1), "k": "cue"},
            ],
            "artwork": None, "comment": "表示テスト用ダミーデータ",
        }
    oa = t["on_air"]
    others = [d for d in range(1, t["deck_count"] + 1) if d != oa]
    nxt = None
    if others:
        nd = others[0]
        ntr = _TEST_TRACKS[t["track"][nd] % len(_TEST_TRACKS)]
        nxt = {"deck": nd, "title": ntr["title"], "artist": ntr["artist"],
               "bpm": ntr["bpm"], "duration_sec": ntr["duration_sec"],
               "work": ntr["work"], "album": ntr["album"], "artwork": None}
    name1, name2 = _test_names()
    faders = {"cross": t["cross"]}
    for d in range(1, t["deck_count"] + 1):
        faders[f"ch{d}"] = t["ch"][d]
    phase, in_bar = beat_phase_of(decks[str(oa)]["position_refined_sec"],
                                  decks[str(oa)]["grid"])
    decks[str(oa)]["beat_phase"] = phase
    decks[str(oa)]["beat_in_bar"] = in_bar
    return {
        "status": "ok", "updated_at": now, "decks": decks,
        "on_air": oa, "next": nxt, "faders": faders,
        "midi_connected": True, "test_mode": True,
        "source_id": name1, "dj_name": name1,
        "current_dj": (name1, name2)[t["dj_idx"] % 2],
        "vs_names": [name1, name2],
    }


def _relay_base():
    base = CFG.get("relay_url") or ""
    if base.endswith("/push"):
        base = base[:-len("/push")]
    return base.rstrip("/")


def _test_push_once():
    base_url = CFG.get("relay_url") or ""
    if not base_url:
        with _test_lock:
            _test["last_error"] = "中継URL未設定（ローカルプレビューのみ）"
        return False
    payload = json.dumps(_test_payload(), ensure_ascii=False).encode("utf-8")
    url = base_url + ("&" if "?" in base_url else "?") + \
        "room=" + urllib.parse.quote(test_room())
    req = urllib.request.Request(
        url, data=payload, method="POST",
        headers={"Content-Type": "application/json",
                 "X-Token": CFG.get("relay_token", ""),
                 "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                               "AppleWebKit/537.36 (KHTML, like Gecko) "
                               "Chrome/126.0 Safari/537.36"})
    urllib.request.urlopen(req, timeout=5).read()
    with _test_lock:
        _test["last_push"] = time.time()
        _test["last_error"] = None
    return True


def _test_clear_room():
    base = _relay_base()
    if not base:
        return
    url = base + "/admin/clear-rooms?room=" + urllib.parse.quote(test_room())
    req = urllib.request.Request(
        url, data=b"", method="POST",
        headers={"X-Token": CFG.get("relay_token", ""),
                 "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                               "AppleWebKit/537.36 (KHTML, like Gecko) "
                               "Chrome/126.0 Safari/537.36"})
    try:
        urllib.request.urlopen(req, timeout=5).read()
    except Exception as e:
        print(f"[test] テスト部屋の削除失敗: {e}", file=sys.stderr)


def _test_loop():
    last = time.time()
    while True:
        time.sleep(1.0)  # pushは1秒間隔で十分 (リクエスト節約)
        now = time.time()
        with _test_lock:
            if not _test["running"]:
                return
            if now - (_test["started_at"] or now) > _TEST_MAX_SECONDS:
                _test["running"] = False
                expired = True
            else:
                expired = False
                dt = now - last
                for d in range(1, _test["deck_count"] + 1):
                    if _test["playing"][d]:
                        dur = _TEST_TRACKS[_test["track"][d] %
                                           len(_TEST_TRACKS)]["duration_sec"]
                        _test["pos"][d] += dt
                        if _test["pos"][d] >= dur:
                            _test["pos"][d] = 0.0  # ループ再生
        last = now
        if expired:
            print("[test] 表示Testを自動停止しました（30分経過）")
            _test_clear_room()
            return
        try:
            _test_push_once()
        except Exception as e:
            with _test_lock:
                _test["last_error"] = str(e)


def test_action(params):
    """表示Testタブの操作。(成否, メッセージ) を返す。"""
    action = str(params.get("action") or "")
    with _test_lock:
        if action == "start":
            if not _test["running"]:
                _test["running"] = True
                _test["started_at"] = time.time()
                threading.Thread(target=_test_loop, daemon=True).start()
            msg = f"表示Test開始（部屋: {test_room()}）"
        elif action == "stop":
            _test["running"] = False
            msg = "表示Test停止（テスト部屋を削除します）"
        elif action == "playpause":
            d = _test["on_air"]
            _test["playing"][d] = not _test["playing"][d]
            msg = f"Deck{d} {'再生' if _test['playing'][d] else '一時停止'}"
        elif action == "deck_play":
            d = int(params.get("deck") or 1)
            if 1 <= d <= 4:
                _test["playing"][d] = not _test["playing"][d]
                if d > _test["deck_count"]:
                    _test["deck_count"] = d
            msg = f"Deck{d} 再生切替"
        elif action == "track_next":
            d = _test["on_air"]
            _test["track"][d] = (_test["track"][d] + 1) % len(_TEST_TRACKS)
            _test["pos"][d] = 0.0
            _test["playing"][d] = True
            msg = "曲を変更しました"
        elif action == "dj_switch":
            _test["dj_idx"] = (_test["dj_idx"] + 1) % 2
            msg = "B2B DJを切り替えました"
        elif action == "deck_count":
            n = int(params.get("count") or 2)
            _test["deck_count"] = 4 if n == 4 else 2
            if _test["on_air"] > _test["deck_count"]:
                _test["on_air"] = 1
            msg = f"{_test['deck_count']}Deck表示"
        elif action == "on_air":
            d = int(params.get("deck") or 1)
            if 1 <= d <= _test["deck_count"]:
                _test["on_air"] = d
                _test["playing"][d] = True
                _test["cross"] = 18 if d in (1, 3) else 109
            msg = f"ON AIR: Deck{d}"
        elif action == "cross":
            _test["cross"] = max(0, min(127, int(params.get("value") or 64)))
            msg = "クロスフェーダー"
        elif action == "seek":
            d = _test["on_air"]
            dur = _TEST_TRACKS[_test["track"][d] % len(_TEST_TRACKS)]["duration_sec"]
            frac = max(0.0, min(1.0, float(params.get("frac") or 0)))
            _test["pos"][d] = dur * frac
            msg = "再生位置を移動しました"
        else:
            return False, "不明な操作です"
        running = _test["running"]
    if action == "stop":
        _test_clear_room()
    elif running:
        try:
            _test_push_once()
        except Exception as e:
            with _test_lock:
                _test["last_error"] = str(e)
    return True, msg


def test_status():
    with _test_lock:
        st = {k: _test[k] for k in ("running", "deck_count", "on_air",
                                    "cross", "dj_idx", "last_push",
                                    "last_error")}
        st["playing"] = dict(_test["playing"])
    st["room"] = test_room()
    base = _relay_base()
    room_q = "?room=" + urllib.parse.quote(test_room())
    if base:
        st["urls"] = {
            "overlay": base + "/" + room_q,
            "beatlink": base + "/" + room_q + "&style=beatlink",
            "transparent": base + "/" + room_q + "&transparent=1",
            "yt": base + "/yt" + room_q,
        }
    else:
        port = int(CFG.get("port", 8765))
        st["urls"] = {
            "overlay": f"http://localhost:{port}/" + room_q,
            "beatlink": f"http://localhost:{port}/" + room_q + "&style=beatlink",
            "transparent": f"http://localhost:{port}/" + room_q + "&transparent=1",
            "yt": f"http://localhost:{port}/yt" + room_q,
        }
    name1, name2 = _test_names()
    st["current_dj"] = (name1, name2)[st["dj_idx"] % 2]
    return st


def _test_panel_html():
    st = test_status()
    u = st["urls"]
    return f"""
  <div id="tab-test" style="display:none">
  <h2>表示Test</h2>
  <p>DJしなくても表示を確認できるテスト送信です。疑似トラックデータを
     テスト部屋 <b>{html.escape(st['room'])}</b> へ送ります（本番部屋には影響しません）。
     停止するとテスト部屋は削除されます。30分で自動停止します。</p>
  <p id="test-status" class="msg"></p>
  <div class="test-btns">
    <button type="button" onclick="testAct('start')">▶ テスト開始</button>
    <button type="button" onclick="testAct('stop')">■ 停止</button>
    <button type="button" onclick="testAct('playpause')">再生 / 一時停止</button>
    <button type="button" onclick="testAct('track_next')">曲変更</button>
    <button type="button" onclick="testAct('dj_switch')">B2B DJ切替</button>
  </div>
  <div class="test-btns">
    <button type="button" onclick="testAct('deck_count',{{count:2}})">2Deck</button>
    <button type="button" onclick="testAct('deck_count',{{count:4}})">4Deck</button>
    <button type="button" onclick="testAct('on_air',{{deck:1}})">ON AIR Deck1</button>
    <button type="button" onclick="testAct('on_air',{{deck:2}})">ON AIR Deck2</button>
    <button type="button" onclick="testAct('on_air',{{deck:3}})">ON AIR Deck3</button>
    <button type="button" onclick="testAct('on_air',{{deck:4}})">ON AIR Deck4</button>
  </div>
  <div class="test-btns">
    <button type="button" onclick="testAct('deck_play',{{deck:1}})">Deck1 再生切替</button>
    <button type="button" onclick="testAct('deck_play',{{deck:2}})">Deck2 再生切替</button>
    <button type="button" onclick="testAct('deck_play',{{deck:3}})">Deck3 再生切替</button>
    <button type="button" onclick="testAct('deck_play',{{deck:4}})">Deck4 再生切替</button>
  </div>
  <label>クロスフェーダー</label>
  <input type="range" min="0" max="127" value="18" style="width:100%"
         oninput="testAct('cross',{{value:this.value}})">
  <label>再生位置（ON AIRデッキ）</label>
  <input type="range" min="0" max="100" value="15" style="width:100%"
         onchange="testAct('seek',{{frac:this.value/100}})">
  <h2>プレビュー</h2>
  <p class="note">テスト開始後に表示されます。各リンクは別タブでも開けます。</p>
  <p>通常表示 <a href="{html.escape(u['overlay'])}" target="_blank" rel="noopener">別タブで開く</a></p>
  <iframe class="test-frame" data-src="{html.escape(u['overlay'])}" title="通常表示"></iframe>
  <p>Beat Link Trigger風 <a href="{html.escape(u['beatlink'])}" target="_blank" rel="noopener">別タブで開く</a></p>
  <iframe class="test-frame" data-src="{html.escape(u['beatlink'])}" title="beatlink表示"></iframe>
  <p>OBS透明 <a href="{html.escape(u['transparent'])}" target="_blank" rel="noopener">別タブで開く</a></p>
  <div class="checker"><iframe class="test-frame" data-src="{html.escape(u['transparent'])}" title="OBS透明表示"></iframe></div>
  <p>YouTube自動MV <a href="{html.escape(u['yt'])}" target="_blank" rel="noopener">別タブで開く</a></p>
  <iframe class="test-frame" data-src="{html.escape(u['yt'])}" title="YouTube自動MV"></iframe>
  </div>
"""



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
  input[type=text], input[type=password], input[type=number], select {
          width:100%; box-sizing:border-box; font-size:15px; padding:10px 12px;
          border-radius:10px; border:1px solid rgba(255,255,255,.3);
          background:rgba(0,0,0,.35); color:#fff; margin:4px 0 12px; }
  .chk { display:block; margin:6px 0; font-size:14px; color:#fff; }
  .chk input { transform:scale(1.25); margin-right:8px; }
  .note { font-size:11.5px; color:rgba(255,255,255,.5); }
  button { font:inherit; font-weight:700; font-size:15px; cursor:pointer;
          color:#0b0b12; background:linear-gradient(90deg,#ffb86b,#ff8c42);
          border:none; border-radius:999px; padding:12px 22px; width:100%; margin-top:18px; }
  button.switch { font-size:20px; padding:20px 22px; margin-top:22px;
          background:linear-gradient(90deg,#8fd3ff,#ffb86b); }
  .url { word-break:break-all; background:rgba(0,0,0,.35); border-radius:10px;
         padding:11px 12px; font-size:13.5px; margin-top:8px; }
  a { color:#8fd3ff; }
  .tabs { display:flex; gap:8px; margin:14px 0 4px; }
  .tabs button { width:auto; margin:0; padding:9px 20px; font-size:14px;
          background:rgba(255,255,255,.12); color:#fff; }
  .tabs button.active { background:linear-gradient(90deg,#ffb86b,#ff8c42); color:#0b0b12; }
  body.testmode .card { max-width:960px; }
  .test-btns { display:flex; flex-wrap:wrap; gap:8px; margin:10px 0; }
  .test-btns button { width:auto; margin:0; padding:10px 16px; font-size:13.5px; }
  .test-frame { width:100%; height:380px; border:1px solid rgba(255,255,255,.2);
          border-radius:12px; background:#05070a; }
  .checker { background:repeating-conic-gradient(#3a3f4a 0% 25%, #22262f 0% 50%) 0 0/24px 24px;
          border-radius:12px; }
  .checker .test-frame { background:transparent; }
</style></head><body>
<div class="card">
  <h1>NOW PLAYING 設定</h1>
  __MSG__
  <div class="tabs">
    <button type="button" id="tabbtn-settings" class="active" onclick="showTab('settings')">設定</button>
    <button type="button" id="tabbtn-test" onclick="showTab('test')">表示Test</button>
  </div>
  <div id="tab-settings">
  <h2>状態</h2>
  <table>
    <tr><td class="k">バージョン</td><td>__VERSION__</td></tr>
    <tr><td class="k">更新</td><td>__UPDATE__</td></tr>
    <tr><td class="k">動作状態</td><td>__STATUS__</td></tr>
    <tr><td class="k">高速読み取り (axfetch)</td><td>__AX__</td></tr>
    <tr><td class="k">MIDI</td><td>__MIDI__</td></tr>
    <tr><td class="k">オンエア中</td><td>__ONAIR__</td></tr>
    <tr><td class="k">現在のDJ</td><td>__CURRENT_DJ__</td></tr>
    <tr><td class="k">オンライン中継</td><td>__RELAY__</td></tr>
  </table>
  <p style="margin-top:14px;">VJ・PAに渡す表示URL（この部屋専用）:</p>
  <div class="url"><a href="__URL__">__URL__</a></div>
  <p class="note">表示ページの「AUTO」にしておくと、再生中のDJの部屋へ自動で切り替わります。</p>

  <form method="post" action="/switch-dj">
  <button type="submit" class="switch">DJ切替（現在: __CURRENT_DJ__）</button>
  </form>
  <p class="note">B2Bで交代したらこのボタンを押してください。ブックマークやホットキー用に
     <b>/switch-dj</b> を開くだけでも切り替わります（このMacの中だけの操作です）。</p>

  <form method="post" action="/setup">
  <h2>部屋名とDJ名（F2F / B2B）</h2>
  <p>部屋名を入れると、その名前の部屋が自動で立ちます（事前登録は不要です）。
     部屋名に使えるのは半角英数字と <b>-</b> <b>_</b> だけ、32文字までです。</p>
  <label>部屋名（room）</label>
  <input type="text" name="room" value="__ROOM__" placeholder="例: nao" autocomplete="off">
  <label>DJ名（表示名。空欄なら部屋名を表示します）</label>
  <input type="text" name="dj_name" value="__DJ_NAME__" placeholder="例: Na0" autocomplete="off">
  <label>B2B相手のDJ名（1台のMacを2人で交代するときだけ）</label>
  <input type="text" name="dj2_name" value="__DJ2_NAME__" placeholder="例: Cue" autocomplete="off">
  <p class="note"><b>F2F</b>（2台のMacで対戦）の場合は、両方のMacで<b>同じ部屋名</b>にして、
     <b>DJ名だけを別々</b>にしてください。表示側で2人分が並びます。<br>
     <b>B2B</b>（1台を2人で交代）の場合は、B2B相手のDJ名を入れて、交代のたびに
     上の「DJ切替」ボタンを押してください。</p>
  <label>デッキ構成</label>
  <select name="deck_layout">
    <option value="auto"__SEL_AUTO__>自動判定（2Deck / 4Deck）</option>
    <option value="2"__SEL_2__>2Deck固定</option>
    <option value="4"__SEL_4__>4Deck固定（実機未検証）</option>
  </select>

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
  <label>表示遅延オフセット（ms）</label>
  <input type="number" name="display_offset_ms" value="__OFFSET_MS__" step="5" min="-500" max="500">
  <p class="note">再生位置の精密化に足す補正量です。表示の波形・位置が実際の音より
     遅れて見えたら増やし、進みすぎていたら減らしてください（既定 40ms）。</p>

  <h2>その他</h2>
  <label>MIDIの機種名の目印</label>
  <input type="text" name="midi_port_hint" value="__MIDI_HINT__" autocomplete="off">
  <label>ローカルサーバーのポート <span class="note">※再起動で反映</span></label>
  <input type="number" name="port" value="__PORT__" min="1024" max="65535">
  <button type="submit">設定を保存する</button>
  </form>
  </div>
  __TEST_PANEL__
</div>
<script>
function showTab(name) {
  document.getElementById('tab-settings').style.display = name === 'settings' ? '' : 'none';
  document.getElementById('tab-test').style.display = name === 'test' ? '' : 'none';
  document.getElementById('tabbtn-settings').classList.toggle('active', name === 'settings');
  document.getElementById('tabbtn-test').classList.toggle('active', name === 'test');
  document.body.classList.toggle('testmode', name === 'test');
  if (name === 'test') {
    document.querySelectorAll('.test-frame').forEach(function(f) {
      if (!f.src) f.src = f.dataset.src;
    });
    testRefresh();
  }
}
async function testAct(action, extra) {
  const body = Object.assign({action: action}, extra || {});
  try {
    const r = await fetch('/test/action', {method: 'POST',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    const j = await r.json();
    document.getElementById('test-status').textContent = j.msg || '';
  } catch (e) {
    document.getElementById('test-status').textContent = '送信失敗: ' + e;
  }
  testRefresh();
}
async function testRefresh() {
  try {
    const r = await fetch('/test/status');
    const j = await r.json();
    const el = document.getElementById('test-status');
    if (el && !el.dataset.keep) {
      el.textContent = j.running
        ? ('送信中: 部屋 ' + j.room + ' / ' + j.deck_count + 'Deck / ON AIR Deck'
           + j.on_air + ' / DJ ' + j.current_dj
           + (j.last_error ? ' / ' + j.last_error : ''))
        : '停止中（「テスト開始」で送信を始めます）';
    }
  } catch (e) {}
}
if (location.hash === '#test') showTab('test');
</script>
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
    if oa in (1, 2, 3, 4) and cur.get("title"):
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
    page = page.replace("__OFFSET_MS__",
                        html.escape(str(CFG.get("display_offset_ms", 40))))
    page = page.replace("__URL__", html.escape(display_url()))
    page = page.replace("__ROOM__", html.escape(current_room()))
    page = page.replace("__CURRENT_DJ__", html.escape(identity_fields()["current_dj"]))
    page = page.replace("__DJ_NAME__", html.escape(str(CFG.get("dj_name") or "")))
    page = page.replace("__DJ2_NAME__", html.escape(str(CFG.get("dj2_name") or "")))
    _layout = str(CFG.get("deck_layout") or "auto")
    page = page.replace("__SEL_AUTO__", " selected" if _layout == "auto" else "")
    page = page.replace("__SEL_2__", " selected" if _layout == "2" else "")
    page = page.replace("__SEL_4__", " selected" if _layout == "4" else "")
    page = page.replace("__RELAY_URL__", html.escape(relay_url))
    page = page.replace("__PUSH_SEC__", str(CFG.get("push_seconds", 1.0)))
    page = page.replace("__POLL_SEC__", str(CFG.get("poll_seconds", 1.0)))
    page = page.replace("__CK_FAST__", ck("fast_fetch"))
    page = page.replace("__CK_DB__", ck("db_metadata"))
    page = page.replace("__CK_ITUNES__", ck("itunes_lookup"))
    page = page.replace("__CK_YT__", ck("youtube_lookup"))
    page = page.replace("__MIDI_HINT__", html.escape(str(CFG.get("midi_port_hint", ""))))
    page = page.replace("__PORT__", str(CFG.get("port", 8765)))
    page = page.replace("__TEST_PANEL__", _test_panel_html())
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
        if self.path.startswith("/health"):
            self._send(200, json.dumps(
                {"app": "rekordbox-nowplaying", "version": VERSION,
                 "pid": os.getpid(), "started_at": _STARTED_AT}),
                "application/json; charset=utf-8")
        elif self.path.startswith("/switch-dj"):
            cur, switched = switch_dj()
            msg = (f"現在のDJを {cur} に切り替えました" if switched
                   else "B2B相手のDJ名が未設定のため切り替えできません")
            self._send(200, settings_page(msg), "text/html; charset=utf-8")
        elif self.path.startswith("/setup") or self.path.startswith("/settings"):
            self._send(200, settings_page(), "text/html; charset=utf-8")
        elif self.path.startswith("/test/status"):
            self._send(200, json.dumps(test_status(), ensure_ascii=False),
                       "application/json; charset=utf-8")
        elif self.path.startswith("/api"):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if (q.get("room") or [""])[0] == test_room():
                payload = json.dumps(_test_payload(), ensure_ascii=False)
            else:
                with state_lock:
                    payload = json.dumps(state, ensure_ascii=False)
            self._send(200, payload, "application/json; charset=utf-8")
        elif self.path.startswith("/yt"):
            try:
                with open(os.path.join(BASE, "yt.html"), encoding="utf-8") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            except FileNotFoundError:
                self._send(404, "yt.html not found", "text/plain; charset=utf-8")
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
        if self.path.startswith("/test/action"):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            raw = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            try:
                params = json.loads(raw)
            except Exception:
                params = {}
            ok, msg = test_action(params)
            self._send(200 if ok else 400,
                       json.dumps({"ok": ok, "msg": msg,
                                   "status": test_status()},
                                  ensure_ascii=False),
                       "application/json; charset=utf-8")
        elif self.path.startswith("/switch-dj"):
            cur, switched = switch_dj()
            msg = (f"現在のDJを {cur} に切り替えました" if switched
                   else "B2B相手のDJ名が未設定のため切り替えできません")
            self._send(200, settings_page(msg), "text/html; charset=utf-8")
        elif self.path.startswith("/check-update"):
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



# ---------------------------------------------------------------------------
# 起動の確実化 (v1.5.2)
# - アイコンクリックで二重起動した場合は、既存が正常なら設定ページを
#   ブラウザで開いて自分は終了する (単一起動)。
# - ポートを掴んだまま応答しない旧プロセス (ハング/ゾンビ) は自動で
#   kill してから起動し直す。「キルしてから起動」を内蔵した形。
# - アプリ版では NSApplication の再オープンイベント (Dock/アイコン再クリック)
#   を受けて設定ページを開く。macOS が二重起動させない場合でも効く。
# - NP_FORCE_RESTART=1 で起動すると、正常な既存プロセスも kill して入れ替える。
# ---------------------------------------------------------------------------
_STARTED_AT = time.time()
_PID_PATH = os.path.join(DATA, "nowplaying.pid")


def _probe_existing(port):
    """既存サーバーが NOW PLAYING として正常応答するか確認する。

    戻り値: dict (正常) / None (応答なし・別物)。旧バージョンには
    /health が無いので /api の形でも判定する。"""
    for path in ("/health", "/api"):
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}",
                headers={"User-Agent": "RekordboxNowPlaying-Probe"})
            with urllib.request.urlopen(req, timeout=1.5) as r:
                body = json.loads(r.read().decode("utf-8", "replace"))
        except Exception:
            continue
        if isinstance(body, dict) and (
                body.get("app") == "rekordbox-nowplaying"
                or ("decks" in body and "on_air" in body)):
            return body
    return None


def _our_pids(port):
    """ポートを掴んでいる / PIDファイルに残る自プロセスの PID 一覧。

    他人のプロセスは絶対に殺さないよう、コマンドラインに
    nowplaying.py か RekordboxNowPlaying を含むものだけを対象にする。"""
    pids = set()
    try:
        out = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
            capture_output=True, text=True, timeout=5).stdout
        pids.update(int(x) for x in out.split() if x.strip().isdigit())
    except Exception:
        pass
    try:
        with open(_PID_PATH, encoding="utf-8") as f:
            pids.add(int(f.read().strip()))
    except Exception:
        pass
    ours = []
    for pid in pids:
        if pid == os.getpid() or pid <= 1:
            continue
        try:
            cmd = subprocess.run(["ps", "-p", str(pid), "-o", "command="],
                                 capture_output=True, text=True,
                                 timeout=5).stdout
        except Exception:
            continue
        if "nowplaying.py" in cmd or "RekordboxNowPlaying" in cmd:
            ours.append(pid)
    return ours


def _kill_stale(port):
    """応答しない旧 NOW PLAYING プロセスを終了させる。kill した PID を返す。"""
    killed = []
    for pid in _our_pids(port):
        for sig, wait in ((signal.SIGTERM, 3.0), (signal.SIGKILL, 2.0)):
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                break
            except PermissionError:
                break
            deadline = time.time() + wait
            while time.time() < deadline:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.1)
            else:
                continue
            break
        killed.append(pid)
    return killed


def _bind_server(port):
    """HTTPサーバーを bind する。既存が正常なら None を返す (単一起動)。

    ポート使用中だが応答しない場合は旧プロセスを kill して再試行する。"""
    force = os.environ.get("NP_FORCE_RESTART") == "1"
    for attempt in range(6):
        try:
            return ThreadingHTTPServer(("127.0.0.1", port), Handler)
        except OSError as e:
            if e.errno != errno.EADDRINUSE:
                raise
        existing = _probe_existing(port)
        if existing and not force:
            print(f"既に起動しています (v{existing.get('version', '?')})。"
                  "設定ページを開きます。")
            webbrowser.open(f"http://localhost:{port}/setup")
            return None
        killed = _kill_stale(port)
        if killed:
            print(f"応答しない旧プロセスを終了しました: {killed}")
        elif existing and force:
            print("[warn] 既存プロセスを終了できませんでした", file=sys.stderr)
            return None
        time.sleep(0.5)
    print(f"[error] ポート {port} が解放されません。"
          "ターミナルで次を実行してください: pkill -f nowplaying.py",
          file=sys.stderr)
    return None


def _write_pid_file():
    try:
        with open(_PID_PATH, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))

        def _cleanup():
            try:
                with open(_PID_PATH, encoding="utf-8") as f:
                    if int(f.read().strip()) == os.getpid():
                        os.remove(_PID_PATH)
            except Exception:
                pass
        atexit.register(_cleanup)
    except Exception:
        pass


def _serve(srv, port):
    """サーバーを回す。アプリ版では再オープンイベントも受ける。"""
    in_bundle = ".app/Contents/" in os.path.abspath(sys.executable) \
        or bool(os.environ.get("NP_HOME"))
    if in_bundle and sys.platform == "darwin":
        try:
            import AppKit

            class _ReopenDelegate(AppKit.NSObject):
                def applicationShouldHandleReopen_hasVisibleWindows_(
                        self, app, flag):
                    webbrowser.open(f"http://localhost:{port}/setup")
                    return True

            threading.Thread(target=srv.serve_forever, daemon=True).start()
            app = AppKit.NSApplication.sharedApplication()
            delegate = _ReopenDelegate.alloc().init()
            app.setDelegate_(delegate)
            # Dock に起動中表示を出し、再クリックで reopen を受ける
            app.setActivationPolicy_(
                AppKit.NSApplicationActivationPolicyRegular)
            app.run()
            return
        except Exception as e:
            print(f"[warn] 再オープン処理を有効化できません: {e}",
                  file=sys.stderr)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


def _install_app_icon():
    """同梱の AppIcon.icns (DayDreamALiCEロゴ) をバンドルへ反映する。
    差分更新は app/ 配下しか届かないため、起動時に Resources へ複写する。"""
    try:
        src = os.path.join(BASE, "AppIcon.icns")
        if not os.path.isfile(src):
            return
        contents = os.path.dirname(os.path.dirname(BASE))
        bundle = os.path.dirname(contents)
        if not bundle.endswith(".app"):
            return
        dst = os.path.join(contents, "Resources", "AppIcon.icns")
        with open(src, "rb") as f:
            data = f.read()
        if os.path.isfile(dst):
            with open(dst, "rb") as f:
                if f.read() == data:
                    return
        with open(dst, "wb") as f:
            f.write(data)
        os.utime(bundle, None)  # Finder/Dock にアイコン再読込を促す
        print("[icon] AppIcon.icns を DayDreamALiCE ロゴに更新しました")
    except Exception as e:
        print(f"[warn] アイコン更新失敗: {e}", file=sys.stderr)


def main():
    _install_app_icon()
    port = int(CFG["port"])
    srv = _bind_server(port)
    if srv is None:
        return  # 既存が正常 (設定ページ表示済み) か、起動不能
    _write_pid_file()
    def _on_sigterm(signum, frame):
        try:
            os.remove(_PID_PATH)
        except Exception:
            pass
        os._exit(0)
    try:
        signal.signal(signal.SIGTERM, _on_sigterm)
    except Exception:
        pass
    threading.Thread(target=poll_loop, daemon=True).start()
    threading.Thread(target=ticker_loop, daemon=True).start()
    threading.Thread(target=midi_loop, daemon=True).start()
    threading.Thread(target=enrich_loop, daemon=True).start()
    threading.Thread(target=push_loop, daemon=True).start()
    threading.Thread(target=lambda: (time.sleep(5), _update_check_bg()),
                     daemon=True).start()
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
    _serve(srv, port)


if __name__ == "__main__":
    main()
