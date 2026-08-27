# vrc-video-redirect

VRChat の動画プレイヤーで YouTube を「同じワールドの全員に」見せるための自前リダイレクトサーバー。
`ksync.arcanescripts.com` / `nicovrc.net` / `vrc.krnk.org` と同じ役割のものを自分で持つ。

対象ワールド: [カラオケワールド JP KARAOKE](https://vrchat.com/home/world/wrld_2054fa71-8e72-4c93-9040-f174f71fab2e/info)

---

## 1. 仕組み（実測で確認した事実）

```
VRChat の動画プレイヤーに貼る URL
  https://r.0cm.org/?url=https://<自分のサーバー>/v/<動画ID>
        │
        │ ① VRChat は「入力された URL のドメイン」だけを許可リストで検査する
        │    r.0cm.org はこのワールドの許可リストに載っている → 通過
        ▼
  r.0cm.org  ── 302 ──▶  自分のサーバー /v/<動画ID>
        │                      │ ② yt-dlp で player_client=android を指定して解決
        │                      ▼
        └──────── 302 ──▶  https://rrN---snXXXX.googlevideo.com/videoplayback?...itag=18
                               ③ *.googlevideo.com は VRChat 全体の許可リストに収録済み
                               ④ itag=18 = 音声+映像が1本になった mp4 → AVPro がそのまま再生
```

**なぜこれで全員に見えるか**: 解決済みの googlevideo URL は **IP ロックされていない**。
`ip=85.112.173.37` で署名された URL を、まったく別の日本の IP から取得して
`206 / video/mp4` の実データが返ることを確認済み。だから 1 台のサーバーが 1 回解決した
URL を、ワールドにいる全員が同じように再生できる。

**リンクの寿命はおよそ 6 時間**（`expire` パラメータ − 現在時刻 ≈ 354 分）。
サーバーはこの残り時間からキャッシュ TTL を自動で決める。

---

## 2. 2026-08 に YouTube が再生できない本当の原因

YouTube が **format 18（progressive = 音声と映像が1本の mp4）を通常のクライアントに
返さなくなった**。yt-dlp は映像だけ / 音声だけの DASH を返し、VRChat は映像だけを再生する
→ **「映るけど音が出ない」**。

実測（2026-08-23, yt-dlp 2026.08.19）:

| player_client | muxed（音声+映像）formatの有無 |
|---|---|
| 既定 (visionos 等) | **なし** |
| `web_embedded` / `mweb` | JS チャレンジ解決が必要で失敗 |
| `tv` | エラー |
| `ios` | なし |
| **`android`** | **あり — format 18 (640x360, avc1 + mp4a)** |

このサーバーは `player_client=android` を最優先で使う。解決した mp4 を実際にダウンロードして
MP4 のボックス構造を解析し、`vide` と `soun` の両トラック（avc1 + mp4a）が入っていることを確認済み。

> ちなみに `ksync.arcanescripts.com` が返す URL も `c=ANDROID` / `itag=18` だった。同じ手を使っている。

---

## 3. 許可リストという最大の制約

VRChat のドメイン検査は 2 段ある。どちらも認証なしで読める。

- **全体の許可リスト**（64 ホスト）: `https://api.vrchat.cloud/api/1/config` の `urlList`
  → `*.youtube.com`, `youtu.be`, **`*.googlevideo.com`**, `*.twitch.tv` など
- **ワールド固有の許可リスト**: `https://api.vrchat.cloud/api/1/worlds/<world_id>` の `urlList`
  → カラオケワールド JP は **22 ホスト**（`r.0cm.org`, `k.0cm.org`, `nicovrc.net`,
    `vrc.krnk.org`, `api.yamachan.moe`, bilibili 系 …）

調べるには:

```bash
python check_world.py wrld_2054fa71-8e72-4c93-9040-f174f71fab2e --host 自分のドメイン
```

### 自分のドメインは、そのワールドの許可リストには足せない

足せるのはワールド作者（krypton zinc 氏）だけ。だから**直リンクを貼っても、他の人は
設定で「信頼されていないURL」を自分で ON にしていない限り再生できない**。
これが「同じワールドの全員に見せる」ときの唯一にして最大の壁。

### 抜け道: 許可済みのオープンリダイレクタを入口にする

`r.0cm.org/?url=<任意のURL>` は **行き先を選ばない汎用リダイレクタ**
（`?url=https://example.com/` → 302 example.com を確認済み）。そしてこのワールドの
許可リストに載っている。

そして重要な観測: 元の例で使われている `ksync.arcanescripts.com` は
**全体リストにもワールドのリストにも載っていない**。それでも再生できている。
→ **VRChat は入力された URL のドメインだけを見て、その後のリダイレクト先は検査していない。**

だから `r.0cm.org` を入口にすれば、自前サーバーを全員向けに経由させられる。

> これは公開仕様ではなく実地の観測から導いた結論。VRChat 側の実装が変われば塞がりうる。

### ⚠ `&` の罠（実用上いちばん引っかかる）

`?url=` に渡す URL に `&` が入っていると、そこから先は **r.0cm.org 自身のパラメータとして
食われて消える**。だからこのサーバーはクエリではなく**パス形式** `/v/<動画ID>` を使う。

```
NG   https://r.0cm.org/?url=https://myserver/resolve?id=abc&hq=1
OK   https://r.0cm.org/?url=https://myserver/v/fCl4nyaJ_yg
```

元の例の `...watch?v=fCl4nyaJ_yg&list=RD...&start_radio=1` も、`&list=` 以降は
黙って捨てられている（結果的に動いているだけ）。

---

## 4. 使い方

```bash
pip install -U yt-dlp
python server.py --port 8080
```

ブラウザで `http://localhost:8080/` を開く。YouTube の URL を貼るだけ
（`&list=...&start_radio=1` のようなプレイリスト付きでもよい。動画IDだけでもよい）。
貼った瞬間に解決して、**実際に再生できるかサーバー側で先頭2KBを取って確かめてから**
結果を出す。「再生確認OK」バッジが出ていれば、その URL はワールドで鳴る。

![UI](docs/ui.png)

### 既定は「ksync 経由」— 設定不要で、自分の IP も出ない

```
https://r.0cm.org/?url=https://ksync.arcanescripts.com/custom/redir-url?videoUrl=https://www.youtube.com/watch?v=<動画ID>
```

解決を第三者(ksync)のサーバーがやるので、**焼き込まれる IP は向こうのサーバーのもの**
(実測 `ip=2607:9000:100:43::d001`)。こちらの IP は出ないし、サーバーもプロキシも動かさなくていい。
期限も無い(再生のたびに向こうが解決し直す)。**124文字**と短い。

弱点は**他人任せ**なこと。落ちたり仕様が変わったら終わりなので、下の自前方式を予備に持っておく。

UI は貼るたびに ksync が今ちゃんと解決できているかを実際に確かめて表示する
(できていなければ自前方式に切り替えるよう促す)。

> **`&` に注意**: `videoUrl=` に渡す YouTube URL に `&list=...` が付いていると、
> そこから先は r.0cm.org のパラメータとして食われて壊れる。UI は動画 ID だけを取り出して
> `&` を含まない素の watch URL を組み立てるので、この事故が起きない。

---

### 予備：自前サーバーで解決した googlevideo 直リンク

ksync が落ちた・仕様が変わった時のための**予備**。自分で解決するので他人に依存しない。
ただし**自分の IP が URL に入る**ので、人のいる場所で使うなら 4.7 のプロキシ設定が要る。

- `*.googlevideo.com` は VRChat の**全体**許可リストにある → **ワールドにいる全員にそのまま映る**
- URL は IP ロックされていない（実測確認済み）→ 全員が同じ URL を取りに行ける
- 約1,100文字。USharpVideo の上限 4096 文字に収まる（`USharpVideoPlayer.cs:1263`）
- 視聴者側の VRChat は **yt-dlp を動かさない** → いま起きている「音が出ない」「bot判定」を全員ぶん回避できる
- 公開サーバーもトンネルも要らない。**このツールは手元で動かすだけ**
- 弱点は **約6時間で期限切れ**。切れたら「再取得」を押して貼り直す

UI の「別の貼り方」を開くと、他に2つ出る。どちらも常用しなくていい。

| | 何を貼るか | 使いどころ | 短所 |
|---|---|---|---|
| `r.0cm.org` 経由 | 許可リスト済みリダイレクタ → 自分のサーバー | **期限が無い**。これも全員に映る（入口が許可リストにあるので） | 公開トンネルとサーバーを起動し続ける必要がある |
| 自分のサーバーへ直 | `http://自分のホスト/v/<id>` | 自分のドメインがそのワールドの許可リストにある場合だけ | 普通は入れてもらえないので使えない |

| エンドポイント | 動作 |
|---|---|
| `GET /` | 変換 UI |
| `GET /v/<動画ID>` | 直リンクへ 302。`.mp4` 付きも可 |
| `GET /api/resolve?v=<URLかID>` | JSON（タイトル・itag・期限・再生確認の結果） |
| `GET /healthz` | 死活監視 |

オプション: `--proxy`（bot 判定を食らった時の回避）、`--cookies cookies.txt`（年齢制限など）、
`--gateway`（入口のリダイレクタを変える）。

---

## 4.5 USharpVideo 1.0.1 での再生

**「Video」モードで再生する。「Stream」ではない。**

USharpVideo のソース（`VideoPlayerManager.cs`）で確認した対応:

```csharp
public void SetToStreamPlayerMode() { ... _currentPlayer = avProPlayer;    }  // AVPro
public void SetToVideoPlayerMode()  { ... _currentPlayer = unityVideoPlayer; }  // Unity
```

ここで作る URL は音声と映像が1本になった mp4 なので **Unity 側（Video モード）**が正しい。
シークバーも効くのでカラオケ向き。うまく出ない時は Resync を数回。

（v1.0.1 は 2023-10-02 リリースで、これが最新版。）

### 公開する（HTTPS が必須）

VRChat から見えるところに置く必要がある。自宅 PC で完結させるなら Cloudflare Tunnel が楽:

```bash
winget install Cloudflare.cloudflared
cloudflared tunnel --url http://localhost:8080
```

`https://xxxx-yyyy.trycloudflare.com` が発行されるので、それを使って

```
https://r.0cm.org/?url=https://xxxx-yyyy.trycloudflare.com/v/fCl4nyaJ_yg
```

を動画プレイヤーに貼る。常用するなら自分のドメインで名前付きトンネルにする
（trycloudflare の URL は再起動のたびに変わる）。

---

## 4.7 ⚠ 自分の IP が URL に入る（重要）

解決した googlevideo の URL には、**解決した回線の外向き IP** が `ip=` として焼き込まれる。
`ip` は `sparams`（署名対象パラメータ）に含まれるので、**消すことも書き換えることもできない**
（消すと署名が壊れて再生できなくなる）。

URL に入っているのはこれだけで、他の個人情報は入っていない。実測で確認済み:

| 項目 | 結果 |
|---|---|
| `ip=` | **自分の外向き IP と完全一致** |
| メールアドレス / ユーザー名 | 検出なし |
| Google アカウント識別子 | 検出なし |
| Cookie / セッショントークン | 検出なし（`--cookies` 未使用） |
| PC 名・ホスト名 | 検出なし |

**なぜ問題か**: USharpVideo は URL 文字列を全員に同期し、URL 欄と履歴に表示する。
つまり**同じインスタンスにいる全員が自分の自宅 IP を読める**。都市レベルの位置と ISP が割れるし、
DDoS の的にもなる。

（`ksync` など第三者サービスの URL には**そのサービスのサーバーの IP** が入る。実測では
`85.112.173.37` と `2607:9000:100:43::d001` の両方を観測したので、向こうは複数台で回している。
いずれにせよこちらの IP ではない。**自前で立てると、晒される側が自分になる**——
これが 4.6 の方式の唯一にして最大の弱点。）

**対策**

1. **このツールだけプロキシ経由にする** — `--proxy` は yt-dlp が YouTube に問い合わせる時だけに
   適用される**プロセス単位の設定**。PC の他の通信には一切触らないので、
   システム全体を VPN に入れる必要も、他のアプリを再起動する必要も無い。

   **A. Cloudflare WARP の proxy モード（無料・VPS 不要）**

   WARP には、システムのルーティングを変えずに **ローカルに SOCKS5 ポートを開くだけ**の
   モードがある。そこに送ったアプリだけが WARP を通る。

   ```
   winget install --id Cloudflare.CloudflareWARP
   warp-cli registration new
   warp-cli mode proxy
   warp-cli proxy port 40000
   warp-cli connect
   python server.py --proxy socks5://127.0.0.1:40000
   ```

   **B. VPS への SSH トンネル（ssh は Windows に標準で入っている）**

   ```
   ssh -N -D 1080 user@your-vps        # 開けたまま放置
   python server.py --proxy socks5://127.0.0.1:1080
   ```

   どちらでも、起動時のログに `YouTube から見えるIP: x.x.x.x` が出る。
   ここが自宅の IP でなくなっていれば成功。UI の警告も緑に変わる。
2. **VPS で動かす** — VPS の IP が晒される。本来はこれと「r.0cm.org 経由」を組み合わせる形。
3. **「r.0cm.org 経由」に切り替える** — 部分的な緩和。共有される文字列は `r.0cm.org/...` だけで、
   IP 入りの URL は画面に出ない。ただしリダイレクトで各クライアントには届くので不可視ではない。

UI は変換のたびに、焼き込まれている IP を実際に表示して警告する。

---

## 4.8 ksync が「たまに流れない」ときの正体

**ksync は解決に失敗すると、黙って元の YouTube URL に差し戻す。**

```
成功: ksync → 307 → googlevideo.com/videoplayback?...itag=18   ← 再生できる
失敗: ksync → 307 → https://youtu.be/<動画ID>                  ← YouTube のページに戻るだけ
```

差し戻された URL を VRChat に渡すと、**各クライアントが自前の yt-dlp で解決しようとして、
いま壊れているその経路に落ちる**。だから「流れない」。人によって成否が割れて見えるのも、
クライアント側解決の成否が環境ごとに違うから。ワールドや地域の問題ではない。

### 実測（2026-08-23、14本で検証）

| 動画ID | 解像度 | ASR | 投稿日 | ksync | 自前サーバー |
|---|---|---|---|---|---|
| `1KkewXlsY8g` | 480x360 | 22050 | 2024-12-27 | ✗ 差し戻し | ✓ |
| `Y_v10iCJkS4` | 480x360 | 22050 | 2026-02-18 | ✗ 差し戻し | ✓ |
| `eh-Mefr5wqA` | 480x360 | 22050 | 2024-12-13 | ✗ 差し戻し | ✓ |
| `TCyb1gN2ss8` | 540x360 | 22050 | 2022-08-17 | ✗ 差し戻し | ✓ |
| `fQh2rTcslsg` | **640x360** | **44100** | 2026-01-22 | **✗ 差し戻し** | ✓ |
| `utcxK0Abjuk` | **480x360** | 44100 | 2025-12-25 | **✓ OK** | ✓ |
| `zPChnF-Yj8M` | **494x360** | 44100 | 2026-04-10 | **✓ OK** | ✓ |
| `RZLHb7brz3k` | 640x360 | **22050** | 2025-05-29 | **✓ OK** | ✓ |
| `g9dQOYYKUWg` | 640x360 | 44100 | 2023-02-17 | ✓ OK | ✓ |

### 29本の横断テスト（2026-08-23）

7カテゴリ（ニコカラ / 長時間BGM / 短尺・縦 / 古いアニメOP / 実写vlog / ゲーム実況 / 洋楽MV）:

| | 成功率 |
|---|---|
| ksync | **21 / 29**（72%） |
| 自前サーバー | **29 / 29（100%）** |

自前サーバーの失敗は**ゼロ**。13時間の動画も、縦動画（360x640）も、洋楽MVも、
すべて itag 18 で解決し再生確認（`206 video/mp4`）まで通った。
ksync が落とした8本は**全部拾えた**。

**この29本では、ksync の失敗8本すべてが `640x360`** だった。解像度説はこれで完全に終わり。

### ⚠ ksync の結果は時間で変わる

当初「失敗は動画ごとに固定」と結論したが、**これは誤りだった**。短時間の窓では
15/15・8/8 と完全に安定して見えたが、数時間後に再テストすると結果が反転する動画がある。

| 動画ID | 数時間前 | 再テスト |
|---|---|---|
| `Afpn4mGINZ0` | OK（2/2） | **差し戻し（3/3）** |
| `fLexgOxsZu0` | OK | **差し戻し** |
| `W1dc9Lf27Ws` | OK | **差し戻し** |
| `yWZaOFIJU3g` | OK | OK（3/3） |
| `g9dQOYYKUWg` | OK | OK（3/3） |

レスポンスヘッダに `Via: 1.1 varnish` があり、前段にキャッシュが挟まっている。
結果がキャッシュされる以上、成功も失敗も一時的に固定して見えるし、後から反転する。

**実用上いちばん困る性質**: 貼る前に確認して緑だった曲が、実際に流す時には失敗しうる。
カラオケの最中にこれが起きる。

### 検証して否定された仮説

| 仮説 | 結果 |
|---|---|
| 動画サイズ | ✗ 27MiB が成功、11.78MiB が失敗 |
| 解像度が非標準 | ✗ 失敗8本すべて `640x360`。`494x360` は成功 |
| 音声 22050Hz | ✗ 22050 の成功例も 44100 の失敗例も多数 |
| 投稿日が古い | ✗ 失敗も成功も 2022〜2026 に散らばる |
| 動画の長さ | ✗ 失敗は193秒〜12時間、成功は12秒〜13時間 |
| 埋め込み禁止 | ✗ 全検体 `playable_in_embed=True` |
| ライセンス/年齢制限/live | ✗ 全検体で同一値 |
| ksync のクライアント種別 | 判定不能（こちらで JS チャレンジを解けず切り分け不可） |

**分かったこと**

- **動画サイズは原因ではない** — 一番大きい 27 MiB が流れて 11.78 MiB が流れない
- **投稿日も原因ではない** — 失敗も成功も 2022〜2026 に散らばっている
- **解像度も、単独では原因ではない** — `494x360` と `480x360` が成功している一方、
  完全に標準の `640x360 / 44100` が失敗している（`fQh2rTcslsg`）
- **失敗する動画にも format 18 は存在する** — yt-dlp の android クライアントで普通に取れる
- この標本で一番よく効く指標は「**幅が 640 でない かつ 音声 22050Hz**」で 4/4 失敗。
  ただし標本14本で、それに当てはまらない失敗が1本ある以上、**別の失敗要因も存在する**

つまり ksync 側の解決器の問題で、こちらからは制御できない。

**対処**: その動画だけ「予備：自前サーバーで解決」に切り替える。
**検証した9本すべて（ksync が失敗した5本を含む）を自前サーバーは itag 18 で解決し、再生確認も通った。**
UI は ksync の差し戻しを検出して警告するので、貼る前に気づける。

---

## 5. 限界とリスク

- **YouTube の仕様変更で壊れる。** format 18 が android クライアントからも消えたら詰む。
  そのときは HLS(m3u8) を返して、プレイヤー側を Stream/Live モードで使う方式に切り替える
  ことになる（nicovrc が「Liveモードにしてから再生」と案内しているのはこの方式のため）。
- **`yt-dlp` は常に最新に。** これが古いだけで動かない。`pip install -U yt-dlp` を定期実行する。
- **bot 判定。** サーバーの IP が YouTube に bot 認定されると解決に失敗する。
  同じ問題に対して Cloudflare WARP + split tunnel で IP を変える回避が共有されている。
- **画質は 360p 固定。** format 18 はそれしかない。VRChat の動画プレイヤーとしては通例の画質。
- **`r.0cm.org` は他人のサーバー。** 落ちたら道連れになるし、いつ挙動が変わるかは制御できない。
- **YouTube の利用規約**（ストリームの抽出・再配信）には抵触する。個人利用の範囲で。

---

## 6. 実測ログ（2026-08-23）

| 確認したこと | 結果 |
|---|---|
| `ksync.../redir-url?videoUrl=` | 307 → googlevideo `itag=18` `c=MWEB` |
| `r.0cm.org/?url=https://example.com/` | 302 → example.com（行き先自由） |
| googlevideo URL を別 IP から取得 | `206` `video/mp4`（IP ロックなし） |
| リンク寿命 | 約 354 分 |
| 既定クライアントの muxed format | 0 件 |
| `player_client=android` | format 18 あり |
| 解決した mp4 のトラック | `vide` + `soun` / avc1 + mp4a |
| 自前サーバー `/v/<id>` | 302 → itag=18 → 追跡して `206 video/mp4` |
| `/api/resolve` の preflight | `206` / `video/mp4` / itag 18 / 640x360 / avc1+mp4a |
| 解決済み URL の長さ | 約 1,100 文字（ksync 経由の貼り付け URL は 124 文字） |
| USharpVideo の最新版 | v1.0.1 (2023-10-02) |
| USharpVideo の URL 長上限 | 4096 文字（`USharpVideoPlayer.cs:1263`） |
| `k.0cm.org` | `r.0cm.org` と同じ汎用リダイレクタ（`?url=` / `?u=`）。短縮機能は無い |
| USharpVideo のモード対応 | Video→`unityVideoPlayer` / Stream→`avProPlayer` |
| ksync の返す `ip=` | `2607:9000:100:43::d001`（ksync のサーバー。こちらの IP ではない） |
| 自前解決の `ip=` | **自分の外向き IP と完全一致** |
| ワールド作者 | `wrld_2054fa71...` も `wrld_3fc4231d...`(Beta) も **krypton zinc** |
