#!/usr/bin/env python3
"""NOW PLAYING 表示マニュアル (VJ・表示専用 / PDF) を生成する。

使い方: /tmp/pdfvenv/bin/python build_viewer_manual_pdf.py
フォントは /tmp/pdfvenv/fonts/ の NotoSansJP を使う。
"""
import os

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (BaseDocTemplate, Frame, HRFlowable, PageTemplate,
                                Paragraph, Spacer, Table, TableStyle)

FD = "/tmp/pdfvenv/fonts"
pdfmetrics.registerFont(TTFont("NotoJP", f"{FD}/NotoSansJP-Regular.ttf"))
pdfmetrics.registerFont(TTFont("NotoJP-B", f"{FD}/NotoSansJP-Bold.ttf"))

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                   "NOW-PLAYING-viewer-manual.pdf")

NAVY = colors.HexColor("#1f2a44")
DARK = colors.HexColor("#0b0b12")
ORANGE = colors.HexColor("#e07b2a")
ACCENT = colors.HexColor("#ffb86b")
GRAY = colors.HexColor("#555555")
LGRAY = colors.HexColor("#f4f5f7")
MGRAY = colors.HexColor("#d9dce1")
WHITE = colors.white


def st(name, **kw):
    base = dict(fontName="NotoJP", fontSize=10.5, leading=16,
                textColor=colors.HexColor("#1a1a1a"), alignment=TA_LEFT)
    base.update(kw)
    return ParagraphStyle(name, **base)


S = {
    "title": st("title", fontName="NotoJP-B", fontSize=20, leading=26, textColor=WHITE),
    "subtitle": st("subtitle", fontSize=10.5, leading=15, textColor=ACCENT),
    "h2": st("h2", fontName="NotoJP-B", fontSize=13.5, leading=18, textColor=NAVY,
             spaceBefore=16, spaceAfter=2),
    "body": st("body", spaceAfter=4),
    "bullet": st("bullet", leftIndent=14, firstLineIndent=-10, spaceAfter=2),
    "small": st("small", fontSize=9, leading=13, textColor=GRAY),
    "note": st("note", fontSize=10, leading=15),
    "cell": st("cell", fontSize=10, leading=14.5),
    "cellb": st("cellb", fontName="NotoJP-B", fontSize=10, leading=14.5),
    "cellw": st("cellw", fontName="NotoJP-B", fontSize=10, leading=14.5, textColor=WHITE),
    "url": st("url", fontName="NotoJP-B", fontSize=11.5, leading=17, textColor=NAVY),
}


def header_band():
    t = Table([
        [Paragraph("NOW PLAYING 表示マニュアル", S["title"])],
        [Paragraph("VJ・表示専用 ／ URLを開くだけ", S["subtitle"])],
        [Paragraph("インストール・設定・アカウントは一切不要です。ブラウザでURLを開くだけで、"
                   "DJが再生中の曲がリアルタイムで表示されます。",
                   st("band", fontSize=10, leading=14, textColor=WHITE))],
    ], colWidths=[170 * mm])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), DARK),
        ("LEFTPADDING", (0, 0), (-1, -1), 14),
        ("RIGHTPADDING", (0, 0), (-1, -1), 14),
        ("TOPPADDING", (0, 0), (0, 0), 14),
        ("BOTTOMPADDING", (-1, -1), (-1, -1), 13),
        ("TOPPADDING", (0, 1), (0, 1), 2),
        ("TOPPADDING", (0, 2), (0, 2), 6),
    ]))
    return t


def h2(text):
    return [Paragraph(text, S["h2"]),
            HRFlowable(width="100%", thickness=1.2, color=ORANGE,
                       spaceBefore=0, spaceAfter=7)]


def bullets(items):
    return [Paragraph(f"・{txt}", S["bullet"]) for txt in items]


def note_box(text):
    t = Table([[Paragraph(text, S["note"])]], colWidths=[170 * mm])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), LGRAY),
        ("BOX", (0, 0), (-1, -1), 0.6, MGRAY),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    return [Spacer(1, 3), t, Spacer(1, 3)]


def info_table(rows, widths=(42 * mm, 128 * mm), heads=("表示", "意味")):
    data = [[Paragraph(heads[0], S["cellw"]), Paragraph(heads[1], S["cellw"])]]
    for a, b in rows:
        data.append([Paragraph(a, S["cellb"]), Paragraph(b, S["cell"])])
    t = Table(data, colWidths=list(widths), repeatRows=1)
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("GRID", (0, 0), (-1, -1), 0.5, MGRAY),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]
    for r in range(1, len(data)):
        if r % 2 == 0:
            style.append(("BACKGROUND", (0, r), (-1, r), LGRAY))
    t.setStyle(TableStyle(style))
    return [t, Spacer(1, 4)]


def footer(canvas, doc):
    canvas.saveState()
    canvas.setFont("NotoJP", 8)
    canvas.setFillColor(GRAY)
    canvas.drawString(20 * mm, 12 * mm, "NOW PLAYING 表示マニュアル（VJ・表示専用）")
    canvas.drawRightString(190 * mm, 12 * mm, f"{doc.page} ページ")
    canvas.restoreState()


def build():
    doc = BaseDocTemplate(OUT, pagesize=A4,
                          leftMargin=20 * mm, rightMargin=20 * mm,
                          topMargin=16 * mm, bottomMargin=18 * mm,
                          title="NOW PLAYING 表示マニュアル",
                          author="DJ Na0")
    frame = Frame(doc.leftMargin, doc.bottomMargin, doc.width, doc.height, id="f")
    doc.addPageTemplates([PageTemplate(id="p", frames=[frame], onPage=footer)])

    E = []
    E.append(header_band())
    E.append(Spacer(1, 6))

    E += h2("1. これは何？")
    E.append(Paragraph(
        "DJが DJソフト「Rekordbox」で再生している曲の<b>「いま何がかかっているか」</b>を、"
        "リアルタイムで表示するページの案内です。曲名・アーティスト・BPM・ジャケット・波形・"
        "キューポイントが、DJの再生に合わせて自動で切り替わります。", S["body"]))
    E.append(Paragraph(
        "<b>VJ側で操作することは何もありません。</b>URLを開いたままにしておくだけで大丈夫です。",
        S["body"]))

    E += h2("2. 表示URL")
    E.append(Paragraph("自動追従（おすすめ）", S["body"]))
    E.append(Paragraph("https://rekordbox-relay.daydreamalice.workers.dev/", S["url"]))
    E.append(Paragraph(
        "再生中のDJの表示に、自動で切り替わります。複数DJのイベントではこちらを使ってください。",
        S["body"]))
    E.append(Paragraph("Na0 専用", S["body"]))
    E.append(Paragraph("https://rekordbox-relay.daydreamalice.workers.dev/?room=Na0", S["url"]))
    E.append(Paragraph(
        "スマホ・タブレット・PC、どのブラウザでも開けます。", S["body"]))

    E += h2("3. 画面の見方")
    E += info_table([
        ("ON AIR（赤いバッジ）", "DJが再生中で、表示が届いています"),
        ("STANDBY", "待機中です（「5. 待機中の画面」を見てください）"),
        ("曲名・アーティスト", "いま再生中の曲です。その下にアルバム名（原作名）やコメントが出ることもあります"),
        ("DECK 1 / DECK 2", "どちらのデッキで再生しているか"),
        ("BPM", "曲のテンポ"),
        ("PLAYING / STOP", "再生中か、止まっているか"),
        ("▶ MV / ▶ AMV", "動画リンクがある曲だけ出ます。押すと動画が開きます"),
        ("波形", "青い部分が再生済み、白い線が現在の再生位置です。下の数字は「経過時間」と「残り時間」"),
        ("NEXT", "次にスタンバイしている曲（曲名・アーティスト・曲の長さ）"),
        ("MIXER", "DJがコントローラーをつないでいる時だけ出ます。CH1／CH2／クロスフェーダーの位置です"),
        ("DJタブ（画面の上）", "AUTO＝自動追従。DJの名前を押すと、その人の表示に固定されます"),
        ("接続OK（遅延約○秒・補正中）", "届くまでの遅れを表示側で補正しています。表示の再生位置は、実際の再生に合っています"),
    ], widths=(48 * mm, 122 * mm))

    E += h2("4. キューマーカーの見方")
    E.append(Paragraph(
        "波形の上に、DJが Rekordbox で打ったキューが表示されます。", S["body"]))
    E += bullets([
        "<b>ホットキュー</b>：色付きの線＋上のラベル（A〜H）。色は Rekordbox で設定した色そのままです",
        "<b>メモリーキュー</b>：波形の下端にある、白い小さな線です",
        "<b>ループ</b>：色のついた帯になっている範囲が、ループ区間です",
    ])
    E.append(Paragraph(
        "波形が出ていない曲では、再生バーの上にマーカーが出ます"
        "（ホットキュー＝色付きの丸、メモリーキュー＝白い線）。", S["body"]))

    E += h2("5. 待機中の画面")
    E.append(Paragraph(
        "「待機中」と表示されたら、DJ側のアプリが起動していないか、曲が止まっている状態です。"
        "VJ側ですることはありません。DJ側が再生を始めれば、自動で表示が戻ります。", S["body"]))

    E += h2("6. OBSに入れる場合")
    E.append(Paragraph(
        "URLの後ろに <b>?transparent=1</b> を付けると、背景が透明になり、"
        "NOW PLAYING のカードだけが表示されます。ブラウザソースにこのURLを設定してください。",
        S["body"]))
    E.append(Paragraph(
        "https://rekordbox-relay.daydreamalice.workers.dev/?room=Na0&amp;transparent=1", S["url"]))

    E += h2("7. 困ったときは")
    E += info_table([
        ("表示が止まった", "ページを再読み込みしてください"),
        ("STANDBY のまま変わらない", "DJ側のアプリの起動待ちです。長く続く場合は DJ（Na0）に声をかけてください"),
        ("別のDJの表示になっている", "画面上のDJタブで「AUTO」か「Na0」を押してください"),
        ("何も表示されない", "URLが合っているか確認してください（「2.」のURLをそのまま使ってください）"),
    ], widths=(48 * mm, 122 * mm), heads=("症状", "対処"))

    E.append(Spacer(1, 10))
    E.append(Paragraph("NOW PLAYING 表示マニュアル ／ DJ Na0", S["small"]))

    doc.build(E)
    print("built:", OUT)


if __name__ == "__main__":
    build()
