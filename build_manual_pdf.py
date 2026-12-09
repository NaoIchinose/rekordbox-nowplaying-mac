#!/usr/bin/env python3
"""NOW PLAYING かんたんマニュアル (PDF) を生成する。

使い方: /tmp/pdfvenv/bin/python build_manual_pdf.py
フォントは /tmp/pdfvenv/fonts/ の NotoSansJP (TTC から切り出した TTF) を使う。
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
                   "NOW-PLAYING-manual.pdf")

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
    "h3": st("h3", fontName="NotoJP-B", fontSize=11.5, leading=16, textColor=NAVY,
             spaceBefore=10, spaceAfter=3),
    "body": st("body", spaceAfter=4),
    "step": st("step", leftIndent=16, firstLineIndent=-16, spaceAfter=3),
    "bullet": st("bullet", leftIndent=14, firstLineIndent=-10, spaceAfter=2),
    "small": st("small", fontSize=9, leading=13, textColor=GRAY),
    "note": st("note", fontSize=10, leading=15),
    "cell": st("cell", fontSize=10, leading=14.5),
    "cellb": st("cellb", fontName="NotoJP-B", fontSize=10, leading=14.5),
    "cellw": st("cellw", fontName="NotoJP-B", fontSize=10, leading=14.5, textColor=WHITE),
    "url": st("url", fontName="NotoJP-B", fontSize=11, leading=16, textColor=NAVY),
}


def header_band():
    t = Table([
        [Paragraph("NOW PLAYING かんたんマニュアル", S["title"])],
        [Paragraph("インストールと使い方 ／ バージョン 1.3.0", S["subtitle"])],
        [Paragraph("むずかしい操作はありません。このマニュアルの順番に進めるだけで大丈夫です。",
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


def steps(items):
    return [Paragraph(f"<b>{i}.</b>　{txt}", S["step"])
            for i, txt in enumerate(items, 1)]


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


def info_table(rows, widths=(42 * mm, 128 * mm)):
    data = [[Paragraph("項目", S["cellw"]), Paragraph("説明", S["cellw"])]]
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
    canvas.drawString(20 * mm, 12 * mm, "NOW PLAYING かんたんマニュアル v1.3.0")
    canvas.drawRightString(190 * mm, 12 * mm, f"{doc.page} ページ")
    canvas.restoreState()


def build():
    doc = BaseDocTemplate(OUT, pagesize=A4,
                          leftMargin=20 * mm, rightMargin=20 * mm,
                          topMargin=16 * mm, bottomMargin=18 * mm,
                          title="NOW PLAYING かんたんマニュアル",
                          author="DJ Na0")
    frame = Frame(doc.leftMargin, doc.bottomMargin, doc.width, doc.height, id="f")
    doc.addPageTemplates([PageTemplate(id="p", frames=[frame], onPage=footer)])

    E = []
    E.append(header_band())
    E.append(Spacer(1, 6))

    E += h2("1. これは何をするアプリ？")
    E.append(Paragraph(
        "DJソフト「Rekordbox」で再生している曲の<b>曲名・アーティスト・BPM（テンポ）・ジャケット</b>"
        "を自動で読み取って、表示用のページに送るアプリです。", S["body"]))
    E += bullets([
        "曲が切り替わると、表示も自動で切り替わります。プレイ中に手で操作する必要はありません",
        "表示ページはブラウザで開くだけなので、VJや配信担当の人は<b>何もインストールしなくて大丈夫</b>です",
        "フェーダーの動きも読み取るので、ミックス中に表示がチラチラ切り替わることもありません",
        "<b>最大10人まで同時に</b>使えます。それぞれ別のDJ名で使えば、表示が混ざることはありません",
    ])

    E += h2("2. 用意するもの")
    E += bullets([
        "Mac（macOS 11 以降）",
        "Rekordbox 7",
        "DJコントローラー（なくても動きますが、フェーダーに合わせた表示切替はコントローラー接続時だけです）",
        "インターネット接続（オンラインで表示を届ける場合）",
    ])

    E += h2("3. インストール")
    E.append(Paragraph(
        "入手先（Google Drive）: https://drive.google.com/file/d/1uDC4E_AJxZJ2VXq6FRl5Emir6GsWzBfh/view?usp=drivesdk",
        S["small"]))
    E += steps([
        "ダウンロードした<b>ZIPファイルをダブルクリック</b>して展開します",
        "出てきた<b>「RekordboxNowPlaying」アプリ</b>を、「アプリケーション」フォルダにドラッグして入れます",
        "アプリを<b>ダブルクリック</b>して起動します",
    ])
    E.append(Paragraph("初回だけ出ることがある警告について", S["h3"]))
    E.append(Paragraph(
        "「開発元を確認できないため開けません」と出たら、あわてなくて大丈夫です。"
        "配布元がはっきりしているアプリでも、Macの仕組みでこの警告が出ます。", S["body"]))
    E += steps([
        "アプリを<b>右クリック</b>（または Control キーを押しながらクリック）します",
        "メニューの<b>「開く」</b>を選びます",
        "確認の画面が出たら、もう一度<b>「開く」</b>を押します",
    ])
    E.append(Paragraph("これで次からはダブルクリックで起動できます。", S["body"]))

    E += h2("4. 初回だけの設定")
    E.append(Paragraph("（1）画面を読む許可を出す", S["h3"]))
    E.append(Paragraph(
        "このアプリは、Rekordboxの画面に表示された曲名を読み取って動きます。"
        "そのため、Macの許可が1回だけ必要です。", S["body"]))
    E += steps([
        "<b>システム設定</b>を開きます（画面左上のアップルメニューから）",
        "<b>「プライバシーとセキュリティ」→「アクセシビリティ」</b>の順に開きます",
        "一覧に <b>RekordboxNowPlaying</b> があれば、右側のスイッチを<b>オン</b>にします",
        "一覧にない場合は、下の<b>「＋」ボタン</b>を押して、「アプリケーション」フォルダから "
        "RekordboxNowPlaying を選んで追加し、スイッチをオンにします",
        "パスワードや指紋認証を求められたら、Macのいつものパスワードを入力します",
    ])
    E += note_box("この許可がないと曲名が読めず、アプリは動きません。"
                  "許可はいつでも同じ画面から取り消せます。")
    E.append(Paragraph("（2）設定ページで名前などを入れる", S["h3"]))
    E.append(Paragraph(
        "アプリを起動すると、ブラウザで<b>設定ページ</b>が自動で開きます"
        "（開かない場合は「6. 設定ページの見方」を見てください）。", S["body"]))
    E += bullets([
        "<b>DJ名</b>：あなたのDJ名を半角英数字で入れます（例：nao）。表示用の「部屋」の名前になります。<b>他の人と被らない名前</b>にしてください（被ると表示を取り合ってしまいます）",
        "<b>中継URL / 中継トークン</b>：この配布版には最初から設定済みです。<b>そのまま変更しないでください</b>",
        "入れたら一番下の<b>「設定を保存する」</b>ボタンを押します",
    ])
    E.append(Paragraph("これで準備は完了です。", S["body"]))

    E += h2("5. 毎回の使い方")
    E += steps([
        "<b>Rekordbox</b>を起動して、曲を読み込んでおきます",
        "<b>RekordboxNowPlaying</b>アプリを起動します（設定ページがブラウザで開きます）",
        "コントローラーをつなぎます",
        "設定ページに表示されている<b>表示URL</b>を、VJや配信担当の人に渡します",
        "あとは普通にプレイするだけです。曲名の表示は自動でついてきます",
    ])
    E.append(Paragraph(
        "表示URLを受け取った人は、そのURLをブラウザで開くだけで表示が見られます。", S["body"]))
    E.append(Paragraph("確認用URL（表示が届いているか確かめるためのページです）", S["h3"]))
    E += bullets([
        "全員分まとめて確認：<b>https://rekordbox-relay.daydreamalice.workers.dev/</b>（再生中の人の表示に自動で切り替わります。上部のタブで一人ずつ選ぶこともできます）",
        "自分専用：<b>https://rekordbox-relay.daydreamalice.workers.dev/?room=nao</b>（最後の部分は自分のDJ名に読み替えてください）",
    ])

    E += h2("6. 設定ページの見方")
    E.append(Paragraph(
        "設定ページは、アプリが起動している間だけ開けます。自動で開かないときは、"
        "ブラウザのアドレス欄に次の通り入力してください。", S["body"]))
    E.append(Paragraph("http://localhost:8765/setup", S["url"]))
    E.append(Paragraph("上半分「状態」の意味", S["h3"]))
    E += info_table([
        ("動作状態", "アプリの調子です。「ok」なら正常です"),
        ("高速読み取り (axfetch)", "「有効」なら高速モードで動作中。「無効」の場合はゆっくりした読み取り方で動いています（理由は「7. 困ったときは」へ）"),
        ("MIDI", "コントローラーがつながっていれば「接続中」"),
        ("オンエア中", "いま表示に出ている曲です"),
        ("オンライン中継", "「送信中」なら、表示URLでどこからでも見られます"),
    ])
    E.append(Paragraph("下半分「設定」の意味", S["h3"]))
    E += info_table([
        ("DJ名", "表示の部屋の名前。表示URLにも入ります"),
        ("中継URL / トークン", "オンライン表示のための送り先。この配布版には設定済みなので、そのままにしてください"),
        ("送信間隔", "オンラインへ送る間隔（秒）。ふつうは 1.0 のままで大丈夫です"),
        ("読み取り間隔", "Rekordboxの画面を読む間隔（秒）。ふつうは 1.0 のまま"),
        ("高速読み取り (axfetch)", "オン推奨。オフにするとゆっくりした読み取り方になります"),
        ("DBで曲情報を補完", "Rekordboxのライブラリ情報で曲名などを正確にします。オン推奨（再起動で反映）"),
        ("ジャケットを iTunes で補完", "ジャケットがない曲を iTunes で探します"),
        ("YouTube の MV / AMV を探す", "表示に動画リンクを付けたい場合にオン"),
        ("MIDIの機種名の目印", "コントローラーの名前の一部（例：DDJ-1000）"),
        ("ポート", "数字は変えなくて大丈夫です（再起動で反映）"),
    ])

    E += h2("7. 困ったときは")
    E += info_table([
        ("曲名が表示されない", "Rekordboxが起動しているか／「4.（1）」の許可がオンになっているか／アプリを起動し直す"),
        ("BPMだけ表示されない", "アプリが古い版のことがあります。「8. 新しい版への更新」で最新版に入れ替えてください（v1.2.0以降で直っています）"),
        ("表示が遅い・カクカクする", "設定ページの「高速読み取り (axfetch)」が「有効」になっているか確認。有効でない場合は「4.（1）」の許可を確認して、アプリを起動し直してください"),
        ("MIDIが「未接続」のまま", "コントローラーの電源とUSBケーブルを確認して、アプリを起動し直す"),
        ("オンラインで表示が見えない", "DJ名が他の人と被っていないか／表示URLの部屋名（DJ名）が合っているか／中継URLとトークンを変更していないか／インターネットにつながっているか"),
        ("アプリが開けない", "「3. インストール」の警告の対処（右クリック→開く）を試してください"),
        ("設定ページが開かない", "アプリが起動しているか確認して、ブラウザで http://localhost:8765/setup を開いてください"),
    ], widths=(38 * mm, 132 * mm))

    E += h2("8. 新しい版への更新")
    E.append(Paragraph(
        "ふだんの更新は、設定ページからボタン1つでできます。", S["body"]))
    E += steps([
        "設定ページの「状態」にある<b>「更新」</b>の欄を見ます（起動時に自動で確認しています）",
        "「新しいバージョンがあります」と出ていたら、<b>「今すぐ更新する」</b>ボタンを押します",
        "ダウンロードと入れ替えが自動で進み、アプリが再起動したら完了です",
    ])
    E.append(Paragraph(
        "大きな変更のある版だけは自動更新できず、「手動インストールが必要です」と表示されます。"
        "その場合だけ、次の手順で入れ替えてください。", S["body"]))
    E += steps([
        "いまのアプリを止めます（「9. 止め方」）",
        "新しいZIPを展開して、出てきたアプリを<b>同じ場所に上書き</b>します",
        "起動すれば完了です",
    ])
    E += note_box("<b>設定やDJ名は消えません。</b>設定はアプリ本体ではなく「書類」フォルダの中"
                  "（Documents/rekordbox-nowplaying）に保存されているためです。")

    E += h2("9. 止め方")
    E += bullets([
        "画面下の Dock にあるアプリアイコンを<b>右クリック →「終了」</b>",
        "見つからない場合は、アップルメニュー →<b>「強制終了」</b>から RekordboxNowPlaying を選んで終了します",
    ])

    E += h2("10. アンインストール")
    E += steps([
        "アプリを止めて、「アプリケーション」フォルダの RekordboxNowPlaying をゴミ箱に入れます",
        "設定も全部消したい場合は、「書類」フォルダの rekordbox-nowplaying フォルダもゴミ箱に入れます",
    ])
    E.append(Spacer(1, 10))
    E.append(Paragraph(
        "NOW PLAYING v1.3.0 ／ DJ Na0<br/>"
        "ソースコード: https://github.com/NaoIchinose/rekordbox-nowplaying-mac",
        S["small"]))

    doc.build(E)
    print("built:", OUT)


if __name__ == "__main__":
    build()
