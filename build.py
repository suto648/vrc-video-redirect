#!/usr/bin/env python3
"""画面の元ファイルから、配布する2つを作る。

  ui.src.html   ──→ docs/index.html          （GitHub Pages に置く Web 版）
  app.src.html  ──→ server.py の INDEX_HTML  （アプリ版が出す画面）

2026-12-13 に元を2つに分けた。アプリ版の中に「アプリ版を入手」の案内が出て
利用者が迷うため、また変換の手順(変換サービスを先に確かめ、だめな時だけ
このパソコンで変換する)と見た目が Web 版と違うため。
画面を直すときは元ファイルを編集して、これを実行する。

    python build.py
"""
import io
import re
import sys

# 差し込む値。増やすときはここに足す。
GATEWAY = "https://r.0cm.org/?url="
KSYNC = "https://ksync.arcanescripts.com/custom/redir-url?videoUrl="
USER = "suto648"
REPO = f"https://github.com/{USER}/vrc-video-redirect"
STORE = "https://chromewebstore.google.com/detail/cpkkdlgpjkbkhjimbnkeonnadjnlmegm"
# 「流れなかったら報告」の受け口＝Google フォーム(作者のアカウント、2026-12-13 作成)。
# 末尾に YouTube の URL を足して POST するだけで、回答が1件増える。空にするとボタンは隠れる。
# 拡張機能の側は extension/shared.js の REPORT に同じ値を入れる。
REPORT = ("https://docs.google.com/forms/d/e/"
          "1FAIpQLSe1BtI1IWm3UAswLJ8BhBaIAMTPQczIflzlIMbgvkvom36XLg"
          "/formResponse?entry.1279008951=")

SUBS = {
    "__GATEWAY__": GATEWAY,
    "__KSYNC__": KSYNC,
    "__APPURL__": REPO + "/releases/latest",
    "__CONTACT__": f"https://github.com/{USER}",
    "__CONTACTNAME__": "GitHub",
    "__SOURCE__": REPO,
    "__COFFEE__": "https://sut.fanbox.cc/",
    "__STORE__": STORE,
    "__REPORT__": REPORT,
}

SRC = "ui.src.html"
APP_SRC = "app.src.html"


def main():
    src = io.open(SRC, encoding="utf-8").read()

    # Web 版: 値を入れて書き出すだけ
    web = src
    for k, v in SUBS.items():
        web = web.replace(k, v)
    io.open("docs/index.html", "w", encoding="utf-8", newline="\n").write(web)
    print(f"docs/index.html      {len(web):,} バイト")

    # アプリ版: 値は server.py 側(起動時の設定に合わせて)で入れる
    app = io.open(APP_SRC, encoding="utf-8").read()
    if '"""' in app:
        print("中止: HTML に三重引用符があると server.py に差し込めない")
        return 1

    s = io.open("server.py", encoding="utf-8").read()
    m = re.search(r'INDEX_HTML = r""".*?"""\n', s, re.S)
    if not m:
        print("中止: server.py に INDEX_HTML が見つからない")
        return 1
    s = s[:m.start()] + 'INDEX_HTML = r"""' + app + '"""\n' + s[m.end():]
    io.open("server.py", "w", encoding="utf-8", newline="\n").write(s)
    print(f"server.py の画面     {len(app):,} バイト")

    # 差し込み漏れがないか確かめる
    left = sorted(set(re.findall(r"__[A-Z]+__", web)))
    if left:
        print("★ 値を入れ忘れた箇所:", left)
        return 1
    # アプリ版で server.py が入れない名前を使っていないか
    served = {"__GATEWAY__", "__KSYNC__", "__APPURL__", "__CONTACT__",
              "__CONTACTNAME__", "__SOURCE__", "__COFFEE__", "__STORE__"}
    left = sorted(set(re.findall(r"__[A-Z]+__", app)) - served)
    if left:
        print("★ アプリ版で値が入らない箇所:", left)
        return 1
    print("完了")
    return 0


if __name__ == "__main__":
    sys.exit(main())
