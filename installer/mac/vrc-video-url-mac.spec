# -*- mode: python ; coding: utf-8 -*-
# Mac 版の .app を作る(Mac の上で installer/mac/build_mac.py から呼ぶ)。
# Intel と Apple Silicon の両方で動くよう universal2 で作る(Mac の Python と部品が universal2)。
# yt-dlp は .app に同梱し(seed)、初回に ~/Library/Application Support/VRCVideoURL/tools へ写す。
# .app の中は書き換えると署名が壊れるので、更新はそちらで行う。
import os

HERE = os.path.abspath(SPECPATH)
ROOT = os.path.dirname(os.path.dirname(HERE))
VERSION = os.environ.get("APP_VERSION", "2.0.0")
NAME = "VRChat 動画URL変換"

a = Analysis(
    [os.path.join(ROOT, 'server.py')],
    pathex=[ROOT],
    binaries=[(os.path.join(HERE, 'seed', 'yt-dlp'), 'seed')],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['yt_dlp', 'requests', 'tkinter', 'numpy', 'PIL'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='vrc-video-url',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch='universal2',
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='vrc-video-url',
)
app = BUNDLE(
    coll,
    name=NAME + '.app',
    icon=os.path.join(HERE, 'app.icns'),
    bundle_identifier='io.github.suto648.vrcvideourl',
    version=VERSION,
    info_plist={
        'CFBundleName': NAME,
        'CFBundleDisplayName': NAME,
        'CFBundleShortVersionString': VERSION,
        'CFBundleVersion': VERSION,
        'LSMinimumSystemVersion': '11.0',
        'NSHighResolutionCapable': True,
        'LSApplicationCategoryType': 'public.app-category.utilities',
        'NSHumanReadableCopyright': 'suto648 (MIT License)',
        # 窓の中の画面は http://127.0.0.1 から読む。この形だけを許す
        'NSAppTransportSecurity': {'NSAllowsLocalNetworking': True},
    },
)
