#!/usr/bin/env python3
"""
vrc-video-redirect
YouTube の URL を、VRChat の動画プレイヤーでそのまま再生できる URL に変換する。

なぜ必要か(2026-08 時点):
  YouTube が progressive(音声+映像が1本になった) format 18 を通常のクライアントに
  返さなくなった。yt-dlp は映像だけ/音声だけの DASH を返し、VRChat は映像だけ再生する
  → 「映るけど音が出ない」。
  ただし player_client=android では今も format 18 が返る。ここを突く。

使い方:
    pip install -U yt-dlp
    python server.py --port 8080
    → ブラウザで http://localhost:8080/
"""

import argparse
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


YTDLP_RELEASE = "https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest"
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class YtDlp:
    """yt-dlp を外部プログラムとして呼ぶ。

    exe に固めるとき、yt-dlp を中に取り込んでしまうと更新できなくなる。
    YouTube の仕様変更に追随できることがこの道具の生命線なので、
    yt-dlp は隣に置いた実行ファイルとして持ち、いつでも入れ替えられるようにする。
    ソースから動かしているときは、入っている python の yt_dlp を使う。
    """

    def __init__(self, path=None):
        self.path = path or self._find()
        self._lock = threading.Lock()

    @staticmethod
    def app_dir():
        if getattr(sys, "frozen", False):
            return os.path.dirname(sys.executable)
        return os.path.dirname(os.path.abspath(__file__))

    def _find(self):
        cand = os.path.join(self.app_dir(), "yt-dlp.exe")
        if os.path.exists(cand):
            return cand
        found = shutil.which("yt-dlp") or shutil.which("yt-dlp.exe")
        if found:
            return found
        return None

    def cmd(self):
        if self.path:
            return [self.path]
        return [sys.executable, "-m", "yt_dlp"]

    def available(self):
        if self.path:
            return True
        try:
            import yt_dlp  # noqa: F401
            return True
        except Exception:
            return False

    def version(self):
        try:
            r = subprocess.run(self.cmd() + ["--version"], capture_output=True,
                               text=True, timeout=30, creationflags=_NO_WINDOW)
            return (r.stdout or "").strip().splitlines()[-1]
        except Exception:
            return "?"

    def extract(self, url, client=None, fmt=None, proxy=None,
                cookies=None, timeout=120):
        """-J で情報を取り出す。選んだ形式の url/コーデック等が最上位に来る。"""
        args = self.cmd() + ["-J", "--no-warnings", "--no-playlist",
                             "--skip-download", "--socket-timeout", "15"]
        if fmt:
            args += ["-f", fmt]
        if client:
            args += ["--extractor-args", f"youtube:player_client={client}"]
        if proxy:
            args += ["--proxy", proxy]
        if cookies:
            args += ["--cookies", cookies]
        args.append(url)
        r = subprocess.run(args, capture_output=True, timeout=timeout,
                           creationflags=_NO_WINDOW)
        if r.returncode != 0 or not r.stdout.strip():
            err = (r.stderr or b"").decode("utf-8", "replace").strip()
            raise RuntimeError(err.splitlines()[-1] if err else "取得に失敗")
        return json.loads(r.stdout.decode("utf-8", "replace"))

    def download_latest(self, log_fn=print):
        """yt-dlp.exe を取ってくる/入れ替える。Windows 以外では何もしない。"""
        if os.name != "nt":
            return False
        try:
            with urllib.request.urlopen(YTDLP_RELEASE, timeout=30) as r:
                rel = json.load(r)
            url = next(a["browser_download_url"] for a in rel["assets"]
                       if a["name"] == "yt-dlp.exe")
            dest = os.path.join(self.app_dir(), "yt-dlp.exe")
            log_fn(f"yt-dlp {rel['tag_name']} を取得しています…")
            tmp = dest + ".new"
            with urllib.request.urlopen(url, timeout=180) as r, \
                    open(tmp, "wb") as f:
                shutil.copyfileobj(r, f)
            with self._lock:
                if os.path.exists(dest):
                    try:
                        os.replace(dest, dest + ".old")
                    except Exception:
                        pass
                os.replace(tmp, dest)
            self.path = dest
            log_fn(f"yt-dlp を {rel['tag_name']} にしました")
            return True
        except Exception as e:
            log_fn(f"yt-dlp の取得に失敗しました: {e}")
            return False


ytdlp = YtDlp()

log = logging.getLogger("vrcredir")

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")

# 動画IDを拾うパターン(playlist等の余計なパラメータは無視される)
ID_PATTERNS = [
    re.compile(r"[?&]v=([A-Za-z0-9_-]{11})"),
    re.compile(r"youtu\.be/([A-Za-z0-9_-]{11})"),
    re.compile(r"/shorts/([A-Za-z0-9_-]{11})"),
    re.compile(r"/embed/([A-Za-z0-9_-]{11})"),
    re.compile(r"/live/([A-Za-z0-9_-]{11})"),
    re.compile(r"^([A-Za-z0-9_-]{11})$"),
]

EXPIRY_MARGIN = 600
FALLBACK_TTL = 1800

# 既定の入口(このワールドの許可リストに載っている汎用リダイレクタ)
DEFAULT_GATEWAY = "https://r.0cm.org/?url="

# 第三者の解決サービス。向こうのサーバーが解決するので、こちらの IP は URL に入らない。
KSYNC = "https://ksync.arcanescripts.com/custom/redir-url?videoUrl="

# 画面の足元に出すリンク
PROFILE = "https://github.com/suto648"
REPO = "https://github.com/suto648/vrc-video-redirect"
SPONSOR = "https://github.com/sponsors/suto648"


def ksync_url(vid):
    """ksync を噛ませた、そのまま貼れる URL を組み立てる。
    videoUrl には & を含まない素の watch URL だけを渡す。
    & が入ると r.0cm.org 自身のパラメータとして食われて壊れるため。"""
    return DEFAULT_GATEWAY + KSYNC + f"https://www.youtube.com/watch?v={vid}"


def ksync_check(vid, timeout=20):
    """ksync が今この瞬間ちゃんと解決できるか、リダイレクト先を見て確かめる。"""
    req = urllib.request.Request(KSYNC + f"https://www.youtube.com/watch?v={vid}",
                                 headers={"User-Agent": "Mozilla/5.0"})

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    op = urllib.request.build_opener(_NoRedirect)
    try:
        try:
            r = op.open(req, timeout=timeout)
            loc, status = r.headers.get("Location", ""), r.status
        except urllib.error.HTTPError as e:
            loc, status = e.headers.get("Location", ""), e.code
        if not loc:
            return {"ok": False, "error": f"リダイレクトが返らない (HTTP {status})"}
        host = urllib.parse.urlparse(loc).hostname or ""
        q = urllib.parse.parse_qs(urllib.parse.urlparse(loc).query)

        # ksync は解決に失敗すると、元の YouTube URL にそのまま差し戻す。
        # これを掴まないと「307 が返った＝成功」と誤判定してしまう。
        # 差し戻された URL を VRChat に渡すと、各クライアントが自前の yt-dlp で
        # 解決しようとして、いま壊れているその経路に落ちる = 再生されない。
        if not host.endswith("googlevideo.com"):
            return {"ok": False, "fallback": True, "host": host,
                    "error": f"ksync が解決できず元の URL に差し戻した ({host})"}

        return {"ok": True, "status": status,
                "itag": q.get("itag", [""])[0],
                "ip": q.get("ip", [""])[0],
                "host": host}
    except Exception as e:
        return {"ok": False, "error": str(e)}


class DiskCache:
    """解決結果をファイルにも残す。再起動やデプロイでキャッシュが飛ぶと、
    その直後に YouTube への問い合わせが一斉に走って bot 判定を招くため。
    100人規模だと「同じ曲を複数人が貼る」ので、ここが効くほど負荷が下がる。"""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.data = {}
        try:
            with open(path, encoding="utf-8") as f:
                loaded = json.load(f)
            # 中身の形を確かめてから採る。壊れたファイルや別物を渡されても
            # 落ちずに「キャッシュ無し」として始められるようにする。
            if isinstance(loaded, dict):
                self.data = {k: v for k, v in loaded.items()
                             if isinstance(v, dict) and "_good_until" in v}
        except Exception:
            pass

    def get(self, key):
        with self.lock:
            return self.data.get(key)

    def put(self, key, value):
        with self.lock:
            self.data[key] = value
            # 期限切れは捨てる
            now = time.time()
            self.data = {k: v for k, v in self.data.items()
                         if isinstance(v, dict) and v.get("_good_until", 0) > now}
            snapshot = dict(self.data)
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(snapshot, f)
            import os
            os.replace(tmp, self.path)
        except Exception:
            pass


class RateLimit:
    """1つの接続元が短時間に大量の新規変換を投げるのを抑える。
    キャッシュに当たる要求は数えない(負荷にならないため)。"""

    def __init__(self, per_minute=12):
        self.per_minute = per_minute
        self.hits = {}
        self.lock = threading.Lock()

    def allow(self, who):
        now = time.time()
        with self.lock:
            q = [t for t in self.hits.get(who, []) if now - t < 60]
            if len(q) >= self.per_minute:
                self.hits[who] = q
                return False
            q.append(now)
            self.hits[who] = q
            if len(self.hits) > 5000:
                self.hits = {k: v for k, v in self.hits.items()
                             if v and now - v[-1] < 300}
            return True


_geo_cache = {}
_geo_lock = threading.Lock()


def geo_check(vid, timeout=20):
    """その動画がロシアで配信されているか調べる。

    ksync のサーバーは YouTube から見てロシア圏として扱われるらしく、
    ロシアで配信されていない動画は必ず解決に失敗して元URLへ差し戻す。
    配信国リストに RU が無ければ ksync では絶対に再生できない、と事前に分かる。
    (実測18本で、RU 非対応の9本は9本とも失敗した)
    """
    with _geo_lock:
        if vid in _geo_cache:
            return _geo_cache[vid]
    try:
        req = urllib.request.Request(
            f"https://www.youtube.com/watch?v={vid}",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            html = r.read().decode("utf-8", "replace")
        m = re.search(r'"availableCountries":\[(.*?)\]', html)
        if not m:
            out = {"known": False}
        else:
            cs = re.findall(r'"([A-Z]{2})"', m.group(1))
            out = {"known": True, "countries": len(cs), "ru": "RU" in cs}
    except Exception:
        out = {"known": False}
    with _geo_lock:
        _geo_cache[vid] = out
    return out


def extract_id(text):
    text = (text or "").strip()
    for p in ID_PATTERNS:
        m = p.search(text)
        if m:
            return m.group(1)
    return None


class Resolver:
    """YouTube の動画IDを、VRChat がそのまま再生できる直リンクへ解決する。"""

    # 上から順に試す。VRChat/AVPro は音声と映像が1本になっている必要がある。
    LADDER = [
        ("android", "18"),
        ("android", "best[vcodec!=none][acodec!=none][ext=mp4]"),
        ("ios", "best[vcodec!=none][acodec!=none]"),
        ("mweb", "best[vcodec!=none][acodec!=none]"),
        ("web", "best[vcodec!=none][acodec!=none]"),
    ]

    def __init__(self, proxy=None, cookies=None, attempts=None, disk=None, tag=""):
        self.proxy = proxy
        self.cookies = cookies
        self.disk = disk          # 再起動をまたぐ共有キャッシュ
        self.tag = tag            # 経路ごとにキーを分ける(direct / proxy)
        # プロキシ経由は散発的に転送エラーを起こすので既定で多めに叩く。
        # 直結ならほぼ一発で通るので 2 回で足りる。
        self.attempts = attempts or (5 if proxy else 2)
        self._cache = {}
        self._cache_lock = threading.Lock()
        self._locks = {}
        self._locks_guard = threading.Lock()

    def _extract(self, watch, client, fmt):
        return ytdlp.extract(watch, client=client, fmt=fmt,
                             proxy=self.proxy, cookies=self.cookies)

    @staticmethod
    def _expiry_from_url(url):
        try:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            return int(q["expire"][0])
        except Exception:
            return int(time.time()) + FALLBACK_TTL

    def _lock_for(self, vid):
        with self._locks_guard:
            return self._locks.setdefault(vid, threading.Lock())

    def peek(self, vid):
        """YouTube を叩かずに答えられるか(キャッシュが生きているか)だけ見る。"""
        now = time.time()
        with self._cache_lock:
            hit = self._cache.get(vid)
        if hit and hit["_good_until"] > now:
            return True
        if self.disk:
            hit = self.disk.get(f"{self.tag}:{vid}")
            if hit and hit.get("_good_until", 0) > now:
                return True
        return False

    def resolve(self, vid, fresh=False):
        """dict を返す。キャッシュが生きていればそれを使う。fresh=True で取り直す。"""
        now = time.time()
        dkey = f"{self.tag}:{vid}"
        if not fresh:
            with self._cache_lock:
                hit = self._cache.get(vid)
                if hit and hit["_good_until"] > now:
                    return dict(hit, cached=True)
            if self.disk:
                hit = self.disk.get(dkey)
                if hit and hit.get("_good_until", 0) > now:
                    with self._cache_lock:
                        self._cache[vid] = hit
                    return dict(hit, cached=True)

        with self._lock_for(vid):
            now = time.time()
            if not fresh:
                with self._cache_lock:
                    hit = self._cache.get(vid)
                    if hit and hit["_good_until"] > now:
                        return dict(hit, cached=True)

            watch = f"https://www.youtube.com/watch?v={vid}"
            last_err = None
            # プロキシ経由だと転送エラーで散発的に落ちる(Cloudflare WARP の
            # SOCKS5 は yt-dlp の複数接続と相性が悪く、実測で成功率約50%)。
            # 単発では落ちるが再試行すればほぼ通るので、各段を数回叩く。
            for client, fmt in self.LADDER:
                for _ in range(self.attempts):
                    try:
                        info = self._extract(watch, client, fmt)
                    except Exception as e:
                        # 転送エラーはプロキシ由来のことが多い → 同じ段を叩き直す
                        last_err = f"{client}: {e}"
                        log.debug("ladder step failed: %s", last_err)
                        continue

                    url = info.get("url")
                    if not url:
                        # 形式が無いのは再試行しても変わらない → 次のクライアントへ
                        last_err = f"{client}: muxed な形式が無い"
                        break
                    if info.get("acodec") == "none" or info.get("vcodec") == "none":
                        last_err = f"{client}: 音声か映像が欠けている"
                        break

                    expire = self._expiry_from_url(url)
                    rec = {
                        "id": vid,
                        "title": info.get("title") or vid,
                        "uploader": info.get("uploader") or "",
                        "duration": info.get("duration") or 0,
                        "thumbnail": info.get("thumbnail") or "",
                        "itag": str(info.get("format_id") or ""),
                        "width": info.get("width") or 0,
                        "height": info.get("height") or 0,
                        "acodec": info.get("acodec") or "",
                        "vcodec": info.get("vcodec") or "",
                        "client": client,
                        "direct_url": url,
                        "expires_at": expire,
                        "_good_until": expire - EXPIRY_MARGIN,
                    }
                    with self._cache_lock:
                        self._cache[vid] = rec
                    if self.disk:
                        self.disk.put(dkey, rec)
                    log.info("resolved %s via %s itag=%s", vid, client, rec["itag"])
                    return dict(rec, cached=False)

            raise RuntimeError(last_err or "解決に失敗しました")


IP_NOTICE = """
----------------------------------------------------------------
  お知らせ: 生成されるURLにあなたの IP ({ip}) が入ります
----------------------------------------------------------------

  作られたURLを動画プレイヤーに貼ると、同じインスタンスにいる人が
  このIPを見られます。IPから分かること・分からないことは以下の通りです。

    分かる    : 国 / 契約している回線事業者 / 回線の種類
    分からない: 住所 / 氏名 / 多くの場合は市区町村レベルの精度も出ない

  気にしないなら、このまま使って問題ありません。多くの人にとっては
  これで十分です。実害として考えられるのは、悪意のある人に狙われた
  場合の嫌がらせ程度です。

  隠したい場合は、プロキシを通すとIPが差し替わります（任意）:

    Cloudflare WARP の proxy モード（無料・システムの通信経路は変えない）
      winget install --id Cloudflare.CloudflareWARP
      warp-cli registration new
      warp-cli mode proxy
      warp-cli proxy port 40000
      warp-cli connect

    設定するとこのツールが自動で見つけて使います。
    すでに別のプロキシがあるなら --proxy socks5://127.0.0.1:1080
----------------------------------------------------------------
"""

# 自動検出するプロキシの候補。上から順に試す。
PROXY_CANDIDATES = [
    ("socks5://127.0.0.1:40000", "Cloudflare WARP (proxy モード)"),
    ("socks5://127.0.0.1:1080", "SSH トンネル (ssh -D 1080)"),
    ("socks5://127.0.0.1:9050", "Tor"),
    ("socks5://127.0.0.1:1081", "SOCKS5 プロキシ"),
]


def _port_open(host, port, timeout=1.0):
    import socket
    try:
        with socket.create_connection((host, port), timeout):
            return True
    except Exception:
        return False


def probe_proxy(proxy, timeout=12):
    """そのプロキシで実際に外に出られるか。出られたら外向きIPを返す。"""
    u = urllib.parse.urlparse(proxy)
    if not _port_open(u.hostname, u.port or 1080):
        return None
    try:
        out = subprocess.run(
            ["curl", "-s", "-m", str(timeout), "--socks5",
             f"{u.hostname}:{u.port}", "https://api.ipify.org"],
            capture_output=True, text=True, timeout=timeout + 5,
            creationflags=_NO_WINDOW)
        ip = (out.stdout or "").strip()
        return ip if ip and len(ip) < 46 else None
    except Exception:
        return None


def find_proxy():
    """使えるローカルプロキシを探す。(proxy, 説明, 外向きIP) か None。"""
    for proxy, label in PROXY_CANDIDATES:
        ip = probe_proxy(proxy)
        if ip:
            return proxy, label, ip
    return None


def egress_ip(proxy=None, timeout=15, attempts=4):
    """YouTube から見えるこちらの IP を調べる。
    yt-dlp のネットワーク層を使うので socks5:// もそのまま通る
    (urllib 単体だと SOCKS が扱えない)。"""
    if proxy:
        ip = probe_proxy(proxy, timeout=timeout)
        return ip or "(取得できず)"
    last = "?"
    for _ in range(attempts):
        try:
            with urllib.request.urlopen("https://api.ipify.org",
                                        timeout=timeout) as r:
                return r.read().decode().strip()
        except Exception as e:
            last = str(e)
    return f"(取得できず: {last})"


_pf_cache = {}
_pf_lock = threading.Lock()


def preflight_cached(url):
    """同じ URL の再生確認は1回だけ行う。URL は約6時間で作り直されるので、
    その間は結果が変わらない。"""
    with _pf_lock:
        if url in _pf_cache:
            return _pf_cache[url]
    pf = preflight(url)
    with _pf_lock:
        if len(_pf_cache) > 3000:
            _pf_cache.clear()
        _pf_cache[url] = pf
    return pf


def preflight(url, timeout=12):
    """本当に再生できるか、実際に先頭を少しだけ取って確かめる。"""
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0",
        "Range": "bytes=0-2047",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read(2048)
            ok = r.status in (200, 206) and b"ftyp" in body[:64]
            return {"ok": ok, "status": r.status,
                    "content_type": r.headers.get("Content-Type", "")}
    except Exception as e:
        return {"ok": False, "status": 0, "error": str(e)}


# ---------------------------------------------------------------- UI

INDEX_HTML = r"""<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>VRChat 動画URL変換</title>
<link rel="icon" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'><text y='13' font-size='13'>&#127916;</text></svg>">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Zen+Kaku+Gothic+New:wght@500;700;900&family=Noto+Sans+JP:wght@400;500;700&family=Roboto+Mono:wght@400;500&display=swap">
<style>
*{box-sizing:border-box;margin:0;padding:0}

/* ── トークン: 明るい側を既定として全色を定義する ── */
:root{
  --ground:#e9edec;      /* 中立をアクセント寄りに振った紙。純グレーにしない */
  --raise:#ffffff;       /* 持ち帰るもの＝浮く面 */
  --inset:#dfe5e3;       /* 文脈＝沈む面 */
  --ink:#101d1a;
  --ink-2:#5c6b67;
  --rule:#c9d3d0;
  --go:#0b7a6e;          /* 変換して渡す。主動作 */
  --go-ink:#ffffff;
  --alt:#8a5a10;         /* 別の手段。赤ではない＝失敗ではないため */
  --ok:#2f6b34; --bad:#a3372a;
  --focus:#0b7a6e;

  --s1:4px; --s2:8px; --s3:12px; --s4:16px; --s5:24px; --s6:36px; --s7:56px; --s8:88px;
  --sans:"Noto Sans JP","Hiragino Sans","Yu Gothic UI",system-ui,sans-serif;
  --disp:"Zen Kaku Gothic New","Noto Sans JP","Hiragino Sans",system-ui,sans-serif;
  --mono:"Roboto Mono",ui-monospace,"Cascadia Mono",Consolas,monospace;
}
@media (prefers-color-scheme: dark){
  :root:not([data-theme="light"]){
    --ground:#121917; --raise:#1b2523; --inset:#0d1413;
    --ink:#e7edeb; --ink-2:#93a29e; --rule:#2c3936;
    --go:#3ec2b0; --go-ink:#08201d; --alt:#e0a94a;
    --ok:#6fc07a; --bad:#f08573; --focus:#3ec2b0;
  }
}
:root[data-theme="dark"]{
  --ground:#121917; --raise:#1b2523; --inset:#0d1413;
  --ink:#e7edeb; --ink-2:#93a29e; --rule:#2c3936;
  --go:#3ec2b0; --go-ink:#08201d; --alt:#e0a94a;
  --ok:#6fc07a; --bad:#f08573; --focus:#3ec2b0;
}

html{color-scheme:light dark}
body{background:var(--ground);color:var(--ink);font-family:var(--sans);
  font-size:16px;line-height:1.7;-webkit-font-smoothing:antialiased}
:where(a,button,input,summary):focus-visible{outline:2px solid var(--focus);
  outline-offset:2px;border-radius:4px}

.page{max-width:56rem;margin:0 auto;padding:var(--s5) var(--s5) var(--s7);
  display:flex;flex-direction:column;gap:var(--s7)}

/* ── 見出し帯 ── */
.top{display:flex;flex-wrap:nowrap;align-items:baseline;gap:var(--s3);
  padding-bottom:var(--s3);border-bottom:1px solid var(--rule)}
.top b{font-family:var(--disp);font-weight:700;font-size:.95rem;white-space:nowrap}
.top span{font-size:.75rem;color:var(--ink-2);white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis;min-width:0;flex:1}
#theme{flex:none;font:inherit;font-size:.75rem;padding:3px var(--s3);cursor:pointer;
  border:1px solid var(--rule);border-radius:99px;background:transparent;
  color:var(--ink-2);white-space:nowrap;transition:border-color .15s,color .15s}
#theme:hover{border-color:var(--go);color:var(--go)}
@media (max-width:560px){.top span{display:none}}

/* ── ① 頼む ── */
.ask{display:flex;flex-direction:column;gap:var(--s4)}
h1{font-family:var(--disp);font-weight:900;font-size:clamp(1.7rem,4.6vw,2.5rem);
  line-height:1.35;letter-spacing:-.01em}
/* 日本語は語の途中で折れるので、意味の塊ごとに折り返しを許す */
h1 .p{display:inline-block}
h1 .u{color:var(--go)}
.entry{display:flex;gap:var(--s2);flex-wrap:nowrap}
#in{flex:1;min-width:0;font:inherit;font-size:1.05rem;padding:var(--s4);
  border:1.5px solid var(--rule);border-radius:8px;background:var(--raise);
  color:var(--ink);transition:border-color .15s}
#in::placeholder{color:var(--ink-2);opacity:.7}
#in:focus{outline:none;border-color:var(--go);box-shadow:0 0 0 3px color-mix(in srgb,var(--go) 22%,transparent)}
#paste{flex:none;font:inherit;font-weight:700;padding:0 var(--s5);cursor:pointer;
  border:0;border-radius:8px;background:var(--go);color:var(--go-ink);
  transition:filter .15s}
#paste:hover{filter:brightness(1.1)}
.bar{height:2px;background:var(--rule);overflow:hidden;display:none}
.bar.on{display:block}
.bar i{display:block;height:100%;width:35%;background:var(--go);
  animation:slide 1.1s ease-in-out infinite}
@keyframes slide{0%{transform:translateX(-110%)}100%{transform:translateX(330%)}}
.err{font-size:.88rem;color:var(--bad);display:none}
.err.on{display:block}

/* ── ② 答え。持ち帰るものなので浮かせる ── */
.result{display:flex;flex-direction:column;gap:var(--s4)}
.eyebrow{font-family:var(--disp);font-weight:700;font-size:.78rem;
  letter-spacing:.08em;color:var(--ink-2)}
.slab{background:var(--raise);border:1px solid var(--rule);border-radius:10px;
  padding:var(--s5);display:flex;flex-direction:column;gap:var(--s5);
  box-shadow:0 1px 1px rgba(16,29,26,.04),0 14px 34px -20px rgba(16,29,26,.45)}
.clip{display:flex;gap:var(--s4);align-items:center;flex-wrap:nowrap}
.clip img{width:132px;height:74px;object-fit:cover;flex:none;border-radius:6px;
  background:var(--inset)}
.clip div{min-width:0}
.clip b{display:block;font-weight:700;overflow:hidden;text-overflow:ellipsis;
  white-space:nowrap}
.clip small{display:block;font-size:.8rem;color:var(--ink-2);overflow:hidden;
  text-overflow:ellipsis;white-space:nowrap}
.pickrow{display:flex;flex-direction:column;gap:var(--s2)}
.pickrow>span{font-size:.85rem;font-weight:500;color:var(--ink-2)}
.pick{display:inline-flex;flex-wrap:nowrap;gap:var(--s1);align-self:flex-start}
.pick button{font:inherit;font-size:.85rem;font-weight:500;padding:var(--s2) var(--s4);
  cursor:pointer;border:1.5px solid var(--rule);background:transparent;color:var(--ink-2);
  white-space:nowrap;border-radius:6px;transition:border-color .15s,color .15s}
.pick button[aria-pressed="true"]{border-color:var(--go);color:var(--go);font-weight:700;
  background:color-mix(in srgb,var(--go) 8%,transparent)}
.take{display:flex;gap:var(--s2);flex-wrap:nowrap}
.take input{flex:1;min-width:0;font-family:var(--mono);font-size:.78rem;
  padding:var(--s3);border:1px solid var(--rule);border-radius:6px;
  background:var(--inset);color:var(--ink)}
.take button{flex:none;font:inherit;font-weight:700;padding:var(--s3) var(--s5);
  cursor:pointer;border:0;border-radius:6px;background:var(--go);color:var(--go-ink);
  white-space:nowrap;transition:filter .15s}
.take button:hover{filter:brightness(1.1)}
.chip{align-self:flex-start;font-size:.8rem;font-weight:500;padding:2px var(--s3);
  border-radius:99px;font-variant-numeric:tabular-nums;display:none}
.chip.on{display:inline-block}
.chip.good{color:var(--ok);background:color-mix(in srgb,var(--ok) 12%,transparent)}
.chip.warn{color:var(--bad);background:color-mix(in srgb,var(--bad) 12%,transparent)}

/* ── ③ 別の手段。文脈なので沈める（浮かせない） ── */
.aside{display:flex;flex-direction:column;gap:var(--s4)}
.well{background:var(--inset);border:1px solid var(--rule);border-radius:10px;
  padding:var(--s5);display:grid;grid-template-columns:1fr auto;gap:var(--s5);
  align-items:center}
@media (max-width:620px){.well{grid-template-columns:1fr}}
.well h2{font-family:var(--disp);font-weight:700;font-size:1.05rem;margin-bottom:var(--s2)}
.well p{font-size:.87rem;color:var(--ink-2)}
.well p+p{margin-top:var(--s2)}
.well strong{color:var(--ink);font-weight:700}
.get{font:inherit;font-weight:700;padding:var(--s3) var(--s5);cursor:pointer;
  border:1.5px solid var(--alt);border-radius:6px;background:transparent;
  color:var(--alt);white-space:nowrap;transition:background .15s,color .15s}
.get:hover{background:var(--alt);color:var(--ground)}

.cases{padding:var(--s4) var(--s5);border:1px dashed var(--rule);border-radius:10px;
  display:flex;flex-direction:column;gap:var(--s2)}
.caseshead{font-size:.8rem;font-weight:700;color:var(--ink-2)}
.caselist{list-style:none;display:flex;flex-wrap:wrap;gap:var(--s2)}
.caselist li{font-size:.82rem;padding:2px var(--s3);border-radius:99px;
  background:color-mix(in srgb,var(--alt) 14%,transparent);color:var(--alt);
  white-space:nowrap}
.casenote{font-size:.82rem;color:var(--ink-2)}
.casenote strong{color:var(--ink);font-weight:700}

/* ── ④ 困ったとき ── */
details summary{cursor:pointer;font-size:.87rem;font-weight:500;color:var(--ink-2);
  list-style:none}
details summary::-webkit-details-marker{display:none}
details summary::before{content:"▸ ";color:var(--go)}
details[open] summary::before{content:"▾ "}
details ul{margin:var(--s3) 0 0 1.2rem;display:flex;flex-direction:column;gap:var(--s2)}
details li{font-size:.85rem;color:var(--ink-2)}
details strong{color:var(--ink)}

/* ── 足元 ── */
footer{border-top:1px solid var(--rule);padding-top:var(--s4);
  display:flex;flex-wrap:wrap;gap:var(--s2) var(--s5);align-items:baseline;
  font-size:.8rem;color:var(--ink-2)}
footer a{color:var(--ink-2);text-decoration:none;border-bottom:1px solid var(--rule)}
footer a:hover{color:var(--go);border-color:var(--go)}
footer .grow{flex:1;min-width:0}
footer .coffee{border:1.5px solid var(--alt);color:var(--alt);border-radius:99px;
  padding:3px var(--s3);text-decoration:none;font-weight:700;white-space:nowrap}
footer .coffee:hover{background:var(--alt);color:var(--ground)}
footer small{display:block;width:100%;font-size:.75rem;opacity:.8}

#toast{position:fixed;left:50%;bottom:var(--s5);transform:translate(-50%,10px);
  background:var(--ink);color:var(--ground);font-weight:700;font-size:.85rem;
  padding:var(--s3) var(--s5);border-radius:99px;opacity:0;pointer-events:none;
  transition:opacity .18s,transform .18s;z-index:9}
#toast.on{opacity:1;transform:translate(-50%,0)}
.hide{display:none!important}
.rise{animation:rise .3s ease both}
@keyframes rise{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}
@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
</style>
</head>
<body>
<div class="page">

<div class="top">
  <b>VRChat 動画URL変換</b>
  <span>YouTube のリンクを、動画プレイヤーで再生できる形に変えます</span>
  <button id="theme" type="button" title="明るさを切り替える"></button>
</div>

<section class="ask">
  <h1><span class="p">VRChat で流したい</span><span class="p">動画の<span class="u">URL</span>を</span><span class="p">貼ってください</span></h1>
  <div class="entry">
    <input id="in" placeholder="https://www.youtube.com/watch?v=..." autocomplete="off" spellcheck="false" autofocus>
    <button id="paste" type="button">貼り付け</button>
  </div>
  <div class="bar" id="bar"><i></i></div>
  <p class="err" id="err"></p>
</section>

<section class="result hide" id="result">
  <p class="eyebrow" id="eyebrow">変換できました</p>
  <div class="slab">
    <div class="clip">
      <img id="thumb" alt="">
      <div><b id="title"></b><small id="sub"></small></div>
    </div>
    <div class="pickrow" id="pickrow">
      <span>どのワールドで使いますか</span>
      <div class="pick" id="pick">
        <button data-v="plain" type="button">ふつうのワールド</button>
        <button data-v="gw" type="button">カラオケワールド</button>
      </div>
    </div>
    <div class="take">
      <input id="url" readonly>
      <button id="copy" type="button">コピー</button>
    </div>
    <span class="chip" id="chip"></span>
  </div>
</section>

<section class="aside" id="aside">
  <p class="eyebrow" id="asideEyebrow">流れない動画もあります</p>
  <div class="well">
    <div>
      <h2 id="asideTitle">そのときはアプリを使ってください</h2>
      <p id="asideWhy">このページの変換は外部のサービスに頼っています。そのサービスが対応できない動画や、国ごとの配信制限がかかっている動画は変換できません。</p>
      <p><strong>アプリ版</strong>はあなたのパソコンで直接変換するので、それらの動画も流せます。Windows 用・インストール不要です。</p>
    </div>
    <button class="get" id="get" type="button">アプリを入手</button>
  </div>
  <div class="cases" id="cases">
    <p class="caseshead">流れないことが多い曲の例</p>
    <ul class="caselist">
      <li>ウタカタララバイ</li><li>新時代</li><li>Tot Musica</li>
      <li>Bunny Girl</li><li>晴る</li><li>トウキョウ・シャンディ・ランデヴ</li>
    </ul>
    <p class="casenote">これらは<strong>ロシアでの配信が止められている</strong>動画です。変換サービスのサーバーが
    YouTube からロシアとして扱われるため、取得できません。同じ曲でも、別の投稿者の動画なら流せることがあります。</p>
  </div>
</section>

<details>
  <summary>うまく流れないときは</summary>
  <ul>
    <li>プレイヤーを <strong>Video モード</strong>にしてください（Stream ではありません）。それでも出ないときは Resync を数回押します。</li>
    <li>カラオケワールドでは切り替えを <strong>カラオケワールド</strong> にしてください。付ける前置きが変わります。</li>
    <li>画質は 360p になります。VRChat の動画プレイヤーで音を出すには、この形式しか使えません。</li>
  </ul>
</details>

<footer>
  <span class="grow">作った人 <a href="__CONTACT__" id="contact" target="_blank" rel="noopener">__CONTACTNAME__</a></span>
  <a href="__SOURCE__" target="_blank" rel="noopener">ソース</a>
  <a class="coffee" href="__COFFEE__" target="_blank" rel="noopener">☕ コーヒーをおごる</a>
  <small>VRChat 社・YouTube とは関係のない、個人が作った道具です。動画の権利は各権利者に帰属します。</small>
</footer>

</div>
<div id="toast"></div>

<script>
const __SERVER__=true;
const GW="__GATEWAY__", KS="__KSYNC__", APP="__APPURL__";
const SERVER=(typeof __SERVER__!=="undefined")?__SERVER__:false;
const $=id=>document.getElementById(id);
let cur=null, seq=0, kMode=localStorage.getItem("kmode")||"plain";

const pick=s=>{s=(s||"").trim();
  for(const p of [/[?&]v=([A-Za-z0-9_-]{11})/,/youtu\.be\/([A-Za-z0-9_-]{11})/,
                  /\/shorts\/([A-Za-z0-9_-]{11})/,/\/embed\/([A-Za-z0-9_-]{11})/,
                  /\/live\/([A-Za-z0-9_-]{11})/,/^([A-Za-z0-9_-]{11})$/]){
    const m=s.match(p); if(m) return m[1];}
  return null;};
const hms=s=>{s=Math.round(s||0);const h=(s/3600)|0,m=((s%3600)/60)|0,x=s%60;
  return (h?h+":"+String(m).padStart(2,"0"):m)+":"+String(x).padStart(2,"0");};
const remain=t=>{const m=Math.max(0,Math.round((t*1000-Date.now())/60000));
  return m>=60?"あと約"+((m/60)|0)+"時間":"あと約"+m+"分";};
const build=id=>{const b=KS+"https://www.youtube.com/watch?v="+id;
  return kMode==="gw"? GW+b : b;};

function toast(t){const e=$("toast");e.textContent=t;e.classList.add("on");
  clearTimeout(e._t);e._t=setTimeout(()=>e.classList.remove("on"),1500);}
async function copy(v,btn){
  if(!v) return;
  try{ await navigator.clipboard.writeText(v); }
  catch(e){ const i=document.createElement("textarea");i.value=v;document.body.append(i);
            i.select();document.execCommand("copy");i.remove(); }
  if(btn){const t=btn.textContent;btn.textContent="コピーした";
          setTimeout(()=>{btn.textContent=t;},1200);}
  toast("コピーしました");
}
function stop(t){$("bar").classList.remove("on");$("err").classList.add("on");
  $("err").textContent=t;$("result").classList.add("hide");}

async function run(raw){
  const id=pick(raw);
  $("err").classList.remove("on");
  if(!id){ $("result").classList.add("hide");
    if(raw.trim()){$("err").classList.add("on");
      $("err").textContent="YouTube のリンクが見つかりません。アドレスをそのまま貼ってください。";}
    return; }
  const my=++seq; $("bar").classList.add("on");
  try{
    const j = SERVER ? await viaServer(id) : await viaOembed(id);
    if(my!==seq) return;
    if(!j){ stop("動画の情報を取れませんでした。非公開や削除済みかもしれません。"); return; }
    cur=j; $("bar").classList.remove("on");
    $("thumb").src=j.thumbnail||""; $("title").textContent=j.title; $("title").title=j.title;
    $("sub").textContent=[j.uploader, j.duration?hms(j.duration):""].filter(Boolean).join(" · ");
    paint();
    $("result").classList.remove("hide"); $("result").classList.add("rise");
    copy($("url").value);
  }catch(e){ if(my===seq) stop("うまくいきませんでした: "+e.message); }
}
async function viaOembed(id){
  const r=await fetch("https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v="+id+"&format=json");
  if(!r.ok) return null;
  const j=await r.json();
  return {id,title:j.title,uploader:j.author_name,
          thumbnail:"https://i.ytimg.com/vi/"+id+"/mqdefault.jpg",duration:0,static:true};
}
async function viaServer(id){
  const j=await (await fetch("/api/resolve?v="+id)).json();
  if(!j.ok) throw new Error(j.error||"変換できませんでした");
  return j;
}

function paint(){
  $("url").value=build(cur.id);
  $("pick").querySelectorAll("button").forEach(b=>
    b.setAttribute("aria-pressed", String(b.dataset.v===kMode)));
  $("chip").className="chip";
  if(!cur.static) verify();
}
async function verify(){
  if(cur.geo && cur.geo.known && cur.geo.ru===false){ own("配信対象の国から外れている動画です"); return; }
  try{
    const k=await (await fetch("/api/ksync?v="+cur.id)).json();
    if(k.ok){ $("chip").className="chip good on"; $("chip").textContent="この方法で流せます"; }
    else own("外部サービスが変換できなかった動画です");
  }catch(e){}
}
function own(why){
  $("eyebrow").textContent="このパソコンで変換しました";
  $("pickrow").classList.add("hide");
  $("url").value=cur.direct_url||"";
  $("chip").className="chip good on";
  $("chip").textContent=(cur.preflight_ok?"再生できます":"再生の確認がとれません")+" · "+remain(cur.expires_at);
  $("asideEyebrow").textContent="この動画について";
  $("asideTitle").textContent=why;
  $("asideWhy").textContent="かんたんな変換では流せないため、アプリ側で直接変換した URL を出しています。";
  $("get").classList.add("hide");
}

/* 明暗の切替。初回は OS の設定に従い、押した後はその選択を覚える */
const T=$("theme");
function applyTheme(v){
  if(v) document.documentElement.setAttribute("data-theme",v);
  else document.documentElement.removeAttribute("data-theme");
  const dark = v ? v==="dark"
    : matchMedia("(prefers-color-scheme: dark)").matches;
  T.textContent = dark ? "◑ 明るく" : "◐ 暗く";
}
applyTheme(localStorage.getItem("theme"));
T.onclick=()=>{
  const now = document.documentElement.getAttribute("data-theme")
    || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark":"light");
  const next = now==="dark" ? "light" : "dark";
  localStorage.setItem("theme",next); applyTheme(next);
};

$("copy").onclick=()=>copy($("url").value,$("copy"));
$("get").onclick=()=>{ if(APP.startsWith("http")) window.open(APP,"_blank");
                       else toast("配布先はこれから用意します"); };
$("pick").querySelectorAll("button").forEach(b=>b.onclick=()=>{
  kMode=b.dataset.v; localStorage.setItem("kmode",kMode);
  $("pick").querySelectorAll("button").forEach(x=>
    x.setAttribute("aria-pressed", String(x.dataset.v===kMode)));
  if(cur){ $("url").value=build(cur.id); copy($("url").value); }
});
$("paste").onclick=async()=>{
  try{ const t=await navigator.clipboard.readText(); $("in").value=t; run(t); }
  catch(e){ $("in").focus(); $("err").classList.add("on");
    $("err").textContent="クリップボードを読めませんでした。Ctrl+V で貼ってください。"; }
};
let timer;
$("in").addEventListener("input",e=>{clearTimeout(timer);const v=e.target.value;
  timer=setTimeout(()=>run(v),320);});
$("in").addEventListener("paste",()=>setTimeout(()=>run($("in").value),0));
$("in").addEventListener("focus",e=>e.target.select());
$("url").addEventListener("focus",e=>e.target.select());
$("pick").querySelectorAll("button").forEach(b=>
  b.setAttribute("aria-pressed", String(b.dataset.v===kMode)));
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "vrc-video-redirect"
    resolver = None          # 主系(プロキシがあればそちら)
    res_direct = None        # 直結(サーバー自身のIPが入る)
    res_proxy = None         # プロキシ経由
    gateway = DEFAULT_GATEWAY
    proxied = False
    egress = None
    limiter = None
    stats = {"hit": 0, "miss": 0}

    def log_message(self, fmt, *a):
        log.info("%s %s", self.address_string(), fmt % a)

    def _send(self, code, body=b"", ctype="text/plain; charset=utf-8", headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(),
                   "application/json; charset=utf-8")

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        path, qs = u.path, urllib.parse.parse_qs(u.query)

        if path in ("/", "/index.html"):
            html = INDEX_HTML
            for k, v in {"__GATEWAY__": self.gateway, "__KSYNC__": KSYNC,
                         "__APPURL__": REPO + "/releases",
                         "__CONTACT__": PROFILE, "__CONTACTNAME__": "GitHub",
                         "__SOURCE__": REPO,
                         "__COFFEE__": SPONSOR}.items():
                html = html.replace(k, v)
            return self._send(200, html.encode(), "text/html; charset=utf-8")

        if path == "/healthz":
            return self._json(200, {"ok": True})

        if path == "/api/stats":
            s = dict(Handler.stats)
            total = s["hit"] + s["miss"]
            s["cache_hit_rate"] = round(s["hit"] / total * 100) if total else None
            s["cached_videos"] = len(self.res_direct.disk.data) if (
                self.res_direct and self.res_direct.disk) else 0
            s["proxied"] = self.proxied
            return self._json(200, s)

        if path == "/api/ksync":
            vid = extract_id((qs.get("v") or [""])[0])
            if not vid:
                return self._json(400, {"ok": False, "error": "動画IDを読み取れません"})
            r = ksync_check(vid)
            r["url"] = ksync_url(vid)
            return self._json(200, r)

        if path == "/api/resolve":
            raw = (qs.get("v") or qs.get("u") or [""])[0]
            vid = extract_id(raw)
            if not vid:
                return self._json(400, {"ok": False, "error": "動画IDを読み取れません"})
            fresh = (qs.get("fresh") or ["0"])[0] not in ("0", "", "false")
            via = (qs.get("via") or [""])[0]
            res = {"proxy": self.res_proxy, "direct": self.res_direct}.get(via)
            if res is None:
                res = self.resolver

            # キャッシュに当たる要求は数えない。実際に YouTube を叩くものだけ絞る。
            would_hit = res.peek(vid) and not fresh
            if not would_hit and self.limiter and not self.limiter.allow(
                    self.client_address[0]):
                return self._json(429, {
                    "ok": False,
                    "error": "短時間に変換しすぎです。少し待ってからもう一度お試しください。"})

            try:
                rec = res.resolve(vid, fresh=fresh)
            except Exception as e:
                return self._json(200, {"ok": False, "error": str(e)})
            Handler.stats["hit" if rec.get("cached") else "miss"] += 1
            # 再生確認は URL ごとに1回だけ。キャッシュに当たるたびに確認すると、
            # 表示のたび googlevideo へ余計な通信が出て遅くなる。
            pf = preflight_cached(rec["direct_url"])
            out = {k: v for k, v in rec.items() if not k.startswith("_")}
            out["ok"] = True
            # 署名URLに焼き込まれている IP。これを解決した回線の外向きIPになる。
            # sparams に含まれるので除去・改変はできない。
            try:
                dq = urllib.parse.parse_qs(
                    urllib.parse.urlparse(rec["direct_url"]).query)
                out["embedded_ip"] = dq.get("ip", [""])[0]
            except Exception:
                out["embedded_ip"] = ""
            out["proxied"] = bool(res.proxy)
            out["has_proxy"] = bool(self.res_proxy)
            out["geo"] = geo_check(vid)
            out["preflight_ok"] = pf["ok"]
            out["preflight"] = pf
            return self._json(200, out)

        if path.startswith("/v/"):
            vid = path[3:].strip("/")
            if vid.endswith(".mp4"):
                vid = vid[:-4]
            if not VIDEO_ID_RE.match(vid):
                return self._send(400, "bad video id\n".encode())
            try:
                rec = self.resolver.resolve(vid)
            except Exception as e:
                log.warning("resolve failed %s: %s", vid, e)
                return self._send(502, f"resolve failed: {e}\n".encode())
            return self._send(302, b"", headers={
                "Location": rec["direct_url"],
                "Cache-Control": "no-store",
                "X-Resolved-From": "cache" if rec.get("cached") else "youtube",
            })

        return self._send(404, "not found\n".encode())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--gateway", default=DEFAULT_GATEWAY,
                    help="許可リスト済みリダイレクタの前置き")
    ap.add_argument("--cache", default="cache.json",
                    help="変換結果を保存する場所(再起動しても残る)")
    ap.add_argument("--rate", type=int, default=12,
                    help="1つの接続元が1分間に投げられる新規変換の数")
    ap.add_argument("--proxy", help="使うプロキシ (例 socks5://127.0.0.1:40000)。"
                                    "省略時は自動検出する")
    ap.add_argument("--no-proxy", action="store_true",
                    help="危険: プロキシ無しで動かす。生成URLに自分のIPが焼き込まれ、"
                         "貼った先の全員に見える")
    ap.add_argument("--cookies", help="cookies.txt のパス(年齢制限動画など)")
    ap.add_argument("--log", help="ログをこのファイルに書く(常駐させる時に使う)")
    ap.add_argument("--open", dest="open_browser", action="store_true",
                    default=None, help="起動したらブラウザで開く")
    ap.add_argument("--no-open", dest="open_browser", action="store_false",
                    help="ブラウザを開かない")
    ap.add_argument("--update-ytdlp", action="store_true",
                    help="yt-dlp を最新版に入れ替えて終了する")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if a.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        **({"filename": a.log, "encoding": "utf-8"} if a.log else {}),
    )
    if a.update_ytdlp:
        ok = ytdlp.download_latest(log_fn=lambda m: print(m, file=sys.stderr))
        return 0 if ok else 1

    # yt-dlp が無いと何もできないので、無ければ取りに行く。
    if not ytdlp.available():
        log.warning("yt-dlp が見つかりません。取得します…")
        if not ytdlp.download_latest(log_fn=lambda m: log.warning("%s", m)):
            log.error("yt-dlp を用意できませんでした。"
                      "yt-dlp.exe をこのプログラムと同じ場所に置いてください。")
            return 1

    # 先にポートを開く。プロキシ探しやキャッシュ読み込みを済ませてから開くと、
    # 起動に十数秒かかって「まだ落ちている」と見なされる(CbC のポート監視が
    # 所有権を手放してしまい、停止ボタンが効かなくなる)。
    # 構築した時点で listen だけは始まり、実際に応答するのは serve_forever から。
    # その間の接続は待ち行列に入るだけで、取りこぼしにはならない。
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    srv.daemon_threads = True
    log.info("listening on http://%s:%d", a.host, a.port)

    proxy, egress = a.proxy, None
    if proxy:
        egress = probe_proxy(proxy)
        if egress:
            log.info("プロキシ: %s  →  YouTube から見えるIP: %s", proxy, egress)
        else:
            log.error("指定されたプロキシ %s に接続できません。", proxy)
            return 1
    elif not a.no_proxy:
        # プロキシがあれば黙って使う。無くても止めない（IPが出て困る人ばかりでは
        # ないので、事実を知らせて選んでもらう）。
        found = find_proxy()
        if found:
            proxy, label, egress = found
            log.info("プロキシを検出: %s (%s)", proxy, label)
            log.info("YouTube から見えるIP: %s  <- URL の ip= はこれになる", egress)

    if not proxy:
        print(IP_NOTICE.format(ip=egress_ip(None, attempts=1)), file=sys.stderr)

    # 直結とプロキシ経由の2系統を持つ。UI は必要になった方だけ解決させるので、
    # 片方しか使われなければサーバーの負荷も片方分で済む。
    disk = DiskCache(a.cache)
    log.info("キャッシュ: %s (%d件を復元)", a.cache, len(disk.data))
    Handler.limiter = RateLimit(per_minute=a.rate)
    Handler.res_direct = Resolver(proxy=None, cookies=a.cookies,
                                  disk=disk, tag="direct")
    Handler.res_proxy = (Resolver(proxy=proxy, cookies=a.cookies,
                                  disk=disk, tag="proxy") if proxy else None)
    Handler.resolver = Handler.res_proxy or Handler.res_direct
    Handler.gateway = a.gateway
    Handler.proxied = bool(proxy)
    Handler.egress = egress
    log.info("yt-dlp: %s (%s)", ytdlp.version(), ytdlp.path or "python の yt_dlp")
    log.info("準備完了")

    # ダブルクリックで起動されたときは、窓が無いと何も起きていないように見える。
    # exe から動かしているときは既定でブラウザを開く。
    want_open = a.open_browser
    if want_open is None:
        want_open = getattr(sys, "frozen", False)
    if want_open:
        host = "127.0.0.1" if a.host in ("0.0.0.0", "") else a.host
        try:
            import webbrowser
            webbrowser.open(f"http://{host}:{a.port}/")
        except Exception:
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log.info("bye")


if __name__ == "__main__":
    main()
