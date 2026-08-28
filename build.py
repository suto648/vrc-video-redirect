#!/usr/bin/env python3
"""画面の元ファイル ui.src.html から、配布する2つを作る。

  ui.src.html  ──┬─→ docs/index.html   （GitHub Pages に置く Web 版）
                 └─→ server.py の INDEX_HTML （アプリ版が出す画面）

両方が同じ見た目になるよう、元は1つにしてある。
画面を直すときは ui.src.html を編集して、これを実行する。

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

SUBS = {
    "__GATEWAY__": GATEWAY,
    "__KSYNC__": KSYNC,
    "__APPURL__": REPO + "/releases",
    "__CONTACT__": f"https://github.com/{USER}",
    "__CONTACTNAME__": "GitHub",
    "__SOURCE__": REPO,
    "__COFFEE__": "https://sut.fanbox.cc/",
    "__STORE__": STORE,
}

SRC = "ui.src.html"


def main():
    src = io.open(SRC, encoding="utf-8").read()
    if '"""' in src:
        print("中止: HTML に三重引用符があると server.py に差し込めない")
        return 1

    # Web 版: 値を入れて書き出すだけ
    web = src
    for k, v in SUBS.items():
        web = web.replace(k, v)
    io.open("docs/index.html", "w", encoding="utf-8", newline="\n").write(web)
    print(f"docs/index.html      {len(web):,} バイト")

    # アプリ版: サーバーであることを伝える印を足し、値は server.py 側で入れる
    app = src.replace('<script>\nconst GW="__GATEWAY__"',
                      '<script>\nconst __SERVER__=true;\nconst GW="__GATEWAY__"', 1)
    if "const __SERVER__=true" not in app:
        print("中止: サーバー用の印を差し込めなかった（元ファイルの構造が変わった？）")
        return 1

    s = io.open("server.py", encoding="utf-8").read()
    m = re.search(r'INDEX_HTML = r""".*?"""\n', s, re.S)
    if not m:
        print("中止: server.py に INDEX_HTML が見つからない")
        return 1
    s = s[:m.start()] + 'INDEX_HTML = r"""' + app + '"""\n' + s[m.end():]
    io.open("server.py", "w", encoding="utf-8", newline="\n").write(s)
    print(f"server.py の画面     {len(app):,} バイト")

    # 差し込み漏れがないか確かめる。
    # __SERVER__ は値を入れる箇所ではなく、Web 版では「未定義であること」を
    # 使ってアプリ版と区別しているので、残っているのが正しい。
    left = sorted(set(re.findall(r"__[A-Z]+__", web)) - {"__SERVER__"})
    if left:
        print("★ 値を入れ忘れた箇所:", left)
        return 1
    print("完了")
    return 0


if __name__ == "__main__":
    sys.exit(main())
