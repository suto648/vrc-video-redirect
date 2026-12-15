# -*- mode: python ; coding: utf-8 -*-
# アプリ版の exe を作る(フォルダ形式)。リポジトリ直下から:
#     pyinstaller --noconfirm installer/vrc-video-url.spec
# できる物: dist/vrc-video-url/ (vrc-video-url.exe と _internal フォルダ)
# yt-dlp は中に取り込まない(入れ替えられなくなるため。tools フォルダに置く)。
import os

HERE = os.path.abspath(SPECPATH)
ROOT = os.path.dirname(HERE)

a = Analysis(
    [os.path.join(ROOT, 'server.py')],
    pathex=[ROOT],
    binaries=[],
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
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join(HERE, 'app.ico'),
    version=os.path.join(HERE, 'version_info.txt'),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='vrc-video-url',
)
