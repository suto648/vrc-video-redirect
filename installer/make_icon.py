"""アプリのアイコン(.ico)を作る。

形は拡張機能のアイコン(extension/icons/128.png: 角の丸い四角に白い右矢印)と同じ。
拡張機能の PNG は 128px までしか無いので、同じ形を 1024px で描き直して各大きさに縮める。
形の数字は 128.png を測って決めた(角の丸み 28、矢印の軸 x31〜72・y58〜70、
先端の三角 (72,44)(96,64)(72,84))。

    python installer/make_icon.py            # 色の候補をすべて作る
    python installer/make_icon.py amber      # その色を installer/app.ico と
                                             # installer/mac/app.iconset(Mac 用)にする
2026-12-15 ユーザーが琥珀(amber)を選んだ。
"""
import os
import sys

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
COLORS = {
    "teal": (0x0B, 0x7A, 0x6E),    # 拡張機能・Web 版と同じ青緑
    "amber": (0x8A, 0x5A, 0x10),   # アプリ版の画面の主の色(app.src.html の --go)
}
SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]
BIG = 1024
K = BIG / 128


def master(rgb):
    im = Image.new("RGBA", (BIG, BIG), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([0, 0, BIG - 1, BIG - 1], radius=round(28 * K), fill=rgb + (255,))
    white = (255, 255, 255, 255)
    d.rectangle([round(31 * K), round(58 * K), round(73 * K), round(70 * K) - 1], fill=white)
    d.polygon([(72 * K, 44 * K), (96 * K, 64 * K), (72 * K, 84 * K)], fill=white)
    return im


def mac_iconset(name, outdir):
    """Mac 用の iconset(PNG の組)を書く。Mac で `iconutil -c icns` に通して .icns にする。
    Mac のアイコンは 1024 の枠の中に 824 の角丸四角を置くのが決まり(Dock で他のアプリと
    大きさがそろう)なので、周りに余白をとる。"""
    os.makedirs(outdir, exist_ok=True)
    body = master(COLORS[name]).resize((824, 824), Image.LANCZOS)
    big = Image.new("RGBA", (BIG, BIG), (0, 0, 0, 0))
    big.paste(body, (100, 100), body)
    for s in (16, 32, 128, 256, 512):
        big.resize((s, s), Image.LANCZOS).save(os.path.join(outdir, f"icon_{s}x{s}.png"))
        big.resize((s * 2, s * 2), Image.LANCZOS).save(os.path.join(outdir, f"icon_{s}x{s}@2x.png"))
    return outdir


def build(name):
    big = master(COLORS[name])
    imgs = [big.resize((s, s), Image.LANCZOS) for s in SIZES]
    ico = os.path.join(HERE, f"icon-{name}.ico")
    imgs[-1].save(ico, format="ICO", sizes=[(s, s) for s in SIZES],
                  append_images=imgs[:-1])
    imgs[-1].save(os.path.join(HERE, f"icon-{name}-256.png"))
    return ico


if __name__ == "__main__":
    names = sys.argv[1:] or list(COLORS)
    for n in names:
        p = build(n)
        print(p)
    if len(sys.argv) == 2:
        import shutil
        shutil.copyfile(os.path.join(HERE, f"icon-{sys.argv[1]}.ico"),
                        os.path.join(HERE, "app.ico"))
        print("→ installer/app.ico")
        print("→", mac_iconset(sys.argv[1], os.path.join(HERE, "mac", "app.iconset")))
