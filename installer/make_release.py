"""アプリ版のインストーラーを作る。リポジトリ直下で:

    python installer/make_release.py

1. build.py で画面(app.src.html)を server.py に入れる
2. PyInstaller で exe を作る(フォルダ形式 → dist/vrc-video-url/)
3. build/stage に 本体・tools/yt-dlp.exe・はじめにお読みください.txt を並べる
4. Inno Setup でインストーラーを作る → dist-installer/vrc-video-url-setup-<版>.exe

yt-dlp.exe は release/yt-dlp.exe(配布元の値と照合済みの物)を使う。
版の番号は installer/version_info.txt の FileVersion から取る。
"""
import hashlib
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
STAGE = os.path.join(ROOT, "build", "stage")
README = "はじめにお読みください.txt"
ISCC = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Inno Setup 6", "ISCC.exe")


def run(cmd):
    print(">", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=ROOT, check=True)


def main():
    ver = re.search(r"FileVersion', '([\d.]+)'",
                    open(os.path.join(HERE, "version_info.txt"), encoding="utf-8").read()).group(1)
    print("版:", ver)

    run([sys.executable, "build.py"])
    run([sys.executable, "-m", "PyInstaller", "--noconfirm",
         os.path.join("installer", "vrc-video-url.spec")])

    # 前の並べ物は消さずに脇へ置く
    if os.path.exists(STAGE):
        old = os.path.join(ROOT, "build", "_old", "stage-" + time.strftime("%Y%m%d-%H%M%S"))
        os.makedirs(os.path.dirname(old), exist_ok=True)
        shutil.move(STAGE, old)
    shutil.copytree(os.path.join(ROOT, "dist", "vrc-video-url"), STAGE)
    os.makedirs(os.path.join(STAGE, "tools"))
    ytdlp = os.path.join(ROOT, "release", "yt-dlp.exe")
    shutil.copy2(ytdlp, os.path.join(STAGE, "tools", "yt-dlp.exe"))
    print("yt-dlp.exe sha256:", hashlib.sha256(open(ytdlp, "rb").read()).hexdigest())
    shutil.copy2(os.path.join(ROOT, "release", README), os.path.join(STAGE, README))

    run([ISCC, f"/DAppVersion={ver}", os.path.join("installer", "vrc-video-url.iss")])
    out = os.path.join(ROOT, "dist-installer", f"vrc-video-url-setup-{ver}.exe")
    print("できた物:", out, f"{os.path.getsize(out):,} バイト")


if __name__ == "__main__":
    main()
