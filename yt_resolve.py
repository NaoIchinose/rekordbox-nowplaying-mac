#!/usr/bin/env python3
"""yt_resolve.py - Remix track metadata parser + YouTube MV/AMV resolver.

SoundCloud-style titles cram everything into one string:
"Artist - Title (X Remix) [tags]", and the artist field is often empty.
This module splits such strings into (orig_title, orig_artist, remixer, feat)
with deterministic rules, then searches YouTube for the original song's MV
(scored: official / Music Video preferred) and an AMV/MAD candidate.

Usage: python3 yt_resolve.py "title" ...   /   no args = sample validation
"""
import json
import re
import sys
import time
import urllib.parse
import urllib.request

UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/126.0 Safari/537.36",
      "Accept-Language": "ja,en;q=0.8"}

REMIX_WORDS = r"(?:Remix|Bootleg|Edit|Flip|Rework|VIP|Mashup|Re-?Fix|Remake)"
_L = chr(0x3010)   # left black lenticular bracket
_R = chr(0x3011)   # right black lenticular bracket
_Q1 = chr(0x300C)  # left corner bracket
_Q2 = chr(0x300D)  # right corner bracket
NOISE_BRACKET = re.compile(
    "[" + _L + r"\[][^" + _R + r"\]]*"
    r"(?:free|download|dl|buy|support|kawaii|dnb|jc)"
    r"[^" + _R + r"\]]*[" + _R + r"\]]", re.I)
EMOJI = re.compile("[" + chr(0x2705) + chr(0x2714) + chr(0x1F525) + chr(0x1F4BF)
                   + chr(0x1F3A7) + chr(0x2B07) + chr(0x2B06) + chr(0x267B) + "]")
JP_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")


def parse_track(raw_title, artist_field=""):
    """Split a messy title string into original title/artist, remixer, feat."""
    t = (raw_title or "").strip()
    t = EMOJI.sub("", t)
    t = NOISE_BRACKET.sub("", t)
    t = re.sub(r"\((?:buy\s*=\s*)?free\s*dl\)", "", t, flags=re.I)
    t = re.sub(r"free\s*download", "", t, flags=re.I)
    t = re.sub(r"\s+", " ", t).strip()

    remixer = None
    feat = None

    m = re.search(r"\(?(?:feat\.?|ft\.?|featuring)\s*([^\)\]]+?)\)?(?=\s*[\(\[]|\s*$|\s+-\s)", t, re.I)
    if m and "remix" not in m.group(1).lower():
        feat = m.group(1).strip()
        t = (t[:m.start()] + t[m.end():]).strip()
        t = re.sub(r"\(\s*\)", "", t)

    m = re.search(r"[\(\[]\s*([^\(\)\[\]]+?)\s+" + REMIX_WORDS + r"\s*[\)\]]", t, re.I)
    if m:
        kw = re.search(REMIX_WORDS, m.group(0), re.I).group(0)
        remixer = (m.group(1) + " " + kw).strip()
        t = (t[:m.start()] + t[m.end():]).strip()
    else:
        m = re.search(r"\s+([A-Za-z0-9_\.\- ]+?)\s+" + REMIX_WORDS + r"\s*$", t, re.I)
        if m and len(m.group(1)) <= 30:
            kw = re.search(REMIX_WORDS, m.group(0), re.I).group(0)
            remixer = (m.group(1) + " " + kw).strip()
            t = t[:m.start()].strip()
    m = re.search(r"[\(\[]\s*[^\(\)\[\]]*?" + REMIX_WORDS + r"\s*[\)\]]", t, re.I)
    if m and not remixer:
        remixer = m.group(0).strip("()[] ")
        t = (t[:m.start()] + t[m.end():]).strip()
    t = re.sub(r"\s+", " ", t).strip(" -")

    artist = (artist_field or "").strip()
    m = re.match("^(.+?)" + _Q1 + "(.+?)" + _Q2 + r"\s*(?:\((.+?)\))?$", t)
    if m:
        artist = artist or m.group(1).strip()
        return {"orig_title": m.group(2).strip(), "orig_artist": artist,
                "remixer": remixer, "feat": feat, "raw": raw_title}

    if " - " in t:
        left, right = t.split(" - ", 1)
        if not artist:
            artist = left.strip()
        title = right.strip()
    else:
        title = t
    compilation = bool(re.search(r"compilation|crossfade|medley", raw_title or "", re.I))
    return {"orig_title": title.strip(), "orig_artist": artist,
            "remixer": remixer, "feat": feat, "raw": raw_title,
            "compilation": compilation}


_VIDEO_RE = re.compile(r'"videoRenderer":\{"videoId":"([A-Za-z0-9_-]{11})"')
_TITLE_RE = re.compile(r'"title":\{"runs":\[\{"text":"((?:[^"\\]|\\.)*)"')


def yt_search(query, limit=5):
    """Top (videoId, title) results from the YouTube search page. [] on failure."""
    url = ("https://www.youtube.com/results?"
           + urllib.parse.urlencode({"search_query": query}))
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=8) as r:
        html = r.read().decode("utf-8", "replace")
    if "videoRenderer" not in html:
        return []
    out = []
    seen = set()
    for m in _VIDEO_RE.finditer(html):
        if m.group(1) in seen:
            continue
        seen.add(m.group(1))
        seg = html[m.start():m.start() + 3000]
        tm = _TITLE_RE.search(seg)
        title = json.loads('"' + tm.group(1) + '"') if tm else ""
        out.append({"id": m.group(1), "title": title,
                    "url": "https://www.youtube.com/watch?v=" + m.group(1)})
        if len(out) >= limit:
            break
    return out


def _score_mv(cand, artist, title):
    t = cand["title"]
    tl = t.lower()
    s = 0
    if "official" in tl or chr(0x516C) + chr(0x5F0F) in t:
        s += 3
    if "music video" in tl:
        s += 2
    if re.search(r"(?<![a-z])mv(?![a-z])", tl):
        s += 1
    if artist and artist.lower() in tl:
        s += 1
    if title and title.lower() in tl:
        s += 1
    if "lyric" in tl:
        s -= 2
    if "reaction" in tl:
        s -= 3
    if "audio" in tl and "video" not in tl:
        s -= 1
    return s


def _pick_mv(cands, artist, title):
    if not cands:
        return None
    scored = sorted(enumerate(cands),
                    key=lambda z: (-_score_mv(z[1], artist, title), z[0]))
    return scored[0][1]


def _pick_amv(cands):
    """AMV/MAD と明記された候補だけを採用する。無ければ None。"""
    for c in cands:
        if re.search(r"\bAMV\b|\bMAD\b|" + chr(0x30DE) + chr(0x30C3) + chr(0x30C9), c["title"], re.I):
            return c
    return None


def resolve_videos(title, artist=""):
    """(title, artist) -> {"youtube_url": MV or None, "youtube_amv_url": AMV or None}.

    YouTube に到達できなかった場合は None を返す (未確定)。
    """
    p = parse_track(title, artist)
    if p.get("compilation"):
        cands = yt_search(p["raw"], 3)
        mv = cands[0] if cands else None
        return {"youtube_url": mv["url"] if mv else None,
                "youtube_amv_url": None, "parsed": p}
    base = (p["orig_artist"] + " " + p["orig_title"]).strip()
    mv_cands = yt_search((base + " MV").strip(), 5)
    reached = bool(mv_cands)
    if not mv_cands and p["orig_artist"] and p["orig_title"]:
        # "Title - Artist" の逆転表記に備えて入れ替えて再試行
        mv_cands = yt_search((p["orig_title"] + " " + p["orig_artist"] + " MV").strip(), 5)
        reached = reached or bool(mv_cands)
    mv = _pick_mv(mv_cands, p["orig_artist"], p["orig_title"])
    time.sleep(0.3)
    amv = None
    amv_cands = yt_search(p["orig_title"] + " AMV", 5)
    reached = reached or bool(amv_cands)
    if JP_RE.search(p["orig_title"]):
        time.sleep(0.3)
        amv_cands += yt_search(p["orig_title"] + " MAD", 5)
        reached = reached or bool(amv_cands)
    amv = _pick_amv(amv_cands)
    if not reached:
        return None
    return {"youtube_url": mv["url"] if mv else None,
            "youtube_amv_url": amv["url"] if amv else None,
            "parsed": p}


def resolve(raw_title, artist_field=""):
    p = parse_track(raw_title, artist_field)
    v = resolve_videos(raw_title, artist_field)
    return {**p, "videos": v}


SAMPLES = [
    "ゆうゆ - 深海少女 hirohei remix feat.音街ウナ",
    "Coldplay - Hymn For The Weekend (ElvisK & Justin Kino Hard Remix)[Supported By Rave Republic, WILLØ]",
    "【Free Download = Buy】YOASOBI「怪物」 (YOASOBI - Monster) (Dear Léon Rough Remix)",
    "時を刻む唄(DJ KANISAN Bootleg)",
    "kz(livetune) - Tell Your World (N0uk1n Remix) [kawaiiFB/DnB/JC]",
    "Kizuna AI - hello, alone (411 J-CORE Remix)",
    "SHAUN - Way Back Home (feat. Conor Maynard) [Sam Feldt Edit]",
    "イガク - 重音テト (Dairou Tanaka Remix)",
    "大日本ボカロ帝国 - ボカロNINJA (FdL_fk Funkot Remix)",
    "Fighting My Way (Bassline Bootleg)",
    "花海咲季 - Try it now(DJ S.ASH Tekstyle Bootleg)✅FREE DOWNLOAD✅",
    "すりぃ - ラヴィ Hirohei Remix",
    "届かない恋 (℃ Bootleg)",
    "AQUA - Barbie Girl (jeonghyeon Remix)",
    "Anison Hijack Mashup Compilation Vol.3 Crossfade [Buy=FREE DL]",
]


def main():
    titles = sys.argv[1:] or SAMPLES
    for t in titles:
        r = resolve(t)
        v = r["videos"] or {}
        print("=" * 70)
        print("RAW   :", r["raw"])
        print("PARSE : title=%r artist=%r remixer=%r feat=%r comp=%s"
              % (r["orig_title"], r["orig_artist"], r["remixer"], r["feat"],
                 r.get("compilation")))
        print("MV    :", v.get("youtube_url"))
        print("AMV   :", v.get("youtube_amv_url"))
        time.sleep(0.3)


if __name__ == "__main__":
    main()
