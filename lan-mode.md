# NOW PLAYING LANモード（Cloudflareを経由しない表示）

昨夜の「LAN同士で繋いだら無遅延にできる？」の続き。結論は変わらない——
**無遅延にはならない**。画面読み取り（自宅1.26秒／会場5〜6秒）が支配的で、LAN化で消えるのは
Cloudflare往復の数百ミリ秒〜1秒だけ。それでも試す価値はあるが、そのままやると2つハマるので、
検証済みの手順だけを書いておく。

## ハマりポイント（実機コードとVM検証で確認済み）

1. **`nowplaying.py` のローカル配信は localhost 専用**。`nowplaying.py:768` は
   `ThreadingHTTPServer(("127.0.0.1", port), ...)` で、別端末（VJ/PAのPC）からは
   `http://<MacのIP>:8765/` に繋がらない。「Macのポート8765を開く」だけではLAN表示にならない。
2. **`relay.py` は `0.0.0.0:8765` で待つ**（`relay.py:115`）。同じMac・同じ8765番で
   `nowplaying.py` と両方起動するとポートが衝突する。**別ポート（例：8766）で起動すること**。
3. **`/?room=nao` はローカル中継だと 404**。`relay.py` / `nowplaying.py` の `do_GET` は
   `self.path == "/"` をクエリ付きのまま比較するため。VMで実測確認済み：
   `/` → 200、`/?room=nao` → 404、`/overlay?room=nao` → 200、push（合言葉違い）→ 403、
   push→`/api?room=nao` で状態JSONが返ることも確認済み。
   → VJ用のURLは **`http://<MacのLAN IP>:8766/overlay?room=nao`** を使う。
   （`/` だけでも開けるが、その場合は部屋が AUTO になり、ライブ中の部屋を自動追従する）

## 手順（Mac側・テスト用。終わったら元に戻す）

```bash
# 0. いまの config をバックアップ（Cloudflare版に戻すため）
cd ~/Documents/rekordbox-nowplaying
cp config.json config.json.cf-backup

# 1. MacのLAN内IPを確認（Wi-Fiなら en0）
ipconfig getifaddr en0
# 例：192.168.1.23 だとする

# 2. 別タブでLAN中継を起動（8766番・合言葉は config.json から読むだけ。画面には出ない）
RELAY_TOKEN=$(python3 -c "import json;print(json.load(open('config.json'))['relay_token'])") python3 relay.py 8766
# 「relay listening on :8766」と出ればOK。macOSがファイアウォール許可を聞いたら「許可」

# 3. config.json の relay_url だけ一時変更（room は "nao" のまま）
#    変更前：https://rekordbox-relay.naoichinose97329.workers.dev/push
#    変更後：http://192.168.1.23:8766/push   （IPは手順1の値に置き換え）
#    ※ nowplaying.py が ?room=nao を自動で付けて push する

# 4. いつも通り nowplaying.py を起動（start.command）
# 5. VJ/PAのPC・スマホで開く：http://192.168.1.23:8766/overlay?room=nao
#    1曲再生して、曲名の切り替わりが表示されるか確認する
```

## 測ること（LAN化の効果判定）

- 曲を切り替えたとき、VJ画面の曲名が何秒で変わるか。Cloudflare経由のときと比べる。
- 期待値は「数百ミリ秒〜1秒短くなる」だけ。**1.26秒（自宅）／5〜6秒（会場）の画面読み取りは
  残る**ので、ゼロにはならない。ここが縮まらないなら、LAN化の意味はほぼない。

## 終わったら必ず戻す

```bash
cd ~/Documents/rekordbox-nowplaying
cp config.json.cf-backup config.json
# LAN中継（relay.py 8766）のターミナルは Ctrl+C で止める
```

戻さないと、次に会場のWi-Fiが別ネットワークになったとき、VJ画面が表示されなくなる。
LANモードは「VJが同じWi-Fiにいる現場」専用。リモートで誰かが見るなら Cloudflare版のまま。

## （任意）404を直す1行パッチ

`/?room=nao` を使いたい場合は、`relay.py` と `nowplaying.py` の `do_GET` の先頭に
パスだけ取り出す行を足す（両ファイル同じ修正）：

```python
def do_GET(self):
    path = urllib.parse.urlparse(self.path).path   # ← 追加
    if path.startswith("/api"):
        ...
    elif path == "/" or path.startswith("/overlay"):
```

※ `/overlay?room=nao` の回避策で済むなら、コード変更は不要。次回やるときにどうするかだけ決めておく。
