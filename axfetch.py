#!/usr/bin/env python3
"""axfetch.py — Rekordbox の画面要素を Accessibility API で直接読む高速フェッチ。

osascript (System Events 経由) は1回 1.3〜6 秒かかるため、pyobjc で
AXUIElement を直接叩いて同じ出力形式 (WIN行 + ロール/テキスト/x/y の TSV) を返す。
pyobjc が無い・読めない場合は非ゼロで終了し、呼び出し側 (nowplaying.py) が
osascript にフォールバックする。

必要パッケージ (先生の Mac で一度だけ):
    pip3 install pyobjc-framework-Cocoa pyobjc-framework-ApplicationServices

使い方:
    python3 axfetch.py           要素一覧を標準出力へ
    python3 axfetch.py --probe   導入チェックのみ (AXOK を出す)
    python3 axfetch.py --serve   常駐モード (stdin で FETCH を受けて応答し続ける)
"""
import sys

TAB = chr(9)
# BPM等の表示要素は Rekordbox の状態 (BEAT SYNC 押下・編集モード等) で
# ロールが AXTextField に変わることがあるため、テキスト系ロールは全部拾う。
# (元ツールが Windows UIA で踏んだ「EDIT→TEXT で BPM が消える」問題の Mac 版対策)
TEXT_ROLES = ("AXStaticText", "AXTextArea", "AXTextField")
SKIP_VALUES = ("有効", "無効")


def _load():
    from ApplicationServices import (
        AXUIElementCreateApplication,
        AXUIElementCopyAttributeValue,
        AXUIElementCopyMultipleAttributeValues,
        AXValueGetValue,
        kAXValueCGPointType,
        kAXValueCGSizeType,
    )
    from AppKit import NSWorkspace
    return {
        "create_app": AXUIElementCreateApplication,
        "copy_attr": AXUIElementCopyAttributeValue,
        "copy_multi": AXUIElementCopyMultipleAttributeValues,
        "axvalue_get": AXValueGetValue,
        "pt_type": kAXValueCGPointType,
        "sz_type": kAXValueCGSizeType,
        "workspace": NSWorkspace,
    }


def _attr(api, el, name):
    err, val = api["copy_attr"](el, name, None)
    return val if err == 0 else None


def _point(api, v):
    if v is None:
        return None
    ok, pt = api["axvalue_get"](v, api["pt_type"], None)
    if not ok or pt is None:
        return None
    return (float(pt.x), float(pt.y))


def _size(api, v):
    if v is None:
        return None
    ok, sz = api["axvalue_get"](v, api["sz_type"], None)
    if not ok or sz is None:
        return None
    return (float(sz.width), float(sz.height))


def _find_pid(api):
    ws = api["workspace"].sharedWorkspace()
    for app in ws.runningApplications():
        name = app.localizedName() or ""
        if name.lower() == "rekordbox":
            return int(app.processIdentifier())
    return None


def _multi(api, el, names):
    """(role, value, position) を一括取得。失敗したら個別取得に落とす。"""
    try:
        err, vals = api["copy_multi"](el, names, 0, None)
        if err == 0 and vals is not None and len(vals) == len(names):
            return list(vals)
    except Exception:
        pass
    return [_attr(api, el, n) for n in names]


def _collect(api):
    """(終了コード, 出力行リスト) を返す。1回分の取得の本体。"""
    pid = _find_pid(api)
    if pid is None:
        return 0, ["NORUN"]
    app_el = api["create_app"](pid)
    wins = _attr(api, app_el, "AXWindows") or []
    best, best_area, best_pos, best_size = None, -1.0, None, None
    for w in wins:
        sz = _size(api, _attr(api, w, "AXSize"))
        if sz is None:
            continue
        area = sz[0] * sz[1]
        if area > best_area:
            best, best_area = w, area
            best_pos = _point(api, _attr(api, w, "AXPosition"))
            best_size = sz
    if best is None or best_pos is None or best_size is None:
        return 0, ["NOWIN"]
    children = _attr(api, best, "AXChildren") or []
    groups = [ch for ch in children if _attr(api, ch, "AXRole") == "AXGroup"]
    if len(groups) < 2:
        return 0, ["NOG2"]
    g2 = groups[1]
    lines = [TAB.join(["WIN", str(int(best_pos[0])), str(int(best_pos[1])),
                       str(int(best_size[0])), str(int(best_size[1]))])]
    sane_pos = 0
    for ch in _attr(api, g2, "AXChildren") or []:
        role, val, posv = _multi(api, ch, ["AXRole", "AXValue", "AXPosition"])
        if role not in TEXT_ROLES:
            continue
        if not isinstance(val, str):
            continue
        text = val.replace(TAB, " ").replace(chr(10), " ").replace(chr(13), " ")
        if not text.strip() or text in SKIP_VALUES:
            continue
        pos = _point(api, posv)
        if pos is None:
            continue
        if pos != (0.0, 0.0):
            sane_pos += 1
        lines.append(TAB.join([str(role), text,
                               str(int(pos[0])), str(int(pos[1]))]))
    if len(lines) < 6 or sane_pos < 5:
        return 3, []  # 座標が取れていない等、信用できない取得
    return 0, lines


SENTINEL = "__NP_END__"


def _serve(api):
    """常駐モード: 標準入力で FETCH を受け、結果行 + センチネルを返す。

    呼び出し側 (nowplaying.py) がプロセスを起動しっぱなしにすることで、
    取得のたびに払っていた Python / pyobjc の起動コストを無くす。
    取得に失敗した回はセンチネルだけを返し、呼び出し側がフォールバックする。
    """
    out = sys.stdout
    for line in sys.stdin:
        cmd = line.strip()
        if cmd == "QUIT":
            return 0
        if cmd != "FETCH":
            continue
        try:
            code, lines = _collect(api)
            if code == 0:
                for ln in lines:
                    out.write(ln + "\n")
        except Exception:
            pass
        out.write(SENTINEL + "\n")
        out.flush()
    return 0


def main():
    try:
        api = _load()
    except Exception:
        return 2
    if "--probe" in sys.argv:
        try:
            api["workspace"].sharedWorkspace()
        except Exception:
            return 2
        print("AXOK")
        return 0
    if "--serve" in sys.argv:
        try:
            return _serve(api)
        except Exception:
            return 3
    try:
        code, lines = _collect(api)
        for ln in lines:
            print(ln)
        return code
    except Exception:
        return 3


if __name__ == "__main__":
    sys.exit(main())
