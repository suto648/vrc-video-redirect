"""Mac 版を作る(Mac の上で動かす)。リポジトリを置いた場所で:

    python3 -m venv venv && venv/bin/pip install pyinstaller pywebview
    venv/bin/python installer/mac/build_mac.py

1. yt-dlp_macos を api.github.com から取り、配布元の SHA2-256SUMS と照合して seed に置く
   (github.com の取得口は robots.txt で Disallow なので api.github.com の asset から取る)
2. app.iconset を iconutil で app.icns にする
3. PyInstaller で .app を作る(universal2)
4. .app・「アプリケーション」への近道・説明書を並べて dmg にする
   → dist-mac/vrc-video-url-mac-<版>.dmg

開発者登録をしていないので署名は ad-hoc(PyInstaller が付ける)。初めて開く時に
Mac が警告を出すので、開き方を説明書に書いてある。
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
NAME = "VRChat 動画URL変換"
README = "はじめにお読みください.txt"
UA = "vrc-video-url-build (+https://github.com/suto648/vrc-video-redirect)"
REL = "https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest"
ASSET = "https://api.github.com/repos/yt-dlp/yt-dlp/releases/assets/{}"


def get(url, accept="application/vnd.github+json", timeout=300):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    return urllib.request.urlopen(req, timeout=timeout)


def run(cmd, **kw):
    print(">", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, **kw)


def version():
    import re
    t = open(os.path.join(ROOT, "installer", "version_info.txt"), encoding="utf-8").read()
    return re.search(r"FileVersion', '([\d.]+)'", t).group(1)


def seed_ytdlp():
    dest = os.path.join(HERE, "seed", "yt-dlp")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with get(REL) as r:
        rel = json.load(r)
    ids = {a["name"]: a["id"] for a in rel["assets"]}
    with get(ASSET.format(ids["SHA2-256SUMS"]), "application/octet-stream") as r:
        sums = r.read().decode()
    want = next(ln.split()[0].lower() for ln in sums.splitlines()
                if ln.strip().endswith(" yt-dlp_macos"))
    if os.path.exists(dest) and hashlib.sha256(open(dest, "rb").read()).hexdigest() == want:
        print("yt-dlp_macos", rel["tag_name"], "は取得済み(値が一致)")
        return
    print("yt-dlp_macos", rel["tag_name"], "を取得しています…", flush=True)
    h = hashlib.sha256()
    with get(ASSET.format(ids["yt-dlp_macos"]), "application/octet-stream") as r, \
            open(dest + ".new", "wb") as f:
        while True:
            b = r.read(1 << 16)
            if not b:
                break
            h.update(b)
            f.write(b)
    if h.hexdigest() != want:
        os.remove(dest + ".new")
        raise SystemExit("yt-dlp_macos が配布元の値と一致しません")
    os.chmod(dest + ".new", 0o755)
    os.replace(dest + ".new", dest)
    print("yt-dlp_macos sha256:", want)


def main():
    ver = version()
    print("版:", ver)
    seed_ytdlp()
    run(["iconutil", "-c", "icns", os.path.join(HERE, "app.iconset"),
         "-o", os.path.join(HERE, "app.icns")])
    run([sys.executable, "build.py"], cwd=ROOT)
    env = dict(os.environ, APP_VERSION=ver)
    run([sys.executable, "-m", "PyInstaller", "--noconfirm",
         "--distpath", os.path.join(ROOT, "dist-mac", "app"),
         "--workpath", os.path.join(ROOT, "build", "mac"),
         os.path.join(HERE, "vrc-video-url-mac.spec")], cwd=ROOT, env=env)
    app = os.path.join(ROOT, "dist-mac", "app", NAME + ".app")

    # dmg に入れる物を並べる(前の並べ物は消さずに脇へ)
    stage = os.path.join(ROOT, "build", "mac-dmg")
    if os.path.exists(stage):
        shutil.move(stage, stage + "-old-" + time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(stage)
    run(["ditto", app, os.path.join(stage, NAME + ".app")])
    os.symlink("/Applications", os.path.join(stage, "アプリケーション"))
    shutil.copy2(os.path.join(HERE, README), os.path.join(stage, README))
    out = os.path.join(ROOT, "dist-mac", f"vrc-video-url-mac-{ver}.dmg")
    if os.path.exists(out):
        shutil.move(out, out + ".old-" + time.strftime("%Y%m%d-%H%M%S"))
    run(["hdiutil", "create", "-volname", NAME, "-srcfolder", stage,
         "-ov", "-format", "UDZO", out])
    print("できた物:", out, f"{os.path.getsize(out):,} バイト")


if __name__ == "__main__":
    main()
