# PyInstaller spec for "Tejl Sign.app". Build with: scripts/build-release.sh
import re
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent
VERSION = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.M).group(1)

datas, binaries, hidden = [(str(ROOT / "assets" / "icon.png"), "assets")], [], ["pymupdf", "fitz"]
for pkg in ("pyhanko", "pyhanko_certvalidator", "segno", "pkcs11", "asn1crypto", "certifi"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hidden += h
hidden += collect_submodules("mcp", filter=lambda n: not n.startswith("mcp.cli"))  # mcp.cli needs typer
datas += collect_data_files("mcp")
hidden += collect_submodules("tejl_sign")

a = Analysis(
    [str(ROOT / "packaging" / "entry.py")],
    pathex=[str(ROOT / "src")],
    datas=datas,
    binaries=binaries,
    hiddenimports=hidden,
    excludes=["pytest", "IPython", "matplotlib", "numpy", "onnxruntime", "pymupdf.layout", "pymupdf4llm"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Tejl Sign",
    console=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="Tejl Sign")
app = BUNDLE(
    coll,
    name="Tejl Sign.app",
    icon=str(ROOT / "assets" / "TejlSign.icns"),
    bundle_identifier="hr.tejl.sign",
    version=VERSION,
    info_plist={
        "CFBundleDisplayName": "Tejl Sign",
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": VERSION,
        "LSMinimumSystemVersion": "12.0",
        "NSHighResolutionCapable": True,
        "NSHumanReadableCopyright": "© 2026 Eris Margeta · MIT License",
        "LSApplicationCategoryType": "public.app-category.productivity",
        "CFBundleDocumentTypes": [{
            "CFBundleTypeName": "PDF document",
            "CFBundleTypeRole": "Viewer",
            "LSHandlerRank": "Alternate",
            "LSItemContentTypes": ["com.adobe.pdf"],
        }],
    },
)
