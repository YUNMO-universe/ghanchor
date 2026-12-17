# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：一次产出 Windows 桌面版与命令行版。

用法（在仓库根目录）：
    pyinstaller --noconfirm --clean packaging/GHAanchor.spec
产物：
    dist/GHAanchor(.exe)      图形界面独立软件（单文件，无需 Python）
    dist/ghanchor-cli(.exe)   命令行独立程序（单文件）
"""

import sys
from pathlib import Path

ROOT = Path(SPECPATH).parent
ASSETS = ROOT / "assets"
IS_WINDOWS = sys.platform.startswith("win")

datas = []
if ASSETS.exists():
    datas.append((str(ASSETS), "assets"))

# ---------------------------------------------------------------- GUI
gui_analysis = Analysis(
    [str(ROOT / "ghanchor_gui.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=[
        "tkinter",
        "tkinter.ttk",
        "tkinter.font",
        "tkinter.messagebox",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "setuptools", "pip", "wheel"],
    noarchive=False,
    optimize=0,
)
gui_pyz = PYZ(gui_analysis.pure)

gui_kwargs = dict(
    name="GHAanchor",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
if IS_WINDOWS:
    gui_kwargs.update(
        icon=str(ASSETS / "icon.ico"),
        version=str(ROOT / "packaging" / "version_info.txt"),
        uac_admin=True,
    )

gui_exe = EXE(
    gui_pyz,
    gui_analysis.scripts,
    gui_analysis.binaries,
    gui_analysis.datas,
    [],
    **gui_kwargs,
)

# ---------------------------------------------------------------- CLI
cli_analysis = Analysis(
    [str(ROOT / "ghanchor_cli.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "pytest", "setuptools", "pip", "wheel"],
    noarchive=False,
    optimize=0,
)
cli_pyz = PYZ(cli_analysis.pure)

cli_kwargs = dict(
    name="ghanchor-cli",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
if IS_WINDOWS:
    cli_kwargs.update(
        icon=str(ASSETS / "icon.ico"),
        version=str(ROOT / "packaging" / "version_info.txt"),
        uac_admin=False,
    )

cli_exe = EXE(
    cli_pyz,
    cli_analysis.scripts,
    cli_analysis.binaries,
    cli_analysis.datas,
    [],
    **cli_kwargs,
)
