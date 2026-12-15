#!/usr/bin/env python3
"""
vrc-video-redirect
YouTube の URL を、VRChat の動画プレイヤーでそのまま再生できる URL に変換する。

なぜ必要か(2026-08 時点):
  YouTube が progressive(音声+映像が1本になった) format 18 を通常のクライアントに
  返さなくなった。yt-dlp は映像だけ/音声だけの DASH を返し、VRChat は映像だけ再生する
  → 「映るけど音が出ない」。
  ただし一部の取り方(mweb・web_embedded・android_vr)では今も format 18 が返る。ここを突く。
  2026-12 時点: mweb・web_embedded は JS の実行環境 deno が要る(無ければ tools フォルダに取ってくる)。
  android_vr は deno が要らないが、動画によっては開けない直リンクを返す。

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
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


YTDLP_RELEASE = "https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest"
# 配布物は api.github.com の asset 経由で取る。github.com/<owner>/<repo>/releases/download/…
# は github.com の robots.txt で Disallow(/*/*/download/*)。api.github.com には robots.txt が無い。
YTDLP_ASSET = "https://api.github.com/repos/yt-dlp/yt-dlp/releases/assets/{}"
# deno(JS の実行環境)。yt-dlp が YouTube の JS の問題を解くのに使う。取り方は yt-dlp と同じ。
DENO_RELEASE = "https://api.github.com/repos/denoland/deno/releases/latest"
DENO_ASSET = "https://api.github.com/repos/denoland/deno/releases/assets/{}"
_UA ="vrc-video-url (+https://github.com/suto648/vrc-video-redirect)"
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# Windows と Mac で、道具の名前と配布物の名前が違う(2026-12-15 Mac 版を足した)
IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
YTDLP_NAME = "yt-dlp.exe" if IS_WIN else "yt-dlp"          # 手元に置く名前
YTDLP_ASSET_NAME = ("yt-dlp.exe" if IS_WIN else           # 配布元での名前
                    "yt-dlp_macos" if IS_MAC else None)
DENO_NAME = "deno.exe" if IS_WIN else "deno"


def _deno_zip():
    """この機械に合う deno の配布物の名前。取りに行かない機械では None。"""
    if IS_WIN:
        return "deno-x86_64-pc-windows-msvc.zip"
    if IS_MAC:
        import platform
        arch = "aarch64" if platform.machine() in ("arm64", "aarch64") else "x86_64"
        return f"deno-{arch}-apple-darwin.zip"
    return None


def _ver_tuple(v):
    """'2026.12.12' や '2026.12.12.123456' を比べられる形にする。読めなければ空。"""
    try:
        return tuple(int(x) for x in re.findall(r"\d+", v or ""))
    except Exception:
        return ()


class YtDlp:
    """yt-dlp を外部プログラムとして呼ぶ。

    exe に固めるとき、yt-dlp を中に取り込んでしまうと更新できなくなる。
    YouTube の仕様変更に追随できることがこの道具の生命線なので、
    yt-dlp は tools フォルダに置いた実行ファイルとして持ち、いつでも入れ替えられるようにする。
    ソースから動かしているときは、入っている python の yt_dlp を使う。
    """

    def __init__(self, path=None):
        self.path = path or self._find()
        self._lock = threading.Lock()
        # 画面に出す更新の状態。phase=idle/checking/updating/latest/updated/failed/skipped/off
        self.state = {"phase": "idle", "current": "", "latest": "", "error": ""}

    @staticmethod
    def app_dir():
        if getattr(sys, "frozen", False):
            return os.path.dirname(sys.executable)
        return os.path.dirname(os.path.abspath(__file__))

    @staticmethod
    def data_dir():
        """書き換える物(取ってくる道具・変換の控え)の置き場。
        Windows は本体の場所(ユーザーごとに入れるので書ける)。
        Mac の .app の中は書き換えると署名が壊れるので ~/Library/Application Support に置く。"""
        if IS_MAC and getattr(sys, "frozen", False):
            return os.path.join(os.path.expanduser("~/Library/Application Support"),
                                "VRCVideoURL")
        return YtDlp.app_dir()

    @staticmethod
    def tools_dir():
        """yt-dlp と deno の置き場。本体の隣に .exe が並ぶと、どれがアプリか分かりにくいので
        tools フォルダに分ける(2026-12-15 ユーザーの指示)。"""
        return os.path.join(YtDlp.data_dir(), "tools")

    def _find(self):
        # tools が今の置き場。本体の隣は前の版の置き場(残っていれば使う)。
        for d in (self.tools_dir(), self.app_dir()):
            cand = os.path.join(d, YTDLP_NAME)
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
        if deno.path:
            args += ["--js-runtimes", f"deno:{deno.path}"]
        args.append(url)
        r = subprocess.run(args, capture_output=True, timeout=timeout,
                           creationflags=_NO_WINDOW)
        if r.returncode != 0 or not r.stdout.strip():
            err = (r.stderr or b"").decode("utf-8", "replace").strip()
            raise RuntimeError(err.splitlines()[-1] if err else "取得に失敗")
        return json.loads(r.stdout.decode("utf-8", "replace"))

    @staticmethod
    def _get(url, accept="application/vnd.github+json", timeout=30):
        req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": accept})
        return urllib.request.urlopen(req, timeout=timeout)

    def latest_release(self):
        """最新版の (版, この機械用の yt-dlp の asset id, SHA2-256SUMS の asset id)。"""
        with self._get(YTDLP_RELEASE) as r:
            rel = json.load(r)
        ids = {a["name"]: a["id"] for a in rel.get("assets", [])}
        if YTDLP_ASSET_NAME not in ids:
            raise RuntimeError(f"最新版に {YTDLP_ASSET_NAME} が無い")
        return rel["tag_name"], ids[YTDLP_ASSET_NAME], ids.get("SHA2-256SUMS")

    def download_latest(self, log_fn=print, rel=None):
        """yt-dlp を取ってくる/入れ替える。Windows と Mac だけ(他は pip で入れる)。
        配布元の SHA2-256SUMS と一致した時だけ入れ替える(途中で切れた・別物を掴んだ時に
        壊れた物で上書きしないため)。"""
        if not YTDLP_ASSET_NAME:
            return False
        import hashlib
        try:
            tag, exe_id, sums_id = rel or self.latest_release()
            os.makedirs(self.tools_dir(), exist_ok=True)
            dest = os.path.join(self.tools_dir(), YTDLP_NAME)
            log_fn(f"yt-dlp {tag} を取得しています…")
            tmp = dest + ".new"
            h = hashlib.sha256()
            with self._get(YTDLP_ASSET.format(exe_id), "application/octet-stream",
                           timeout=180) as r, open(tmp, "wb") as f:
                while True:
                    b = r.read(1 << 16)
                    if not b:
                        break
                    h.update(b)
                    f.write(b)
            if sums_id:
                with self._get(YTDLP_ASSET.format(sums_id), "application/octet-stream") as r:
                    sums = r.read().decode("utf-8", "replace")
                want = next((ln.split()[0].lower() for ln in sums.splitlines()
                             if ln.strip().endswith(" " + YTDLP_ASSET_NAME)), None)
                if not want or want != h.hexdigest():
                    os.remove(tmp)
                    raise RuntimeError(f"取得した {YTDLP_ASSET_NAME} が配布元の値と一致しない")
            if not IS_WIN:
                os.chmod(tmp, 0o755)
            with self._lock:
                if os.path.exists(dest):
                    try:
                        os.replace(dest, dest + ".old")
                    except Exception:
                        pass
                os.replace(tmp, dest)
            self.path = dest
            log_fn(f"yt-dlp を {tag} にしました")
            return True
        except Exception as e:
            log_fn(f"yt-dlp の取得に失敗しました: {e}")
            return False

    def auto_update(self, log_fn=print):
        """起動時に裏で呼ぶ。新しい版が出ていれば入れ替える。状態は self.state に残し、
        画面(/api/status)から見えるようにする。"""
        st = self.state
        st.update(phase="checking", error="")
        try:
            cur = self.version() if self.available() else ""
            st["current"] = cur
            rel = self.latest_release()
            st["latest"] = rel[0]
            if self.path is None and os.name != "nt":
                st["phase"] = "skipped"        # pip の yt_dlp は pip で更新する
                return
            if cur and _ver_tuple(cur) >= _ver_tuple(rel[0]):
                st["phase"] = "latest"
                return
            st["phase"] = "updating"
            if self.download_latest(log_fn=log_fn, rel=rel):
                st.update(phase="updated", current=self.version())
            else:
                st.update(phase="failed", error="取得に失敗しました")
        except Exception as e:
            st.update(phase="failed", error=str(e)[:200])
            log_fn(f"yt-dlp の更新を確かめられませんでした: {e}")


def _sha256_from_sum(text):
    """deno の配布物に付く *.sha256sum(PowerShell の Get-FileHash の書式)から値を取り出す。"""
    m = re.search(r"\b([0-9A-Fa-f]{64})\b", text or "")
    return m.group(1).lower() if m else None


class Deno:
    """yt-dlp が使う JS の実行環境(deno)を用意する。

    2026-12-14 に確かめた: android_vr で取った直リンクは、動画によって(cnr=14 が付く時)
    403 で開けない。同じ動画も mweb・web_embedded で取れば開けるが、この2つは deno が
    無いと変換できない。そこで deno が無ければ、初回の起動時に裏で取ってきて tools フォルダに置く。
    取るのは無い時だけ(約 44MB あるので、yt-dlp のように毎回の更新はしない)。
    """

    def __init__(self):
        self.path = self._find()
        self._lock = threading.Lock()
        # 画面に出す状態。phase=idle/installing/ready/failed/missing
        self.state = {"phase": "ready" if self.path else "idle",
                      "version": "", "error": ""}

    @staticmethod
    def _find():
        for d in (YtDlp.tools_dir(), YtDlp.app_dir()):
            cand = os.path.join(d, DENO_NAME)
            if os.path.exists(cand):
                return cand
        return shutil.which("deno") or shutil.which("deno.exe")

    def available(self):
        return bool(self.path)

    def version(self):
        if not self.path:
            return ""
        try:
            r = subprocess.run([self.path, "--version"], capture_output=True,
                               text=True, timeout=30, creationflags=_NO_WINDOW)
            m = re.search(r"deno (\S+)", r.stdout or "")
            return m.group(1) if m else ""
        except Exception:
            return ""

    def download(self, log_fn=print):
        """最新の deno を取って tools に置く。zip と中の deno の両方を、配布元の
        SHA-256 と照合してから置く。Windows と Mac だけ(他は各自で入れる)。"""
        DENO_ZIP = _deno_zip()
        if not DENO_ZIP:
            return False
        import hashlib, io, zipfile
        with YtDlp._get(DENO_RELEASE) as r:
            rel = json.load(r)
        ids = {a["name"]: a["id"] for a in rel.get("assets", [])}
        need = [DENO_ZIP, DENO_ZIP + ".sha256sum",
                DENO_ZIP.replace(".zip", ".sha256sum")]
        if any(n not in ids for n in need):
            raise RuntimeError(f"最新版に {DENO_ZIP} が無い")
        tag = rel.get("tag_name", "")
        log_fn(f"deno {tag} を取得しています(約 44MB・初回だけ)…")
        h, buf = hashlib.sha256(), io.BytesIO()
        with YtDlp._get(DENO_ASSET.format(ids[DENO_ZIP]), "application/octet-stream",
                        timeout=300) as r:
            while True:
                b = r.read(1 << 16)
                if not b:
                    break
                h.update(b)
                buf.write(b)

        def want(name):
            with YtDlp._get(DENO_ASSET.format(ids[name]), "application/octet-stream") as r:
                v = _sha256_from_sum(r.read().decode("utf-8", "replace"))
            if not v:
                raise RuntimeError(f"{name} を読めない")
            return v

        if h.hexdigest() != want(DENO_ZIP + ".sha256sum"):
            raise RuntimeError("取得した deno の zip が配布元の値と一致しない")
        with zipfile.ZipFile(buf) as z:
            exe = z.read(DENO_NAME)
        if hashlib.sha256(exe).hexdigest() != want(DENO_ZIP.replace(".zip", ".sha256sum")):
            raise RuntimeError(f"zip の中の {DENO_NAME} が配布元の値と一致しない")
        os.makedirs(YtDlp.tools_dir(), exist_ok=True)
        dest = os.path.join(YtDlp.tools_dir(), DENO_NAME)
        tmp = dest + ".new"
        with open(tmp, "wb") as f:
            f.write(exe)
        if not IS_WIN:
            os.chmod(tmp, 0o755)
        os.replace(tmp, dest)
        self.path = dest
        log_fn(f"deno {tag} を置きました")
        return True

    def ensure(self, log_fn=print):
        """起動時に裏で呼ぶ。無ければ取ってくる。状態は self.state に残す。"""
        st = self.state
        with self._lock:
            if self.path:
                st.update(phase="ready", version=self.version(), error="")
                return
            if not _deno_zip():
                st.update(phase="missing", error="deno が見つかりません")
                return
            st.update(phase="installing", error="")
            try:
                self.download(log_fn=log_fn)
                st.update(phase="ready", version=self.version())
            except Exception as e:
                st.update(phase="failed", error=str(e)[:200])
                log_fn(f"deno を用意できませんでした: {e}")


ytdlp = YtDlp()
deno = Deno()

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
SPONSOR = "https://sut.fanbox.cc/"
STORE = "https://chromewebstore.google.com/detail/cpkkdlgpjkbkhjimbnkeonnadjnlmegm"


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
    # (取り方, 形式, deno が要るか)
    # 2026-12-14 に yt-dlp 2026.12.12 で確かめた: android_vr の直リンクは、動画によって
    # (cnr=14 が付く時)403 で開けない(試した6本中3本)。同じ動画も mweb・web_embedded で
    # 取れば開けた(4本。ただし取ってから2〜5秒たってから。READY_WAITS を参照)。
    # この2つは deno が無いと変換できない。
    # なので deno があれば mweb を先にし、取れた直リンクは先頭を少し取って確かめてから返す。
    LADDER = [
        ("mweb", "18", True),
        ("web_embedded", "18", True),
        ("android_vr", "18", False),
        ("android_vr", "best[vcodec!=none][acodec!=none][ext=mp4]", False),
        ("web", "best[vcodec!=none][acodec!=none]", True),
        ("android", "18", False),
    ]
    # この形の失敗は叩き直しても変わらないので、すぐ次の取り方へ進む
    # (YouTube への問い合わせを無駄に増やさない)
    NO_RETRY = ("format is not available", "Only images are available",
                "Sign in to confirm", "Video unavailable", "Private video")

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

    # 確かめ直す間隔(秒)。2026-12-14 に確かめた: mweb で取った直リンクのうち cnr=14 が
    # 付く物は、取った直後は 403 で、2〜5秒たつと開けるようになった(3本)。android_vr の
    # cnr=14 は2分待っても 403 のままだった。なので数秒あけて確かめ直し、それでも駄目なら
    # 次の取り方へ進む。開けると分かってから返すので、VRChat がすぐ取りに行っても間に合う。
    READY_WAITS = (0, 2, 3, 5)

    def _wait_ready(self, url):
        pf = {"ok": False, "status": 0, "error": "未確認"}
        for w in self.READY_WAITS:
            if w:
                time.sleep(w)
            pf = preflight(url)
            if pf["ok"]:
                break
        with _pf_lock:
            _pf_cache[url] = pf     # 画面に返す時にもう一度確かめないように覚える
        return pf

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

        def good(hit):
            # 再生を確かめていない古い記録(2026-12-14 より前の版が作った物)は使わない
            return hit and hit.get("_checked") and hit.get("_good_until", 0) > now

        if not fresh:
            with self._cache_lock:
                hit = self._cache.get(vid)
                if good(hit):
                    return dict(hit, cached=True)
            if self.disk:
                hit = self.disk.get(dkey)
                if good(hit):
                    with self._cache_lock:
                        self._cache[vid] = hit
                    return dict(hit, cached=True)

        with self._lock_for(vid):
            now = time.time()
            if not fresh:
                with self._cache_lock:
                    hit = self._cache.get(vid)
                    if good(hit):
                        return dict(hit, cached=True)

            watch = f"https://www.youtube.com/watch?v={vid}"
            last_err = None
            unverified = None   # 確かめられなかったが取れた物(どれも通らなかった時に返す)
            # プロキシ経由だと転送エラーで散発的に落ちる(Cloudflare WARP の
            # SOCKS5 は yt-dlp の複数接続と相性が悪く、実測で成功率約50%)。
            # 単発では落ちるが再試行すればほぼ通るので、各段を数回叩く。
            for client, fmt, needs_js in self.LADDER:
                if needs_js and not deno.available():
                    continue      # deno が無いと必ず失敗するので、YouTube に聞かない
                for _ in range(self.attempts):
                    try:
                        info = self._extract(watch, client, fmt)
                    except Exception as e:
                        # 転送エラーはプロキシ由来のことが多い → 同じ段を叩き直す
                        last_err = f"{client}: {e}"
                        log.debug("ladder step failed: %s", last_err)
                        if any(s in str(e) for s in self.NO_RETRY):
                            break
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
                    # 取れた直リンクが本当に開けるかを、先頭を少しだけ取って確かめる。
                    # 開けなければ(403 など)次の取り方へ進む。
                    pf = self._wait_ready(url)
                    if not pf["ok"]:
                        last_err = f"{client}: 再生を確かめられない({pf.get('status') or pf.get('error', '')})"
                        log.info("resolved %s via %s but preflight failed: %s",
                                 vid, client, pf.get("status") or pf.get("error"))
                        if unverified is None:
                            unverified = rec
                        break
                    rec["_checked"] = True
                    with self._cache_lock:
                        self._cache[vid] = rec
                    if self.disk:
                        self.disk.put(dkey, rec)
                    log.info("resolved %s via %s itag=%s", vid, client, rec["itag"])
                    return dict(rec, cached=False)

            if unverified is not None:
                # どの取り方でも確かめられなかった。取れた物は返す(画面には「再生を
                # 確かめられませんでした」と出る)。次の要求では取り直すので、覚えない。
                return dict(unverified, cached=False)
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
<title>VRChat 動画URL変換 アプリ版</title>
<link rel="icon" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'><text y='13' font-size='13'>&#127916;</text></svg>">
<style>
*{box-sizing:border-box;margin:0;padding:0}

/* ── トークン ──
   アプリ版は暖色に振る。Web 版(青緑)と並べても一目で別物と分かるように。
   Web 版の「アプリ版」の欄と同じ琥珀色を主の色にして、案内とつながるようにする */
:root{
  --ground:#eeebe6;
  --raise:#ffffff;
  --inset:#e4dfd7;
  --ink:#1d1810;
  --ink-2:#675e51;
  --rule:#d3ccc1;
  --go:#8a5a10;  --go-ink:#ffffff;
  --ok:#2f6b34;  --bad:#a3372a;  --warn:#8a5a10;
  --focus:#8a5a10;

  --s1:4px; --s2:8px; --s3:12px; --s4:16px; --s5:24px; --s6:36px; --s7:56px;
  --sans:"Yu Gothic UI","Hiragino Sans","Hiragino Kaku Gothic ProN",Meiryo,system-ui,sans-serif;
  --mono:ui-monospace,"Cascadia Mono",Consolas,"BIZ UDGothic",monospace;
}
@media (prefers-color-scheme: dark){
  :root:not([data-theme="light"]){
    --ground:#191612; --raise:#231f19; --inset:#12100d;
    --ink:#eee9e1; --ink-2:#a59c8e; --rule:#3a342b;
    --go:#e0a94a; --go-ink:#1f1405;
    --ok:#6fc07a; --bad:#f08573; --warn:#e0a94a; --focus:#e0a94a;
  }
}
:root[data-theme="dark"]{
  --ground:#191612; --raise:#231f19; --inset:#12100d;
  --ink:#eee9e1; --ink-2:#a59c8e; --rule:#3a342b;
  --go:#e0a94a; --go-ink:#1f1405;
  --ok:#6fc07a; --bad:#f08573; --warn:#e0a94a; --focus:#e0a94a;
}

html{color-scheme:light dark}
body{background:var(--ground);color:var(--ink);font-family:var(--sans);
  font-size:16px;line-height:1.7;-webkit-font-smoothing:antialiased}
:where(a,button,input,summary):focus-visible{outline:2px solid var(--focus);
  outline-offset:2px;border-radius:4px}

.page{max-width:52rem;margin:0 auto;padding:var(--s5) var(--s5) var(--s7);
  display:flex;flex-direction:column;gap:var(--s6)}

/* ── 見出し帯: 名前・「アプリ版」・明暗 ── */
.top{display:flex;align-items:center;gap:var(--s3);flex-wrap:nowrap}
.top b{font-weight:700;font-size:.95rem;white-space:nowrap}
.badge{font-size:.72rem;font-weight:700;padding:1px var(--s3);border-radius:99px;
  background:var(--go);color:var(--go-ink);white-space:nowrap}
.top .grow{flex:1}
#theme{flex:none;font:inherit;font-size:.75rem;padding:3px var(--s3);cursor:pointer;
  border:1px solid var(--rule);border-radius:99px;background:transparent;
  color:var(--ink-2);white-space:nowrap}
#theme:hover{border-color:var(--go);color:var(--go)}

/* ── 状態の帯: このアプリが今どうなっているか ── */
.status{display:grid;grid-template-columns:auto 1fr;gap:var(--s1) var(--s3);
  align-items:baseline;padding:var(--s3) var(--s4);border:1px solid var(--rule);
  border-radius:10px;background:var(--inset);font-size:.85rem}
.status .k{font-weight:700;color:var(--ink-2);white-space:nowrap}
.status .v{display:flex;gap:var(--s2);align-items:baseline;min-width:0}
.dot{flex:none;width:.6rem;height:.6rem;border-radius:99px;background:var(--ink-2);
  transform:translateY(-.05rem)}
.dot.ok{background:var(--ok)} .dot.warn{background:var(--warn)} .dot.bad{background:var(--bad)}
.dot.busy{background:var(--go);animation:pulse 1s ease-in-out infinite}
@keyframes pulse{50%{opacity:.3}}
.status details{grid-column:2;font-size:.8rem;color:var(--ink-2)}
.status summary{cursor:pointer;color:var(--go);font-weight:700}
.about{margin-top:var(--s2);display:flex;flex-direction:column;gap:var(--s2);
  color:var(--ink-2);line-height:1.65}
.about b{color:var(--ink)}
.about dl{display:grid;grid-template-columns:auto 1fr;gap:var(--s1) var(--s3)}
.about dt{font-weight:700;color:var(--ink);white-space:nowrap}
@media (max-width:560px){.about dl{grid-template-columns:1fr}.about dd{margin-bottom:var(--s1)}}
.status pre{font-family:var(--mono);font-size:.75rem;white-space:pre-wrap;color:var(--ink);
  background:var(--raise);border:1px solid var(--rule);border-radius:6px;padding:var(--s2) var(--s3)}

/* ── 頼む ── */
.ask{display:flex;flex-direction:column;gap:var(--s4)}
h1{font-weight:900;font-size:clamp(1.6rem,4.2vw,2.3rem);line-height:1.35}
h1 .p{display:inline-block}
.entry{display:flex;gap:var(--s2)}
#in{flex:1;min-width:0;font:inherit;font-size:1.05rem;padding:var(--s4);
  border:2.5px solid var(--ink);border-radius:8px;background:var(--raise);color:var(--ink)}
#in::placeholder{color:var(--ink-2);opacity:.7}
#in:focus{outline:none;border-color:var(--go);
  box-shadow:0 0 0 4px color-mix(in srgb,var(--go) 25%,transparent)}
#paste{flex:none;font:inherit;font-weight:700;padding:0 var(--s5);cursor:pointer;
  border:0;border-radius:8px;background:var(--go);color:var(--go-ink)}
#paste:hover{filter:brightness(1.1)}
.err{font-size:.88rem;color:var(--bad)}

/* ── 答え ── */
.result{display:flex;flex-direction:column;gap:var(--s3)}
.eyebrow{font-weight:700;font-size:.78rem;letter-spacing:.08em;color:var(--ink-2)}
.slab{background:var(--raise);border:1px solid var(--rule);border-radius:10px;
  padding:var(--s5);display:flex;flex-direction:column;gap:var(--s4);
  box-shadow:0 1px 1px rgba(29,24,16,.04),0 14px 34px -20px rgba(29,24,16,.45)}
.clip{display:flex;gap:var(--s4);align-items:center}
.clip img{width:132px;height:74px;object-fit:cover;flex:none;border-radius:6px;background:var(--inset)}
.clip div{min-width:0}
.clip b{display:block;font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.clip small{display:block;font-size:.8rem;color:var(--ink-2)}
/* 今どの段階か。待ち時間が長いので、何をしているかを出す */
.work{display:flex;gap:var(--s3);align-items:center;font-size:.9rem;color:var(--ink-2)}
.work i{flex:none;width:1rem;height:1rem;border-radius:99px;border:2px solid var(--rule);
  border-top-color:var(--go);animation:spin .8s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}
/* どちらの道で作った URL か。ここが一番大事な違いなので、色と言葉の両方で示す */
.route{display:flex;flex-direction:column;gap:var(--s1);padding:var(--s3) var(--s4);
  border-radius:8px;border-left:4px solid var(--ok);
  background:color-mix(in srgb,var(--ok) 8%,transparent)}
.route.own{border-left-color:var(--go);background:color-mix(in srgb,var(--go) 9%,transparent)}
.route b{font-weight:700}
.route span{font-size:.85rem;color:var(--ink-2)}
.pickrow{display:flex;flex-wrap:wrap;align-items:center;gap:var(--s2) var(--s3)}
.pickrow>span{font-size:.85rem;color:var(--ink-2)}
.pick{display:inline-flex;gap:var(--s1)}
.pick button{font:inherit;font-size:.85rem;padding:var(--s2) var(--s4);cursor:pointer;
  border:1.5px solid var(--rule);background:transparent;color:var(--ink-2);
  white-space:nowrap;border-radius:6px}
.pick button[aria-pressed="true"]{border-color:var(--go);color:var(--go);font-weight:700;
  background:color-mix(in srgb,var(--go) 8%,transparent)}
.take{display:flex;gap:var(--s2)}
.take input{flex:1;min-width:0;font-family:var(--mono);font-size:.78rem;padding:var(--s3);
  border:1px solid var(--rule);border-radius:6px;background:var(--inset);color:var(--ink)}
.take button{flex:none;font:inherit;font-weight:700;padding:var(--s3) var(--s5);cursor:pointer;
  border:0;border-radius:6px;background:var(--go);color:var(--go-ink);white-space:nowrap}
.take button:hover{filter:brightness(1.1)}
.meta{display:flex;flex-wrap:wrap;align-items:center;gap:var(--s2) var(--s4)}
.chip{font-size:.8rem;font-weight:500;padding:2px var(--s3);border-radius:99px;
  font-variant-numeric:tabular-nums}
.chip.good{color:var(--ok);background:color-mix(in srgb,var(--ok) 12%,transparent)}
.chip.warn{color:var(--bad);background:color-mix(in srgb,var(--bad) 12%,transparent)}
.again{margin-left:auto;font:inherit;font-size:.82rem;font-weight:700;cursor:pointer;
  padding:var(--s1) var(--s4);border:1.5px solid var(--go);border-radius:6px;
  background:transparent;color:var(--go)}
.again:hover{background:var(--go);color:var(--go-ink)}
.ipnote{font-size:.82rem;color:var(--ink-2);padding-top:var(--s3);border-top:1px dashed var(--rule)}
.ipnote b{color:var(--ink)}
.ipnote a{color:var(--go);font-weight:700}

/* ── 流れないときは ── */
.help{display:flex;flex-direction:column;gap:var(--s3)}
.help h2{font-weight:700;font-size:1.15rem}
.checks{list-style:none;display:flex;flex-direction:column;gap:var(--s3);counter-reset:c}
.checks li{display:grid;grid-template-columns:auto 1fr;column-gap:var(--s3);counter-increment:c}
.checks li::before{content:counter(c);grid-row:span 2;width:1.6rem;height:1.6rem;
  margin-top:.1rem;border-radius:99px;border:1.5px solid var(--rule);display:grid;
  place-items:center;font-size:.78rem;font-weight:700;color:var(--ink-2)}
.checks b{font-weight:700}
.checks span{font-size:.85rem;color:var(--ink-2)}

footer{border-top:1px solid var(--rule);padding-top:var(--s4);display:flex;flex-wrap:wrap;
  gap:var(--s2) var(--s5);align-items:baseline;font-size:.8rem;color:var(--ink-2)}
footer a{color:var(--ink-2);text-decoration:none;border-bottom:1px solid var(--rule)}
footer a:hover{color:var(--go);border-color:var(--go)}
footer .grow{flex:1 1 auto;white-space:nowrap}
footer small{display:block;width:100%;font-size:.75rem;opacity:.8}
@media (max-width:560px){footer .grow{flex-basis:100%}}

#toast{position:fixed;left:50%;bottom:var(--s5);transform:translate(-50%,10px);
  background:var(--ink);color:var(--ground);font-weight:700;font-size:.85rem;
  padding:var(--s3) var(--s5);border-radius:99px;opacity:0;pointer-events:none;
  transition:opacity .18s,transform .18s;z-index:9}
#toast.on{opacity:1;transform:translate(-50%,0)}
.hide{display:none!important}
@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
</style>
</head>
<body>
<div class="page">

<div class="top">
  <b>VRChat 動画URL変換</b>
  <span class="badge">アプリ版</span>
  <span class="grow"></span>
  <button id="theme" type="button" title="明るさを切り替える"></button>
</div>

<div class="status" aria-live="polite">
  <span class="k">yt-dlp</span>
  <span class="v"><i class="dot busy" id="ydot"></i><span id="ytxt">確かめています…</span></span>
  <span class="k">deno</span>
  <span class="v"><i class="dot busy" id="jdot"></i><span id="jtxt">確かめています…</span></span>
  <span class="k">通信</span>
  <span class="v"><i class="dot" id="ndot"></i><span id="ntxt">確かめています…</span></span>
  <details class="hide" id="hidehow">
    <summary>IP アドレスについて</summary>
    <div class="about">
      <p>IP アドレスは、インターネット上の住所のような番号です。ふだん Web サイトを見るだけでも、相手のサイトには毎回伝わっています。<b>知られても、大きな危険はほとんどありません。</b></p>
      <dl>
        <dt>分かること</dt><dd>国、契約している回線の会社、おおまかな地域(外れることも多い)</dd>
        <dt>分からないこと</dt><dd>住所・名前・電話番号など、あなた個人を特定できること</dd>
        <dt>起こりうること</dt><dd>まれに、回線へ大量の通信を送りつける嫌がらせの的になることがあります。ほとんどの人には関係ありません。</dd>
      </dl>
      <p>それでも気になる場合は、隠すこともできます。Cloudflare WARP(無料)を proxy モードで動かすと、このアプリが自動で見つけて使います。</p>
      <pre>winget install --id Cloudflare.CloudflareWARP
warp-cli registration new
warp-cli mode proxy
warp-cli proxy port 40000
warp-cli connect</pre>
      <p>動かしたら、このアプリを起動し直してください。</p>
    </div>
  </details>
</div>

<section class="ask">
  <h1><span class="p">流したい動画の</span><span class="p">URLを貼ってください</span></h1>
  <div class="entry">
    <input id="in" placeholder="https://www.youtube.com/watch?v=..." autocomplete="off" spellcheck="false" autofocus>
    <button id="paste" type="button">貼り付け</button>
  </div>
  <p class="err hide" id="err"></p>
</section>

<section class="result hide" id="result">
  <div class="slab">
    <div class="clip">
      <img id="thumb" alt="">
      <div><b id="title"></b><small id="sub"></small></div>
    </div>

    <div class="work" id="work"><i></i><span id="worktxt"></span></div>

    <div id="answer" class="hide" style="display:flex;flex-direction:column;gap:var(--s4)">
      <div class="route" id="route"><b id="routeT"></b><span id="routeS"></span></div>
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
      <div class="meta">
        <span class="chip" id="chip"></span>
        <button class="again hide" id="again" type="button">作り直す</button>
      </div>
      <p class="ipnote hide" id="ipnote"><b>この URL には、あなたの回線の IP アドレスが入っています。</b>
        同じインスタンスの人が URL 欄や履歴で見られますが、住所や名前が分かるものではありません。
        くわしくは <a href="#hidehow" id="ipmore">IP アドレスについて</a>。</p>
    </div>
  </div>
</section>

<section class="help">
  <h2>流れないときは</h2>
  <ol class="checks">
    <li><b>このパソコンで作った URL は、約6時間で使えなくなります</b>
      <span>流れなくなったら「作り直す」を押して、もう一度貼ってください。</span></li>
    <li><b>「再生を確かめられませんでした」と出る動画</b>
      <span>YouTube の仕組みが変わったのかもしれません。アプリを起動し直すと、yt-dlp の新しい版が出ていないか確かめて、あれば入れ替えます。</span></li>
  </ol>
</section>

<footer>
  <span class="grow">作った人 <a href="__CONTACT__" target="_blank" rel="noopener">__CONTACTNAME__</a></span>
  <a href="__SOURCE__" target="_blank" rel="noopener">ソース</a>
  <a href="__COFFEE__" target="_blank" rel="noopener">支援</a>
  <small>VRChat 社・YouTube とは関係のない、個人が作った道具です。動画の権利は各権利者に帰属します。</small>
</footer>

</div>
<div id="toast"></div>

<script>
const GW="__GATEWAY__", KS="__KSYNC__";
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
const ksyncUrl=id=>{const b=KS+"https://www.youtube.com/watch?v="+id;
  return kMode==="gw"? GW+b : b;};
/* このパソコンで作った直リンクをカラオケワールド用にする。r.0cm.org は ?url= の中身を1回ほどいて
   転送し、「&」から後ろは自分あての指定として読む。そこで「%」→「%25」、「&」→「%26」に置き換えて
   渡すと、ほどいた時にちょうど元のリンクに戻る(2026-12-15 カラオケワールドで流れた形)。
   「%」を先に置き換える(逆だと「%26」の「%」まで置き換わる)。「+」「#」も念のため置き換える */
const gwWrap=u=>GW+u.replace(/%/g,"%25").replace(/&/g,"%26").replace(/\+/g,"%2B").replace(/#/g,"%23");
const ownUrl=d=>kMode==="gw"? gwWrap(d) : d;

function toast(t){const e=$("toast");e.textContent=t;e.classList.add("on");
  clearTimeout(e._t);e._t=setTimeout(()=>e.classList.remove("on"),1500);}
async function copy(v,btn){
  if(!v) return;
  // 専用の窓の中では、アプリ本体がクリップボードに書く(窓の中では、変換が終わった後の
  // 自動コピーが黙って失敗することがあるため)
  const api=window.pywebview&&window.pywebview.api;
  try{ if(api&&api.copy){ if(!(await api.copy(v))) throw new Error("copy"); }
       else await navigator.clipboard.writeText(v); }
  catch(e){ const i=document.createElement("textarea");i.value=v;document.body.append(i);
            i.select();document.execCommand("copy");i.remove(); }
  if(btn){const t=btn.textContent;btn.textContent="コピーした";
          setTimeout(()=>{btn.textContent=t;},1200);}
  toast("コピーしました");
}
function fail(t){$("err").textContent=t;$("err").classList.remove("hide");
  $("result").classList.add("hide"); cur=null;}
function working(t){$("worktxt").textContent=t;$("work").classList.remove("hide");
  $("answer").classList.add("hide");}

/* ── 状態の帯 ── */
let proxied=false;
async function status(){
  try{
    const s=await (await fetch("/api/status")).json(), y=s.ytdlp||{};
    proxied=!!s.proxied;
    const d=$("ydot"), t=$("ytxt");
    const ph={checking:["busy","新しい版が出ていないか確かめています…"],
      updating:["busy",(y.latest||"新しい版")+" に入れ替えています…"],
      latest:["ok",(y.current||"")+"(最新)"],
      updated:["ok",(y.current||"")+" に入れ替えました(最新)"],
      failed:["warn",(y.current?y.current+" のまま。":"")+"新しい版を確かめられませんでした"],
      skipped:["ok",(y.current||"")],
      off:["ok",(y.current||"")+"(自動の更新は切ってあります)"],
      idle:["busy","確かめています…"]}[y.phase]||["busy","確かめています…"];
    d.className="dot "+ph[0]; t.textContent=ph[1];
    const j=s.deno||{};
    const jp={installing:["busy","取得しています(約 44MB・初回だけ)…"],
      ready:["ok",(j.version||"")+"(用意できています)"],
      failed:["warn","取得できませんでした。一部の動画は変換できないことがあります"],
      missing:["warn","見つかりません。一部の動画は変換できないことがあります"],
      idle:["busy","確かめています…"]}[j.phase]||["busy","確かめています…"];
    $("jdot").className="dot "+jp[0]; $("jtxt").textContent=jp[1];
    $("ndot").className="dot"+(proxied?" ok":"");
    $("ntxt").textContent=proxied
      ? "WARP などのプロキシを通しています。このパソコンで作った URL に、あなたの IP は入りません"
      : "直接つないでいます。このパソコンで作った URL には、あなたの IP アドレスが入ります";
    $("hidehow").classList.toggle("hide",proxied);
    if(s.ready===false||["checking","updating","idle"].includes(y.phase)||["installing","idle"].includes(j.phase))
      setTimeout(status,2000);
  }catch(e){ setTimeout(status,3000); }
}
status();

/* ── 変換 ──
   1. 動画の名前とサムネイルを出す
   2. 変換サービスで流せるか確かめる(流せるならそれを使う。あなたの IP は入らない)
   3. 流せない時だけ、このパソコンの yt-dlp で変換する */
async function run(raw){
  const id=pick(raw);
  $("err").classList.add("hide");
  if(!id){ $("result").classList.add("hide");
    if(raw.trim()) fail("YouTube のリンクが見つかりません。アドレスをそのまま貼ってください。");
    return; }
  // 貼り付けと入力の両方から同じ動画で呼ばれることがある。同じ動画なら2度目は何もしない
  // (変換サービスや YouTube への問い合わせを重ねない)。作り直しは「作り直す」で行う
  if(cur && cur.id===id) return;
  const my=++seq;
  cur={id};
  $("result").classList.remove("hide");
  $("thumb").src="https://i.ytimg.com/vi/"+id+"/mqdefault.jpg";
  $("title").textContent="読み込み中…"; $("sub").textContent="";
  fetch("https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v="+id+"&format=json")
    .then(r=>r.ok?r.json():null).then(j=>{ if(my!==seq||!j) return;
      $("title").textContent=j.title; $("title").title=j.title; $("sub").textContent=j.author_name||""; })
    .catch(()=>{});

  working("変換サービスで流せるか確かめています…(初めての動画は 10〜15 秒かかります)");
  let k=null;
  try{ k=await (await fetch("/api/ksync?v="+id)).json(); }catch(e){}
  if(my!==seq) return;
  if(k && k.ok){ showKsync(); return; }
  cur.why = k && k.reason==="ru"
    ? "ロシアで配信が止められている動画なので、このパソコンで変換しました。"
    : "変換サービスが今この動画を変換できなかったので、このパソコンで変換しました。";
  await own(false, my);
}

function showKsync(){
  cur.route="ksync";
  $("route").className="route";
  $("routeT").textContent="変換サービスの URL";
  $("routeS").textContent="流せることを確かめました。あなたの IP アドレスは入りません。";
  $("pickrow").classList.remove("hide");
  $("url").value=ksyncUrl(cur.id);
  $("chip").className="chip hide"; $("again").classList.add("hide");
  $("ipnote").classList.add("hide");
  done();
}

async function own(fresh, my){
  working(fresh ? "このパソコンで作り直しています…" : "このパソコンで変換しています…");
  let j=null;
  try{ j=await (await fetch("/api/resolve?v="+cur.id+(fresh?"&fresh=1":""))).json(); }
  catch(e){ j={ok:false,error:e.message}; }
  if(my!==seq) return;
  if(!j.ok){ fail("変換できませんでした: "+(j.error||"")); return; }
  cur.route="own";
  if(j.title){ $("title").textContent=j.title; $("title").title=j.title; }
  $("sub").textContent=[j.uploader, j.duration?hms(j.duration):""].filter(Boolean).join(" · ");
  $("route").className="route own";
  $("routeT").textContent="このパソコンで作った URL";
  $("routeS").textContent=cur.why||"このパソコンで変換しました。";
  $("pickrow").classList.remove("hide");
  cur.direct=j.direct_url||"";
  $("url").value=ownUrl(cur.direct);
  $("chip").className="chip "+(j.preflight_ok?"good":"warn");
  $("chip").textContent=(j.preflight_ok?"再生できることを確かめました":"再生を確かめられませんでした")+" · "+remain(j.expires_at);
  $("again").classList.remove("hide");
  $("ipnote").classList.toggle("hide", !!j.proxied);
  done();
}

function done(){
  $("work").classList.add("hide"); $("answer").classList.remove("hide");
  copy($("url").value);
}

/* 明暗の切替。初回は OS の設定に従い、押した後はその選択を覚える */
const T=$("theme");
function applyTheme(v){
  if(v) document.documentElement.setAttribute("data-theme",v);
  else document.documentElement.removeAttribute("data-theme");
  const dark = v ? v==="dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  T.textContent = dark ? "◑ 明るく" : "◐ 暗く";
}
applyTheme(localStorage.getItem("theme"));
T.onclick=()=>{
  const now=document.documentElement.getAttribute("data-theme")
    || (matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light");
  const next=now==="dark"?"light":"dark";
  localStorage.setItem("theme",next); applyTheme(next);
};

$("copy").onclick=()=>copy($("url").value,$("copy"));
$("again").onclick=()=>{ if(cur) own(true, seq); };
$("ipmore").onclick=e=>{ e.preventDefault(); const d=$("hidehow"); d.open=true;
  d.scrollIntoView({behavior:"smooth",block:"start"}); };
const markPick=()=>$("pick").querySelectorAll("button").forEach(b=>
  b.setAttribute("aria-pressed", String(b.dataset.v===kMode)));
$("pick").querySelectorAll("button").forEach(b=>b.onclick=()=>{
  kMode=b.dataset.v; localStorage.setItem("kmode",kMode); markPick();
  if(cur&&cur.route==="ksync"){ $("url").value=ksyncUrl(cur.id); copy($("url").value); }
  if(cur&&cur.route==="own"&&cur.direct){ $("url").value=ownUrl(cur.direct); copy($("url").value); }
});
markPick();
$("paste").onclick=async()=>{
  // 専用の窓の中では、アプリ本体がクリップボードを読む(窓の中の読み取りは許可の確認が出るため)
  const api=window.pywebview&&window.pywebview.api;
  try{ const t=(api&&api.paste)? await api.paste() : await navigator.clipboard.readText();
       $("in").value=t; run(t); }
  catch(e){ $("in").focus();
    fail("クリップボードを読めませんでした。"+(/Mac/.test(navigator.platform)?"⌘V":"Ctrl+V")+" で貼ってください。"); }
};
let timer;
$("in").addEventListener("input",e=>{clearTimeout(timer);const v=e.target.value;
  timer=setTimeout(()=>run(v),320);});
$("in").addEventListener("paste",()=>setTimeout(()=>run($("in").value),0));
$("in").addEventListener("focus",e=>e.target.select());
$("url").addEventListener("focus",e=>e.target.select());
</script>
</body>
</html>
"""


# 起動の準備(プロキシ探し・変換の控えの読み込みなど)が済んだ印。窓はこれを待たずに先に出し、
# 変換の問い合わせだけを準備が済むまで待たせる(2026-12-15: 窓が出るまで 8〜10 秒かかっていた)。
_READY = threading.Event()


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

        if path.startswith(("/api/resolve", "/api/ksync", "/api/stats", "/v/"))                 and not _READY.wait(90):
            return self._json(503, {"ok": False,
                                    "error": "準備中です。少し待ってからもう一度試してください"})

        if path in ("/", "/index.html"):
            html = INDEX_HTML
            for k, v in {"__GATEWAY__": self.gateway, "__KSYNC__": KSYNC,
                         "__APPURL__": REPO + "/releases",
                         "__CONTACT__": PROFILE, "__CONTACTNAME__": "GitHub",
                         "__SOURCE__": REPO,
                         "__COFFEE__": SPONSOR, "__STORE__": STORE}.items():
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

        if path == "/api/status":
            return self._json(200, {"ytdlp": dict(ytdlp.state),
                                    "deno": dict(deno.state),
                                    "window": _WINDOW is not None,
                                    "ready": _READY.is_set(),
                                    "proxied": self.proxied,
                                    "has_proxy": bool(self.res_proxy)})

        if path == "/api/show":
            # 2回目に起動された時に呼ばれ、前から動いている方の窓を前に出す。
            # 同じパソコンからの呼び出しだけ受ける。
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return self._json(403, {"ok": False})
            return self._json(200, {"ok": True, "window": _show_window()})

        if path == "/api/ksync":
            # 画面は先にここを聞き、変換サービスで流せるならそれを使う(yt-dlp を動かさない)。
            # ロシアで止められている動画は変換サービスでは必ず失敗するので、聞かずに返す。
            vid = extract_id((qs.get("v") or [""])[0])
            if not vid:
                return self._json(400, {"ok": False, "error": "動画IDを読み取れません"})
            geo = geo_check(vid)
            if geo.get("known") and geo.get("ru") is False:
                r = {"ok": False, "reason": "ru"}
            else:
                r = ksync_check(vid)
                r["reason"] = "ok" if r.get("ok") else "ksync"
                r.pop("ip", None)
            r["geo"] = geo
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


class AppServer(ThreadingHTTPServer):
    """Windows では、他のプログラムが使っている番号に重ねて立てない。

    Python の HTTPServer は SO_REUSEADDR を付けるので、Windows では既に使われている番号にも
    立ってしまい、2つのアプリが要求を取り合う(2026-12-14: 古い版の exe が 8080 番に残って
    いて、新しい版の画面の問い合わせの一部が古い版に届き、「確かめています…」のまま止まった)。
    """
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # HTTPServer.server_bind は自分の名前を DNS に問い合わせる(socket.getfqdn)。
        # Mac の .app では、ここで 35 秒待たされた(2026-12-15)。名前は使わないので問い合わせない。
        import socketserver
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name, self.server_port = host, port


def _is_this_app(port):
    """その番号で動いているのが、今の版のこのアプリか。窓で開く版(2.0)から status に
    "window" がある。それより前の版(ブラウザで開く版)は別の物として扱い、次の番号で立てる。"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=3) as r:
            return "window" in json.load(r)
    except Exception:
        return False


def _open_browser(host, port):
    host = "127.0.0.1" if host in ("0.0.0.0", "") else host
    try:
        import webbrowser
        webbrowser.open(f"http://{host}:{port}/")
    except Exception:
        pass


# ── 専用の窓(2026-12-15 ユーザーの指示: アプリなのにブラウザが開くのは分かりにくい) ──
# 窓は pywebview(Windows に入っている Edge の WebView2)で開く。窓を閉じるとアプリも終わる。
APP_TITLE = "VRChat 動画URL変換"
# タスクバーの束ね方。インストーラーが作るショートカットにも同じ値を付けるので、
# タスクバーにピン留めした物と、動いている窓が1つのアイコンにまとまる。
APP_USER_MODEL_ID = "suto648.VRCVideoURL"
_WINDOW = None      # 開いている専用の窓。ブラウザで開いている時は None


def _set_app_user_model_id():
    if os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def _show_window():
    """開いている専用の窓を前に出す。窓が無ければ False。"""
    w = _WINDOW
    if w is None:
        return False
    try:
        w.restore()          # 最小化されていたら戻す
        w.show()
        # Windows は、裏のプログラムが窓を前に出すのを止めることがある。
        # 一瞬だけ最前面にして前に出す。
        w.on_top = True
        w.on_top = False
        if IS_MAC:
            try:
                from AppKit import NSApp
                from PyObjCTools import AppHelper
                AppHelper.callAfter(lambda: NSApp.activateIgnoringOtherApps_(True))
            except Exception:
                pass
        return True
    except Exception as e:
        log.debug("窓を前に出せませんでした: %s", e)
        return False


def _bring_existing(host, port):
    """2回目に起動された時: 動いている方の窓を前に出す。窓が無い(ブラウザで使っている)なら
    ブラウザで開く。"""
    if IS_WIN:
        try:
            import ctypes
            ctypes.windll.user32.AllowSetForegroundWindow(-1)   # 前に出すのを許す
        except Exception:
            pass
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/show", timeout=5) as r:
            if json.load(r).get("window"):
                return
    except Exception:
        pass
    _open_browser(host, port)


def _work_area():
    """画面の使える広さ(論理の大きさ)。分からなければ None。"""
    try:
        if IS_WIN:
            import ctypes
            import ctypes.wintypes as wt
            r = wt.RECT()
            ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)  # SPI_GETWORKAREA
            f = 96 / (ctypes.windll.user32.GetDpiForSystem() or 96)
            return int((r.right - r.left) * f), int((r.bottom - r.top) * f)
        if IS_MAC:
            from AppKit import NSScreen
            fr = NSScreen.mainScreen().visibleFrame()
            return int(fr.size.width), int(fr.size.height)
    except Exception:
        pass
    return None


def _system_dark():
    try:
        if IS_WIN:
            import winreg
            k = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                               r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
        if IS_MAC:
            r = subprocess.run(["defaults", "read", "-g", "AppleInterfaceStyle"],
                               capture_output=True, text=True, timeout=5)
            return "Dark" in (r.stdout or "")
    except Exception:
        pass
    return False


def _win_clipboard_open():
    import ctypes
    for _ in range(10):              # 他のプログラムが開いている間は少し待つ
        if ctypes.windll.user32.OpenClipboard(None):
            return True
        time.sleep(0.05)
    return False


def _read_clipboard():
    """クリップボードの文字を読む。読めなければ空。"""
    if IS_MAC:
        try:
            from AppKit import NSPasteboard, NSPasteboardTypeString
            return (NSPasteboard.generalPasteboard().stringForType_(NSPasteboardTypeString)
                    or "")[:4000]
        except Exception:
            return ""
    if not IS_WIN:
        return ""
    import ctypes
    from ctypes import wintypes
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    u.GetClipboardData.restype = wintypes.HANDLE
    k.GlobalLock.restype = wintypes.LPVOID
    k.GlobalLock.argtypes = [wintypes.HGLOBAL]
    k.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    if not _win_clipboard_open():
        return ""
    try:
        h = u.GetClipboardData(13)   # CF_UNICODETEXT
        p = k.GlobalLock(h) if h else None
        if not p:
            return ""
        try:
            return ctypes.wstring_at(p)[:4000]
        finally:
            k.GlobalUnlock(h)
    finally:
        u.CloseClipboard()


def _write_clipboard(text):
    """クリップボードに文字を書く。書けたら True。"""
    text = text or ""
    if IS_MAC:
        try:
            from AppKit import NSPasteboard, NSPasteboardTypeString
            pb = NSPasteboard.generalPasteboard()
            pb.clearContents()
            return bool(pb.setString_forType_(text, NSPasteboardTypeString))
        except Exception:
            return False
    if not IS_WIN:
        return False
    import ctypes
    from ctypes import wintypes
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    k.GlobalAlloc.restype = wintypes.HGLOBAL
    k.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    k.GlobalLock.restype = wintypes.LPVOID
    k.GlobalLock.argtypes = [wintypes.HGLOBAL]
    k.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    k.GlobalFree.argtypes = [wintypes.HGLOBAL]
    u.SetClipboardData.restype = wintypes.HANDLE
    u.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    data = text.encode("utf-16-le") + b"\x00\x00"
    h = k.GlobalAlloc(0x0002, len(data))          # GMEM_MOVEABLE
    if not h:
        return False
    p = k.GlobalLock(h)
    if not p:
        k.GlobalFree(h)
        return False
    ctypes.memmove(p, data, len(data))
    k.GlobalUnlock(h)
    if not _win_clipboard_open():
        k.GlobalFree(h)
        return False
    try:
        u.EmptyClipboard()
        if not u.SetClipboardData(13, h):         # CF_UNICODETEXT。成功したら h は Windows の物
            k.GlobalFree(h)
            return False
        return True
    finally:
        u.CloseClipboard()


class _WindowApi:
    """窓の中の画面から呼べるもの(window.pywebview.api)。
    窓の中(WebView2・Mac の WebKit)では、ページからのクリップボードの読み書きに許可の確認が
    出たり、変換が終わった後の自動コピーが黙って失敗したりするので、本体が読み書きする。"""

    def paste(self):
        return _read_clipboard()

    def copy(self, text):
        return _write_clipboard(text)


def _run_window(port):
    """専用の窓で画面を開き、窓が閉じられるまで待つ。窓を開けなければ False を返す。"""
    global _WINDOW
    try:
        import webview
        if IS_WIN:
            # WebView2 が無いと pywebview は古い IE の部品に落ちる。それなら使わない。
            from webview.platforms import winforms as _wf
            if not getattr(_wf, "is_chromium", False):
                log.warning("WebView2 が見つかりません")
                return False
    except Exception as e:
        log.warning("専用の窓の部品を読めません: %s", e)
        return False
    w, h = 800, 880
    area = _work_area()
    if area:
        w, h = min(w, area[0] - 40), min(h, area[1] - 40)
    # localStorage(ワールドの選び分けなど)を次の起動にも残す置き場
    if IS_WIN:
        store = os.path.join(os.environ.get("LOCALAPPDATA") or YtDlp.app_dir(),
                             "VRCVideoURL", "webview")
    else:
        store = os.path.join(YtDlp.data_dir(), "webview")
    # exe・.app の時は、そのアイコンがそのまま窓とタスクバー(Dock)に出る。
    # ソースから動かす時だけ渡す。
    icon = os.path.join(YtDlp.app_dir(), "installer", "app.ico")
    icon = icon if (not getattr(sys, "frozen", False) and os.path.isfile(icon)) else None
    try:
        _WINDOW = webview.create_window(
            APP_TITLE, f"http://127.0.0.1:{port}/", width=w, height=h,
            min_size=(400, 480), text_select=True, js_api=_WindowApi(),
            background_color="#191612" if _system_dark() else "#eeebe6")
        webview.start(private_mode=False, storage_path=store, icon=icon)
        return True
    except Exception as e:
        log.warning("専用の窓を開けませんでした: %s", e)
        return False
    finally:
        _WINDOW = None


def _seed_tools():
    """Mac の .app には yt-dlp を同梱してある(.app の中は書き換えられない)。
    初回に、書き換えられる tools フォルダへ写す。以後の更新はそちらで行う。"""
    if not getattr(sys, "frozen", False):
        return
    seed = os.path.join(getattr(sys, "_MEIPASS", ""), "seed", YTDLP_NAME)
    dest = os.path.join(YtDlp.tools_dir(), YTDLP_NAME)
    if not os.path.isfile(seed) or os.path.exists(dest):
        return
    try:
        os.makedirs(YtDlp.tools_dir(), exist_ok=True)
        shutil.copyfile(seed, dest + ".new")
        if not IS_WIN:
            os.chmod(dest + ".new", 0o755)
        os.replace(dest + ".new", dest)
        ytdlp.path = dest
        log.info("同梱の yt-dlp を %s に置きました", dest)
    except Exception as e:
        log.warning("同梱の yt-dlp を置けませんでした: %s", e)


# ── Mac: アプリケーションフォルダへ移す ──
# dmg の中やダウンロードから開かれたら、「アプリケーション」へ移すか聞く。
# Firefox(dmg から開くと聞く)・Electron の app.moveToApplicationsFolder・LetsMove と同じ作り。
# 外から開くと、Mac は開くたびにアプリを仮の場所へ写して動かし(App Translocation)、
# 初回に許可しても次の起動でまた止める(2026-12-15 Mac mini で確かめた)。
# 移した写しからは「ダウンロードした物」の印(com.apple.quarantine)を外して開き直す。
# 許可は今この起動で済んでいるため(LetsMove も同じことをする)。
MOVE_ASK_OFF = "move-ask-off"      # 「今後は聞かない」を選んだ印(data_dir に置く)


def _mac_bundle_path():
    """Mac の .app から動いている時、その .app の場所。それ以外は None。"""
    if not (IS_MAC and getattr(sys, "frozen", False)):
        return None
    b = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(sys.executable))))
    return b if b.endswith(".app") else None


def _in_applications(path):
    dirs = ("/Applications", os.path.join(os.path.expanduser("~"), "Applications"))
    return any(path.startswith(d + os.sep) for d in dirs)


def _ask_move():
    """移すか聞く。(移すか, 今後は聞かないか) を返す。"""
    from AppKit import NSAlert, NSAlertFirstButtonReturn, NSApplication
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(0)                    # ふつうのアプリとして Dock に出す
    app.activateIgnoringOtherApps_(True)
    alert = NSAlert.alloc().init()
    alert.setMessageText_("アプリケーションフォルダへ移しますか?")
    alert.setInformativeText_(
        "このアプリは、まだ「アプリケーション」フォルダに入っていません。"
        "移すと、次からは「アプリケーション」や Launchpad から開けます。")
    alert.addButtonWithTitle_("アプリケーションへ移す")
    alert.addButtonWithTitle_("移さない")
    alert.setShowsSuppressionButton_(True)
    alert.suppressionButton().setTitle_("今後は聞かない")
    answer = alert.runModal()
    return answer == NSAlertFirstButtonReturn, alert.suppressionButton().state() == 1


def _tell(title, text):
    try:
        from AppKit import NSAlert
        alert = NSAlert.alloc().init()
        alert.setMessageText_(title)
        alert.setInformativeText_(text)
        alert.runModal()
    except Exception:
        pass


def _trash(path):
    """ゴミ箱へ入れる(消さない)。"""
    from Foundation import NSFileManager, NSURL
    ok, _, err = NSFileManager.defaultManager().trashItemAtURL_resultingItemURL_error_(
        NSURL.fileURLWithPath_(path), None, None)
    if not ok:
        raise OSError(f"ゴミ箱に入れられません: {err}")


def _move_bundle(src, apps_dir):
    """src の .app を apps_dir へ写す。同じ名前の古い物はゴミ箱へ。写した先の場所を返す。
    先に隠しフォルダへ写して確かめてから入れ替える(途中で失敗しても古い物は残る)。"""
    dest = os.path.join(apps_dir, os.path.basename(src))
    work = os.path.join(apps_dir, ".VRCVideoURL-moving")
    if os.path.isdir(work):
        _trash(work)
    os.makedirs(work)
    tmp = os.path.join(work, os.path.basename(src))
    subprocess.run(["/usr/bin/ditto", src, tmp], check=True, timeout=600,
                   capture_output=True)
    subprocess.run(["/usr/bin/xattr", "-dr", "com.apple.quarantine", tmp], timeout=120,
                   capture_output=True)
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", tmp],
                   check=True, timeout=300, capture_output=True)
    if os.path.exists(dest):
        _trash(dest)
    os.rename(tmp, dest)
    os.rmdir(work)
    return dest


def _offer_move_to_applications():
    """アプリケーションフォルダの外から開かれていたら移すか聞き、移したら開き直す。
    移して開き直す時は True を返す(呼び元はすぐ終わる)。"""
    src = _mac_bundle_path()
    if not src or _in_applications(src):
        return False
    flag = os.path.join(YtDlp.data_dir(), MOVE_ASK_OFF)
    if os.path.exists(flag):
        return False
    try:
        move, never = _ask_move()
    except Exception as e:
        log.warning("移すかどうかを聞けませんでした: %s", e)
        return False
    if never:
        try:
            os.makedirs(YtDlp.data_dir(), exist_ok=True)
            open(flag, "w").close()
        except OSError:
            pass
    if not move:
        return False
    apps = "/Applications"
    if not os.access(apps, os.W_OK):               # 管理者でない時は自分の「アプリケーション」へ
        apps = os.path.join(os.path.expanduser("~"), "Applications")
    try:
        os.makedirs(apps, exist_ok=True)
        dest = _move_bundle(src, apps)
    except Exception as e:
        log.warning("アプリケーションへ移せませんでした: %s", e)
        _tell("移せませんでした",
              "このまま、今の場所で開きます。手で「アプリケーション」へドラッグすることもできます。")
        return False
    log.info("%s へ移しました。開き直します", dest)
    # この起動が終わるのを待ってから、移した先を開く(前に出るように)
    script = (f"while /bin/kill -0 {os.getpid()} >/dev/null 2>&1; do /bin/sleep 0.1; done; "
              f"/usr/bin/open {shlex.quote(dest)}")
    subprocess.Popen(["/bin/sh", "-c", script], start_new_session=True)
    return True


def main():
    ap = argparse.ArgumentParser()
    # このパソコンの中だけで受ける。0.0.0.0 だと初回起動でファイアウォールの確認画面が出る
    # (2026-12-15 ユーザーの採用)。他の機械から開きたい時は --host 0.0.0.0
    ap.add_argument("--host", default="127.0.0.1")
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
    ap.add_argument("--window", dest="window", action="store_true", default=None,
                    help="専用の窓で開く(exe の既定)。窓を閉じるとアプリも終わる")
    ap.add_argument("--no-window", dest="window", action="store_false",
                    help="専用の窓を使わない(--open ならブラウザで開く)")
    ap.add_argument("--update-ytdlp", action="store_true",
                    help="yt-dlp を最新版に入れ替えて終了する")
    ap.add_argument("--no-auto-update", action="store_true",
                    help="起動時に yt-dlp の新しい版を確かめない")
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

    # Mac: アプリケーションフォルダの外から開かれたら、移すか聞く。移したら開き直すので、ここで終わる。
    # 既にこのアプリが動いている時は聞かない(下でそちらの窓を前に出す)。
    if _mac_bundle_path() and not _is_this_app(a.port):
        if _offer_move_to_applications():
            return 0

    # Mac の .app は同梱の yt-dlp を、初回に書き換えられる場所へ写す。
    _seed_tools()
    # yt-dlp が無いと何もできないので、無ければ取りに行く(これは起動を待たせてよい)。
    if not ytdlp.available():
        log.warning("yt-dlp が見つかりません。取得します…")
        ytdlp.state["phase"] = "updating"
        if not ytdlp.download_latest(log_fn=lambda m: log.warning("%s", m)):
            log.error("yt-dlp を用意できませんでした。"
                      f"{YTDLP_NAME} を tools フォルダに置いてください。")
            return 1

    # 先にポートを開く。プロキシ探しやキャッシュ読み込みを済ませてから開くと、
    # 起動に十数秒かかって「まだ落ちている」と見なされる(CbC のポート監視が
    # 所有権を手放してしまい、停止ボタンが効かなくなる)。
    # 構築した時点で listen だけは始まり、実際に応答するのは serve_forever から。
    # その間の接続は待ち行列に入るだけで、取りこぼしにはならない。
    # ダブルクリックで起動されたときは、窓が無いと何も起きていないように見える。
    # exe から動かしているときは既定でブラウザを開く。
    frozen = getattr(sys, "frozen", False)
    want_open = a.open_browser
    if want_open is None:
        want_open = frozen
    # exe では専用の窓で開く。ソースから動かす時は --window を付けた時だけ。
    use_window = a.window if a.window is not None else frozen
    if use_window:
        _set_app_user_model_id()
    # 変換結果の保存先は書き換えてよい場所に置く(ピン留めから起動されると、作業フォルダが
    # 本体の場所にならないことがあるため)。Windows は本体の場所、Mac は Application Support。
    if frozen and not os.path.isabs(a.cache):
        os.makedirs(YtDlp.data_dir(), exist_ok=True)
        a.cache = os.path.join(YtDlp.data_dir(), a.cache)
    log.debug("番号を開きます")

    # 番号が使われていたら: 今の版のこのアプリなら、その窓を前に出して終わる。
    # 古い版など別の物なら、次の番号を試す(取り合いにしない)。
    srv = None
    for port in range(a.port, a.port + 10):
        try:
            srv = AppServer((a.host, port), Handler)
            break
        except OSError:
            if _is_this_app(port):
                log.info("このアプリは既に %d 番で動いています。そちらを開きます", port)
                if use_window or want_open:
                    _bring_existing(a.host, port)
                return 0
            log.warning("%d 番は別のプログラム(このアプリの古い版など)が使っています。"
                        "次の番号を試します", port)
    if srv is None:
        log.error("%d〜%d 番がすべて使われていて、起動できませんでした。",
                  a.port, a.port + 9)
        return 1
    a.port = port
    srv.daemon_threads = True
    log.info("listening on http://%s:%d", a.host, a.port)

    Handler.limiter = RateLimit(per_minute=a.rate)
    Handler.gateway = a.gateway

    def setup():
        """起動の準備。済んだら _READY を立てる。指定のプロキシにつながらなければ False。"""
        proxy, egress = a.proxy, None
        if proxy:
            egress = probe_proxy(proxy)
            if egress:
                log.info("プロキシ: %s  →  YouTube から見えるIP: %s", proxy, egress)
            else:
                log.error("指定されたプロキシ %s に接続できません。", proxy)
                return False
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
        Handler.res_direct = Resolver(proxy=None, cookies=a.cookies,
                                      disk=disk, tag="direct")
        Handler.res_proxy = (Resolver(proxy=proxy, cookies=a.cookies,
                                      disk=disk, tag="proxy") if proxy else None)
        Handler.resolver = Handler.res_proxy or Handler.res_direct
        Handler.proxied = bool(proxy)
        Handler.egress = egress
        log.info("yt-dlp: %s (%s)", ytdlp.version(), ytdlp.path or "python の yt_dlp")
        # YouTube の仕様変更に追いつくため、起動のたびに新しい版を確かめる。
        # 裏で動かすので、確かめている間も変換はできる(今ある版を使う)。
        if a.no_auto_update:
            ytdlp.state["phase"] = "off"
        else:
            threading.Thread(target=ytdlp.auto_update, daemon=True,
                             kwargs={"log_fn": lambda m: log.info("%s", m)}).start()
        # deno は無い時だけ取ってくる(自動の更新を切っていても、足りない物は用意する)。
        # 用意できるまでは、deno の要らない取り方だけで変換する。
        threading.Thread(target=deno.ensure, daemon=True,
                         kwargs={"log_fn": lambda m: log.info("%s", m)}).start()
        log.info("deno: %s", deno.path or "無し(裏で取得します)")
        log.info("準備完了")
        _READY.set()
        return True


    if use_window:
        if a.proxy:
            # プロキシを指定された時は、つながらなければ止める(窓を出す前に確かめる)
            if not setup():
                return 1
        else:
            def setup_bg():
                try:
                    setup()
                except Exception:
                    log.exception("起動の準備に失敗しました")
            threading.Thread(target=setup_bg, daemon=True).start()
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        if _run_window(a.port):
            log.info("窓が閉じられたので終わります")
            srv.shutdown()
            return 0
        # 窓を開けなかった(WebView2 が無いなど)時はブラウザで開いて動き続ける
        log.warning("ブラウザで開きます")
        _open_browser(a.host, a.port)
        try:
            while t.is_alive():
                t.join(1)
        except KeyboardInterrupt:
            log.info("bye")
        return 0

    if not setup():
        return 1
    if want_open:
        _open_browser(a.host, a.port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log.info("bye")


if __name__ == "__main__":
    main()
