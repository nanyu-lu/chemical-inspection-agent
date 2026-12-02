# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（macOS / Windows 共用）。

产物：
  macOS  → build/dist/化工巡检.app
  Windows→ build/dist/ChemInspect/ChemInspect.exe

打包后会走 sys.frozen 分支：
  资源在 bundle 内（只读），数据写到用户目录（见 product/backend/src/chem_inspect/paths.py）
"""

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve()                  # deployment/desktop/
PROJECT = ROOT.parents[1]

datas = [
    (str(PROJECT / "product" / "frontend" / "dist"), "web/dist"),
    (str(PROJECT / "config"), "config"),
    (str(ROOT / "首次打开说明.txt"), "."),
]
delivery_guide = PROJECT / "docs" / "04-对接与交付" / "交付说明.md"
if delivery_guide.exists():
    datas.append((str(delivery_guide), "."))
test_images = PROJECT / "assets" / "样本图-旧4类"
if test_images.exists():
    datas.append((str(test_images), "测试图片"))

# uvicorn 在运行时按配置动态导入协议/生命周期实现，必须显式声明
hiddenimports = [
    "uvicorn.logging",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
]

# 原生窗口（pywebview → macOS WKWebView / Windows WebView2）
hiddenimports += collect_submodules("webview")
hiddenimports += [
    "webview.platforms.cocoa",
    "objc",
    "Foundation",
    "AppKit",
    "WebKit",
    "Quartz",
]
datas += collect_data_files("webview")

a = Analysis(
    [str(ROOT / "launcher.py")],
    pathex=[str(PROJECT / "product" / "backend" / "src")],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[str(ROOT / "rthook_crashlog.py")],
    excludes=["pytest", "respx", "ruff", "packaging"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ChemInspect",
    debug=False,
    strip=False,
    upx=False,
    console=False,          # 窗口模式：不弹黑框
    icon=str(ROOT / ("app.icns" if sys.platform == "darwin" else "app.ico")),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="ChemInspect",
)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="化工巡检.app",
        icon=str(ROOT / "app.icns"),
        bundle_identifier="com.scouter.chenminspect",
        info_plist={
            "CFBundleDisplayName": "化工巡检",
            "CFBundleName": "ChemInspect",
            "CFBundleShortVersionString": "0.2.2",
            "LSMinimumSystemVersion": "11.0",
            "NSHighResolutionCapable": True,
            "NSRequiresAquaSystemAppearance": False,
        },
    )
