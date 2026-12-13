"""Draw the Tejl Sign app icon (assets/icon.png, 1024x1024) and assets/TejlSign.icns.

Run: uv run python scripts/make-icon.py   (the .icns step needs macOS `iconutil`)
"""

import math
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
S = 1024  # canvas
SS = 4  # supersampling factor for smooth edges


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(len(a)))


def draw_icon() -> Image.Image:
    N = S * SS
    img = Image.new("RGBA", (N, N), (0, 0, 0, 0))

    # macOS-style rounded square with a deep blue vertical gradient
    inset, radius = int(100 * SS), int(185 * SS)
    grad = Image.new("RGBA", (N, N))
    gd = ImageDraw.Draw(grad)
    top, bottom = (37, 56, 140), (16, 24, 72)
    for y in range(N):
        gd.line([(0, y), (N, y)], fill=lerp(top, bottom, y / N) + (255,))
    mask = Image.new("L", (N, N), 0)
    ImageDraw.Draw(mask).rounded_rectangle([inset, inset, N - inset, N - inset], radius, fill=255)

    shadow = Image.new("RGBA", (N, N), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        [inset, inset + 18 * SS, N - inset, N - inset + 18 * SS], radius, fill=(0, 0, 0, 110)
    )
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(22 * SS)))
    img.paste(grad, (0, 0), mask)

    d = ImageDraw.Draw(img)

    # the document: white page with a folded corner
    px1, py1, px2, py2 = 300 * SS, 215 * SS, 724 * SS, 790 * SS
    fold = 110 * SS
    page_shadow = Image.new("RGBA", (N, N), (0, 0, 0, 0))
    ImageDraw.Draw(page_shadow).rounded_rectangle(
        [px1 + 10 * SS, py1 + 20 * SS, px2 + 10 * SS, py2 + 20 * SS], 26 * SS, fill=(0, 0, 0, 90)
    )
    img.alpha_composite(page_shadow.filter(ImageFilter.GaussianBlur(16 * SS)))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([px1, py1, px2, py2], 26 * SS, fill=(250, 250, 252))
    d.polygon([(px2 - fold, py1), (px2 + 2, py1), (px2 + 2, py1 + fold)], fill=lerp(top, bottom, py1 / N))
    d.polygon([(px2 - fold, py1), (px2 - fold, py1 + fold), (px2, py1 + fold)], fill=(214, 220, 236))

    # text lines
    line = (196, 203, 222)
    for i, w in enumerate((300, 340, 270, 320)):
        y = py1 + (95 + i * 62) * SS
        x2 = px1 + (60 + w) * SS
        if i == 0:
            x2 = min(x2, px2 - fold - 30 * SS)
        d.rounded_rectangle([px1 + 60 * SS, y, x2, y + 22 * SS], 11 * SS, fill=line)

    # the signature: a single flowing stroke in dark ink
    pts = []
    x0, y0 = px1 + 62 * SS, py1 + 410 * SS
    for k in range(0, 401):
        t = k / 400
        x = x0 + t * 270 * SS
        y = y0 - math.sin(t * math.pi * 3.2) * 38 * SS * (1 - 0.45 * t) - t * 20 * SS
        pts.append((x, y))
    rr = 8 * SS  # round pen: stamp a disc along the path for clean edges
    for x, y in pts:
        d.ellipse([x - rr, y - rr, x + rr, y + rr], fill=(23, 32, 84))
    d.line([(x0, py1 + 470 * SS), (x0 + 300 * SS, py1 + 470 * SS)], fill=line, width=7 * SS)

    # the seal: a red circle with a white check, overlapping the page corner
    cx, cy, r = 690 * SS, 720 * SS, 150 * SS
    seal_shadow = Image.new("RGBA", (N, N), (0, 0, 0, 0))
    ImageDraw.Draw(seal_shadow).ellipse([cx - r, cy - r + 14 * SS, cx + r, cy + r + 14 * SS], fill=(0, 0, 0, 120))
    img.alpha_composite(seal_shadow.filter(ImageFilter.GaussianBlur(18 * SS)))
    d = ImageDraw.Draw(img)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(220, 38, 38))
    ri = r - 22 * SS
    d.ellipse([cx - ri, cy - ri, cx + ri, cy + ri], outline=(255, 255, 255, 200), width=7 * SS)
    # dashed outer ring, like the placement outline in the app
    for a in range(0, 360, 20):
        a1, a2 = math.radians(a), math.radians(a + 11)
        ro = r + 26 * SS
        d.arc([cx - ro, cy - ro, cx + ro, cy + ro], math.degrees(a1), math.degrees(a2), fill=(255, 255, 255, 230), width=9 * SS)
    check = [(cx - 62 * SS, cy + 4 * SS), (cx - 16 * SS, cy + 50 * SS), (cx + 70 * SS, cy - 52 * SS)]
    d.line(check, fill=(255, 255, 255), width=34 * SS, joint="curve")
    for p in (check[0], check[2]):
        d.ellipse([p[0] - 17 * SS, p[1] - 17 * SS, p[0] + 17 * SS, p[1] + 17 * SS], fill=(255, 255, 255))

    return img.resize((S, S), Image.LANCZOS)


def write_icns(png: Path, icns: Path) -> None:
    if not shutil.which("iconutil"):
        print("iconutil not found (not macOS): skipped .icns")
        return
    src = Image.open(png)
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "TejlSign.iconset"
        iconset.mkdir()
        for size in (16, 32, 128, 256, 512):
            src.resize((size, size), Image.LANCZOS).save(iconset / f"icon_{size}x{size}.png")
            src.resize((size * 2, size * 2), Image.LANCZOS).save(iconset / f"icon_{size}x{size}@2x.png")
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(icns)], check=True)


def main() -> None:
    ASSETS.mkdir(exist_ok=True)
    png = ASSETS / "icon.png"
    draw_icon().save(png, optimize=True)
    write_icns(png, ASSETS / "TejlSign.icns")
    print(f"wrote {png}")


if __name__ == "__main__":
    main()
