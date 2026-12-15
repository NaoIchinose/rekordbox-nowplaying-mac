#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ハイブリッド補完モジュール (NOW PLAYING ツール用)

Rekordbox の master.db (SQLCipher) と ANLZ 解析ファイルから、
画面読みで得た曲名・アーティストをキーに以下を引く:
- アルバム名 / 正確な長さ / キー (DB上の値)
- 波形データ (ANLZ の PWV4 カラープレビュー優先、無ければ PWV2/PWV3)
- カラー波形 (ANLZ の PWV5 詳細。無ければ PWV4 の色) とビートグリッド (PQTZ)
- キュー位置 (ホットキュー・メモリーキューの InMsec)
- ジャケット画像 (share/artwork 内の実ファイル。大きければ sips で縮小)

前提: pyrekordbox (pip install pyrekordbox)。sqlcipher3 は wheel 同梱。
前提が無い / DB が開けない場合は available=False になり、
呼び出し側 (nowplaying.py) は従来動作 (画面読み + iTunes補完) を続ける。

安全策:
- master.db は Rekordbox が使用中のため、必ず一時コピー (-wal/-shm 含む) を開く。
  本体ファイルには一切書き込まない。
- 索引の再構築はバックグラウンドスレッドで行い、再生中の取得ループを止めない。
"""
import base64
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

WAVE_POINTS = 360          # 表示ページへ送る波形の点数
ARTWORK_MAX_BYTES = 45000  # これを超えるジャケットは送らない (iTunes補完に任せる)
INDEX_REFRESH_SEC = 1800   # 索引の再構築間隔
RETRY_SEC = 120            # 構築失敗時の再試行間隔


def _norm(s):
    return re.sub(r"\s+", "", (s or "")).lower()


class DbMeta:
    def __init__(self):
        self.available = False
        self._index = {}       # (norm_title, norm_artist) -> summary
        self._by_title = {}    # norm_title -> [summary, ...]
        self._cues = {}        # content_id -> [(msec, kind), ...]
        self._payload_cache = {}  # content_id -> payload dict
        self._lock = threading.Lock()
        self._built_at = 0.0
        self._last_try = 0.0
        self._building = False
        self._db_dir = None

    # ---------- 起動・索引構築 ----------

    def start(self):
        self._maybe_build()

    def _maybe_build(self):
        now = time.time()
        with self._lock:
            if self._building:
                return
            if self.available and now - self._built_at < INDEX_REFRESH_SEC:
                return
            if not self.available and now - self._last_try < RETRY_SEC:
                return
            self._building = True
            self._last_try = now
        threading.Thread(target=self._build_guarded, daemon=True).start()

    def _build_guarded(self):
        try:
            self._build()
        except Exception as e:
            print(f"[dbmeta] master.db を開けませんでした (従来動作を継続): {e}",
                  file=sys.stderr)
            with self._lock:
                self._building = False

    def _build(self):
        try:
            from pyrekordbox import MasterDatabase  # 0.5.0+
        except ImportError:
            from pyrekordbox import Rekordbox6Database as MasterDatabase  # 0.4.x
        from pyrekordbox.config import get_config

        cfg = get_config("rekordbox7") or get_config("rekordbox6")
        src = str((cfg or {}).get("db_path") or "")
        if not src or not os.path.exists(src):
            raise FileNotFoundError(f"master.db が見つかりません: {src!r}")
        db_dir = os.path.dirname(src)

        tmp = tempfile.mkdtemp(prefix="np-dbmeta-")
        try:
            dst = os.path.join(tmp, "master.db")
            shutil.copy2(src, dst)
            for suffix in ("-wal", "-shm"):
                if os.path.exists(src + suffix):
                    try:
                        shutil.copy2(src + suffix, dst + suffix)
                    except Exception:
                        pass
            db = MasterDatabase(path=dst, db_dir=db_dir)
            try:
                artists = {a.ID: a.Name for a in db.get_artist()}
                albums = {a.ID: a.Name for a in db.get_album()}
                try:
                    keys = {k.ID: k.ScaleName for k in db.get_key()}
                except Exception:
                    keys = {}
                cues = {}
                try:
                    for cue in db.get_cue():
                        if cue.InMsec is not None:
                            cues.setdefault(cue.ContentID, []).append(
                                (int(cue.InMsec), int(cue.Kind or 0)))
                except Exception as e:
                    print(f"[dbmeta] キュー索引の構築に失敗: {e}", file=sys.stderr)
                    cues = {}
                index, by_title = {}, {}
                for c in db.get_content():
                    if not c.Title:
                        continue
                    s = {
                        "id": c.ID,
                        "title": c.Title,
                        "artist": artists.get(c.ArtistID) or "",
                        "album": albums.get(c.AlbumID) or None,
                        "bpm": (c.BPM / 100.0) if c.BPM else None,
                        "key": keys.get(c.KeyID),
                        "length": c.Length or None,
                        "comment": c.Commnt or None,
                        "image_path": c.ImagePath or None,
                        "analysis_path": c.AnalysisDataPath or None,
                    }
                    k = (_norm(c.Title), _norm(s["artist"]))
                    index.setdefault(k, s)
                    by_title.setdefault(_norm(c.Title), []).append(s)
            finally:
                db.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        with self._lock:
            self._index, self._by_title, self._cues = index, by_title, cues
            self._db_dir = db_dir
            self._built_at = time.time()
            self._building = False
            self.available = True
        print(f"[dbmeta] master.db 索引構築完了: {len(index)} 曲")
        print(f"[dbmeta] DBキュー索引: {sum(len(v) for v in cues.values())} 件 / {len(cues)} 曲分")

    # ---------- 検索 ----------

    def lookup(self, title, artist, duration_sec=None):
        """画面読みの (曲名, アーティスト) から DB の曲を引く。無ければ None。"""
        if not self.available:
            self._maybe_build()
            return None
        with self._lock:
            index, by_title = self._index, self._by_title
        s = index.get((_norm(title), _norm(artist or "")))
        if s is not None:
            return s
        cands = by_title.get(_norm(title)) or []
        if len(cands) == 1:
            return cands[0]
        if cands and duration_sec:
            close = [c for c in cands
                     if c["length"] and abs(c["length"] - duration_sec) <= 3]
            if len(close) == 1:
                return close[0]
        # あいまい照合: 画面読みの表記ゆれ (feat. 表記・括弧・空白の差) を
        # DB の正確な曲へ寄せる。閾値未満は誤爆防止のため採用しない。
        try:
            import difflib

            def _fratio(a, b):
                r = difflib.SequenceMatcher(None, a, b).ratio()
                if a and b and (a in b or b in a):
                    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
                    if len(short) >= 8 and len(short) / len(long_) >= 0.4:
                        r = max(r, 0.9)  # (feat. ...) 等の接尾辞欠けは強い一致とみなす
                return r

            nt = _norm(title)
            best_keys, best_r = None, 0.0
            for k in by_title:
                r = _fratio(nt, k)
                if r > best_r:
                    best_r, best_keys = r, k
            if best_keys is not None and best_r >= 0.85:
                pool = by_title[best_keys]
                if len(pool) == 1:
                    return pool[0]
                if duration_sec:
                    close = [c for c in pool
                             if c["length"] and abs(c["length"] - duration_sec) <= 3]
                    if len(close) == 1:
                        return close[0]
                na = _norm(artist or "")
                if na:
                    scored = sorted(
                        ((difflib.SequenceMatcher(None, na, _norm(c["artist"])).ratio(), c)
                         for c in pool),
                        key=lambda z: -z[0])
                    if scored and scored[0][0] >= 0.8:
                        return scored[0][1]
        except Exception:
            pass
        self._maybe_build()  # 新規追加曲かもしれないので鮮度を回復しておく
        return None

    # ---------- 波形・キュー・ジャケット ----------

    def payload(self, summary):
        """曲ごとの重いデータ (波形・キュー・ジャケット) を返す。結果はキャッシュする。"""
        cid = summary["id"]
        with self._lock:
            cached = self._payload_cache.get(cid)
            cues = list(self._cues.get(cid) or [])
        if cached is not None:
            return cached
        out = {
            "waveform": self._waveform(summary),
            "wave_color": self._wave_color(summary),
            "grid": self._grid(summary),
            "cues": self._cues(summary, cues),
            "artwork_data": self._artwork_data(summary),
        }
        with self._lock:
            self._payload_cache[cid] = out
        return out

    def _anlz_dir(self, summary):
        ap = summary.get("analysis_path")
        if not ap or not self._db_dir:
            return None
        rel = ap.lstrip("/")
        for full in (os.path.join(self._db_dir, "share", rel),
                     os.path.join(self._db_dir, rel), ap):
            d = os.path.dirname(full)
            if os.path.isdir(d):
                return d
        return None

    def _waveform(self, summary):
        try:
            from pyrekordbox.anlz import AnlzFile, get_anlz_paths
            d = self._anlz_dir(summary)
            if not d:
                return None
            paths = get_anlz_paths(d)
            vals = None
            if paths.get("EXT"):
                anlz = AnlzFile.parse_file(paths["EXT"])
                if "PWV4" in anlz:
                    heights, _c, _b = anlz.get("PWV4")
                    vals = [max(int(f), int(b)) for f, b in heights]
            if vals is None and paths.get("DAT"):
                anlz = AnlzFile.parse_file(paths["DAT"])
                for tag in ("PWV3", "PWV2", "PWAV"):
                    if tag in anlz:
                        wf, _col = anlz.get(tag)
                        vals = [int(v) for v in wf]
                        break
            if not vals:
                return None
            vmax = max(vals) or 1
            norm = [v * 31 // vmax for v in vals]
            if len(norm) <= WAVE_POINTS:
                return norm
            step = len(norm) / WAVE_POINTS
            return [max(norm[int(i * step):int((i + 1) * step)] or [0])
                    for i in range(WAVE_POINTS)]
        except Exception as e:
            print(f"[dbmeta] 波形取得失敗 ({summary.get('title')}): {e}",
                  file=sys.stderr)
            return None

    @staticmethod
    def _downsample_color(heights, colors, points=WAVE_POINTS):
        """高さ (0..1) と RGB (各 0..1) の列を points 点へ間引く。
        区間内では一番高いバーを採用し、その色を残す (ピークと色を潰さない)。
        戻り値は [[高さ0..31, R, G, B], ...] (RGB は 0..255)。"""
        n = len(heights)
        if not n:
            return None
        out = []
        for i in range(points):
            lo = int(i * n / points)
            hi = max(lo + 1, int((i + 1) * n / points))
            j = max(range(lo, min(hi, n)), key=lambda k: heights[k])
            h = max(0.0, min(1.0, float(heights[j])))
            rgb = []
            for c in colors[j]:
                v = max(0.0, min(1.0, float(c)))
                # 暗い色は表示で潰れるので少し持ち上げる (色相は変えない)
                rgb.append(int(round(255 * min(1.0, v * 1.15 + 0.04))))
            out.append([int(round(h * 31))] + rgb)
        return out

    def _wave_color(self, summary):
        """カラー波形。PWV5 (詳細) 優先、無ければ PWV4 (プレビュー) の色。
        どちらも無ければ None (表示側は従来の単色波形にフォールバック)。"""
        try:
            from pyrekordbox.anlz import AnlzFile, get_anlz_paths
            d = self._anlz_dir(summary)
            if not d:
                return None
            paths = get_anlz_paths(d)
            if paths.get("EXT"):
                anlz = AnlzFile.parse_file(paths["EXT"])
                if "PWV5" in anlz:
                    heights, colors = anlz.get("PWV5")
                    # pyrekordbox の色は R:0..14 / G:0..7 / B:0..7 のスケール
                    norm_colors = [(float(r) / 14.0, float(g) / 7.0,
                                    float(b) / 7.0) for r, g, b in colors]
                    return self._downsample_color(
                        [float(h) for h in heights], norm_colors)
                if "PWV4" in anlz:
                    heights, col_color, _col_blue = anlz.get("PWV4")
                    hs = [max(int(f), int(b)) / 127.0 for f, b in heights]
                    norm_colors = []
                    for front, _back in col_color:
                        norm_colors.append(tuple(
                            max(0.0, min(1.0, float(c) / 127.0))
                            for c in front))
                    return self._downsample_color(hs, norm_colors)
            return None
        except Exception as e:
            print(f"[dbmeta] カラー波形取得失敗 ({summary.get('title')}): {e}",
                  file=sys.stderr)
            return None

    def _grid(self, summary):
        """ビートグリッド (PQTZ)。位置精密化のグリッドスナップと
        ビートフェーズ表示に使う要約だけを返す:
        {bpm: 中央値, first_beat: 最初の小節頭(秒), downbeats: [小節頭...],
         constant: BPMがほぼ一定か}。取れなければ None。"""
        try:
            from pyrekordbox.anlz import AnlzFile, get_anlz_paths
            d = self._anlz_dir(summary)
            if not d:
                return None
            paths = get_anlz_paths(d)
            for key in ("EXT", "DAT"):
                if not paths.get(key):
                    continue
                anlz = AnlzFile.parse_file(paths[key])
                if "PQTZ" not in anlz:
                    continue
                beats, bpms, times = anlz.get("PQTZ")
                if len(times) < 8:
                    return None
                bpm_list = sorted(float(b) for b in bpms if b)
                if not bpm_list:
                    return None
                bpm_med = bpm_list[len(bpm_list) // 2]
                downbeats = [round(float(tm), 3)
                             for bt, tm in zip(beats, times) if int(bt) == 1]
                if not downbeats:
                    downbeats = [round(float(times[0]), 3)]
                return {
                    "bpm": round(bpm_med, 2),
                    "first_beat": downbeats[0],
                    "downbeats": downbeats[:256],
                    "constant": (bpm_list[-1] - bpm_list[0]) < 0.5,
                }
            return None
        except Exception as e:
            print(f"[dbmeta] グリッド取得失敗 ({summary.get('title')}): {e}",
                  file=sys.stderr)
            return None

    @staticmethod
    def _enum_int(v, names=None):
        try:
            return int(v)
        except Exception:
            pass
        if names and str(v) in names:
            return names[str(v)]
        return -1

    def _cues(self, summary, db_cues):
        """ホットキュー/メモリーキューを構造化して返す。
        一次ソースは解析データ (ANLZ) の PCOB/PCO2 で、種別・番号・色が取れる。
        取れない場合は master.db のキュー時刻 (種別不明) で代替する。"""
        structured = None
        try:
            structured = self._cues_anlz(summary)
        except Exception as e:
            print(f"[dbmeta] ANLZキュー取得失敗 ({summary.get('title')}): {e}",
                  file=sys.stderr)
        if structured:
            n_hot = sum(1 for c in structured if c["k"] == "hot")
            print(f"[dbmeta] キュー {len(structured)} 件 (ホット {n_hot}) : "
                  f"{summary.get('title')}")
            return structured
        if db_cues:
            return [{"t": round(t / 1000.0, 3), "k": "cue"}
                    for t, _kind in sorted(db_cues)][:32]
        return None

    def _cues_anlz(self, summary):
        from pyrekordbox.anlz import AnlzFile, get_anlz_paths
        d = self._anlz_dir(summary)
        if not d:
            return None
        paths = get_anlz_paths(d)
        pcob, pco2 = [], []
        if paths.get("EXT"):
            anlz = AnlzFile.parse_file(paths["EXT"])
            if "PCO2" in anlz:
                pco2 = anlz.getall("PCO2")
            if "PCOB" in anlz:
                pcob = anlz.getall("PCOB")
        if paths.get("DAT"):
            anlz = AnlzFile.parse_file(paths["DAT"])
            if "PCOB" in anlz:
                pcob = anlz.getall("PCOB")
            if not pco2 and "PCO2" in anlz:
                pco2 = anlz.getall("PCO2")
        # PCO2 から色を引く (ホットは番号、メモリーは時刻で照合)
        colors = {}
        for tag in pco2:
            kind = "hot" if self._enum_int(
                tag.type, {"memory": 0, "hotcue": 1}) == 1 else "mem"
            for e in tag.entries:
                rgb = (int(e.color_red), int(e.color_green), int(e.color_blue))
                if rgb == (0, 0, 0):
                    continue
                col = "#%02x%02x%02x" % rgb
                if kind == "hot":
                    colors[("hot", int(e.hot_cue))] = col
                else:
                    colors[("mem", int(e.time))] = col
        out, seen = [], set()
        for tag in pcob:
            kind = "hot" if self._enum_int(
                tag.cue_type, {"memory": 0, "hotcue": 1}) == 1 else "mem"
            for e in tag.entries:
                if self._enum_int(e.status, {"disabled": 0, "enabled": 4}) not in (-1, 4):
                    continue
                t_ms = int(e.time)
                key = (kind, int(e.hot_cue) if kind == "hot" else 0, t_ms)
                if key in seen:
                    continue
                seen.add(key)
                cue = {"t": round(t_ms / 1000.0, 3), "k": kind}
                if kind == "hot":
                    cue["n"] = int(e.hot_cue)
                    col = colors.get(("hot", int(e.hot_cue)))
                else:
                    col = colors.get(("mem", t_ms))
                if col:
                    cue["c"] = col
                lt = int(e.loop_time)
                if (self._enum_int(e.type, {"single": 1, "loop": 2}) == 2
                        and t_ms < lt < 86_400_000):
                    cue["loop"] = round(lt / 1000.0, 3)
                out.append(cue)
        if not out and pco2:
            for tag in pco2:
                kind = "hot" if self._enum_int(
                    tag.type, {"memory": 0, "hotcue": 1}) == 1 else "mem"
                for e in tag.entries:
                    t_ms = int(e.time)
                    cue = {"t": round(t_ms / 1000.0, 3), "k": kind}
                    if kind == "hot":
                        cue["n"] = int(e.hot_cue)
                        col = colors.get(("hot", int(e.hot_cue)))
                    else:
                        col = colors.get(("mem", t_ms))
                    if col:
                        cue["c"] = col
                    lt = int(e.loop_time)
                    if t_ms < lt < 86_400_000:
                        cue["loop"] = round(lt / 1000.0, 3)
                    out.append(cue)
        out.sort(key=lambda c: c["t"])
        return out[:32] or None

    def _artwork_data(self, summary):
        try:
            rel = summary.get("image_path")
            if not rel or not self._db_dir:
                return None
            rel_l = rel.lstrip("/")
            candidates = [
                os.path.join(self._db_dir, "share", rel_l),
                os.path.join(self._db_dir, rel_l),
                rel,
            ]
            path = next((p for p in candidates if os.path.exists(p)), None)
            if not path:
                return None
            with open(path, "rb") as f:
                data = f.read()
            ext = os.path.splitext(path)[1].lower()
            mime = "image/png" if ext == ".png" else "image/jpeg"
            if len(data) > ARTWORK_MAX_BYTES:
                data = self._shrink(path)
                if not data:
                    return None
                mime = "image/jpeg"
            return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")
        except Exception:
            return None

    @staticmethod
    def _shrink(path):
        """macOS 標準の sips で長辺192pxのJPEGに縮小する。失敗したら None。"""
        if sys.platform != "darwin":
            return None
        try:
            fd, out = tempfile.mkstemp(suffix=".jpg")
            os.close(fd)
            subprocess.run(
                ["sips", "-s", "format", "jpeg", "-Z", "192", path, "--out", out],
                check=True, capture_output=True, timeout=10)
            with open(out, "rb") as f:
                data = f.read()
            os.unlink(out)
            return data if 0 < len(data) <= ARTWORK_MAX_BYTES else None
        except Exception:
            return None
