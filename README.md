# vrc-video-redirect

VRChat の動画プレイヤーで YouTube を確実に再生するための、自分用のURL変換サーバー。

*A self-hosted YouTube resolver for VRChat video players. Japanese below / 日本語は下。*

---

## 何を解決するのか

2026年8月現在、VRChat で YouTube が再生できない・音が出ない問題が広く起きている。
原因は **YouTube が「音声と映像が1本になった形式 (format 18)」を通常のクライアントに
返さなくなった**こと。

各 VRChat クライアントは同梱の yt-dlp で URL を解決するが、

- 古い yt-dlp → **解決に失敗** = 読み込みエラー
- 新しい yt-dlp → **映像と音声が分離して返る** = 映像だけ再生され音が出ない

つまり**利用者側では直せない**。yt-dlp を更新しても「音が出ない」に変わるだけ。

format 18 は `player_client=android` を指定した時にだけ返ってくるが、VRChat はこの
指定をしない。

**このツールは、サーバー側で解決済みの直リンクを作る。** そのURLを貼れば、どの
クライアントも yt-dlp を動かさないので、**相手の環境に関係なく全員に音声付きで再生される。**

---

## 3つの使い方

用途に合わせて選んでください。変換のしかたはどれも同じです。

| | 入手 | 向いている場面 |
|---|---|---|
| **拡張機能** | [Chrome ウェブストア](https://chromewebstore.google.com/detail/cpkkdlgpjkbkhjimbnkeonnadjnlmegm) | YouTube を見ながら使う。**右クリックで変換**でき、流せない動画はアイコンで警告 |
| **Web 版** | https://suto648.github.io/vrc-video-redirect/ | 入れずに今すぐ使う。URL を渡すだけで人にも勧められる |
| **アプリ版** | [Releases](https://github.com/suto648/vrc-video-redirect/releases) | **すべての動画を流したい**。ほかの2つで流せない動画も変換できる |

拡張機能だけができること: ブラウザの拡張機能は CORS の制限を受けないため、
**その動画がロシアで配信停止されていないか**を事前に判定できます（Web 版では原理的に不可能）。
流せない動画はアイコンに `!` が出ます。

アプリ版だけができること: 自分のパソコンで直接変換するため、
外部の変換サービスが対応できない動画も流せます。

### 開発版を読み込む

手を入れたものを試すときは、次の手順で読み込めます。

1. Chrome か Edge で `chrome://extensions` を開く
2. 右上の「デベロッパー モード」を入れる
3. 「パッケージ化されていない拡張機能を読み込む」で `extension/` を選ぶ

なお Chrome は起動引数 `--load-extension` を塞いでいるため、自動テストは Edge で行っている。

### 画面を直すとき

Web 版とアプリ版の画面は `ui.src.html` 1つから作っている。編集したら次を実行する。

```bash
python build.py
```

`docs/index.html`（Web 版）と `server.py` の `INDEX_HTML`（アプリ版）が更新される。

---

## 使い方

```bash
pip install -r requirements.txt
python server.py
```

ブラウザで `http://localhost:8080/` を開き、YouTube の URL を貼るだけ。
プレイリスト付きの URL でも、動画IDだけでもよい。

貼った瞬間に解決し、**サーバー側で実際に先頭を取得して再生できるか確認してから**結果を出す。
「再生確認OK」が出ていれば、そのURLは鳴る。

出てくる URL をそのまま動画プレイヤーに貼る。**USharpVideo の場合は「Video」モードで**
（Stream ではない。Video モードは Unity の動画プレイヤー、Stream は AVPro）。

### ⚠ プロキシについて（重要）

解決した URL には **問い合わせた回線の IP が署名付きで焼き込まれる。** 消せない。
そのURLを貼ると、**同じインスタンスにいる全員がその IP を読める**（動画プレイヤーは
URL 欄と履歴に表示する）。

そのため既定でプロキシを自動検出し、見つからなければ**起動を拒否する**。

推奨は Cloudflare WARP の proxy モード（無料）。**システムの通信経路を変えないので、
ゲーム中に回線が切り替わることはない**（ローカルにポートを開くだけ）。

```bash
winget install --id Cloudflare.CloudflareWARP
warp-cli registration new
warp-cli mode proxy
warp-cli proxy port 40000
warp-cli connect
```

これだけで、次回から `python server.py` が自動で検出して使う。

| 起動 | 挙動 |
|---|---|
| `python server.py` | プロキシを自動検出。無ければ止まる（既定・推奨） |
| `python server.py --proxy socks5://127.0.0.1:1080` | 指定したプロキシを使う |
| `python server.py --no-proxy` | **危険**。自分の IP が焼き込まれる |

---

## 公開して使う場合

ローカルのままでも「解決済み直リンク」は使える（`*.googlevideo.com` は VRChat の
全体許可リストにあるのでどのワールドでも通る）。ただし**約6時間で期限切れ**になる。

期限を無くしたいなら、サーバーを外から見えるようにして、許可リストに載っている
オープンリダイレクタを入口にする:

```bash
cloudflared tunnel --url http://localhost:8080
```

VRChat はドメイン許可リストを**入力された URL に対してのみ**適用し、その後の
リダイレクトは追跡先を検査しない。そのため許可リスト済みのリダイレクタを
入口にすれば、自前サーバーを経由させられる。
（これは公開仕様ではなく実地の観測。VRChat 側の実装が変われば塞がりうる）

ワールドごとの許可リストは認証なしで読める:

```bash
python check_world.py wrld_xxxxxxxx --host 自分のドメイン
```

---

## エンドポイント

| | |
|---|---|
| `GET /` | 変換 UI |
| `GET /v/<動画ID>` | 直リンクへ 302 |
| `GET /api/resolve?v=<URLかID>` | JSON（タイトル・itag・期限・再生確認・焼き込みIP） |
| `GET /api/ksync?v=<ID>` | 第三者サービス ksync 経由のURLと、それが今使えるかの確認 |
| `GET /healthz` | 死活監視 |

オプション: `--port` `--proxy` `--no-proxy` `--cookies` `--gateway` `-v`

---

## 信頼性

カラオケ動画を中心に実測した結果（2026-08-23）:

| | 成功率 |
|---|---|
| 第三者サービス (ksync) 経由 | **93 / 111（84%）** |
| このツール | **66 / 66（100%）** |

第三者サービスが落とした動画も含め、試した全てを format 18 で解決できた。
第三者サービスの失敗条件は動画のメタデータからは予測できない（詳細は
[FINDINGS.md](FINDINGS.md)）。

---

## 限界

- **YouTube の仕様変更で壊れる。** format 18 が android クライアントからも消えたら詰む
- **yt-dlp は常に最新に。** `pip install -U yt-dlp` を定期的に
- **画質は 360p 固定。** format 18 にはそれしかない
- **直リンクは約6時間で期限切れ**
- **YouTube の利用規約**（ストリームの抽出）には抵触する。個人利用の範囲で

---

## 調査記録

このツールを作る過程で、VRChat の動画再生が壊れている原因を実測で調べた記録が
[FINDINGS.md](FINDINGS.md) にある。許可リストの仕組み、format 18 が消えた経緯、
クライアント別の挙動、第三者サービスの失敗パターンなど。

## License

MIT
