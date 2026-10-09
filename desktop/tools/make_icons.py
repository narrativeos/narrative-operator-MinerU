"""Generate MinerU Desktop application icons (deterministic, no font dependency).

Usage:
    .venv/bin/python desktop/tools/make_icons.py

Outputs into desktop/src-tauri/icons/:
    32x32.png, 128x128.png, 128x128@2x.png, 512.png, icon.ico, icon.icns

设计约定：
- 按 Apple HIG，macOS 应用图标 artwork 只占画布约 80%（每边约 10% 透明
  边距）：Dock 会对完整画布施加 squircle 遮罩，无边距的图标在 Dock 里
  会比其它应用图标明显大一圈。
- icon.icns 手工按 Apple 二进制格式写入（'icns' 头 + TOC + 各 PNG 条目），
  不经过 Pillow 的 ICNS 写入器：Pillow 12 的写入器存在 bug，把每个条目的
  长度而非文件偏移写进了 TOC，导致 macOS 无法解析多尺寸条目。
"""

from __future__ import annotations

import io
import struct
from pathlib import Path

from PIL import Image, ImageDraw

OUT_DIR = Path(__file__).resolve().parent.parent / "src-tauri" / "icons"

TOP_COLOR = (79, 70, 229)      # indigo-600
BOTTOM_COLOR = (30, 41, 59)    # slate-800
STROKE_COLOR = (255, 255, 255)
LINE_COLOR = (165, 180, 252)   # indigo-300

# HIG：artwork 占画布约 80%，其余为透明边距。
ARTWORK_RATIO = 0.8

# icns 条目：(type code, 像素尺寸)。现代 icns 使用 PNG 压缩条目 ic09–ic14，
# 覆盖 16@2x 到 512@2x（Dock 图标 128pt = 256px 由 ic11 提供）。
ICNS_ENTRIES: list[tuple[str, int]] = [
    ("ic09", 32),    # 16×16 @2x
    ("ic10", 64),    # 32×32 @2x
    ("ic14", 96),    # 32×32 @3x
    ("ic11", 256),   # 128×128 @2x
    ("ic12", 512),   # 256×256 @2x
    ("ic13", 1024),  # 512×512 @2x
]


def render_artwork(size: int) -> Image.Image:
    """Render the icon artwork（渐变圆角矩形 + M + 文档线条）at `size` 像素。"""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Vertical gradient background.
    for y in range(size):
        t = y / max(size - 1, 1)
        color = tuple(int(TOP_COLOR[i] + (BOTTOM_COLOR[i] - TOP_COLOR[i]) * t) for i in range(3))
        draw.line([(0, y), (size, y)], fill=color + (255,))

    # Rounded-corner mask.
    radius = int(size * 0.22)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
    img.putalpha(mask)

    # Letter "M" (thick strokes).
    w = max(int(size * 0.09), 2)
    left = int(size * 0.30)
    right = int(size * 0.70)
    top = int(size * 0.30)
    bottom = int(size * 0.60)
    mid_x = size // 2
    mid_y = int(size * 0.50)
    draw.line([(left, bottom), (left, top)], fill=STROKE_COLOR + (255,), width=w, joint="curve")
    draw.line([(left, top), (mid_x, mid_y)], fill=STROKE_COLOR + (255,), width=w, joint="curve")
    draw.line([(mid_x, mid_y), (right, top)], fill=STROKE_COLOR + (255,), width=w, joint="curve")
    draw.line([(right, top), (right, bottom)], fill=STROKE_COLOR + (255,), width=w, joint="curve")

    # Document text lines.
    line_h = max(int(size * 0.035), 2)
    line_w = int(size * 0.50)
    x0 = (size - line_w) // 2
    for i, y in enumerate((int(size * 0.68), int(size * 0.76), int(size * 0.84))):
        width = line_w if i < 2 else int(line_w * 0.6)
        draw.rounded_rectangle([x0, y, x0 + width, y + line_h], radius=line_h // 2, fill=LINE_COLOR + (255,))
    return img


def make_base(size: int, master: Image.Image) -> Image.Image:
    """把 master artwork 缩放到 `size` 画布，四周留透明边距（HIG ~10%）。"""
    art_size = max(int(size * ARTWORK_RATIO), 1)
    artwork = master.resize((art_size, art_size), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    offset = (size - art_size) // 2
    canvas.alpha_composite(artwork, (offset, offset))
    return canvas


def _png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def write_icns(path: Path, master: Image.Image) -> None:
    """手工写入 ICNS 经典二进制格式，绕开 Pillow 12 有 bug 的 ICNS 写入器。

    布局（全部大端）：
        'icns' + 文件总长 | 'TOC ' + TOC 长 | TOC 条目(4B type + 4B **文件偏移**)
        | 各条目原始 PNG 数据（位于 TOC 指向的绝对偏移处）

    Pillow 12 写入器的 bug：把每个条目的**长度**而非文件偏移写进 TOC，
    macOS 因此无法定位多尺寸条目。已验证 macOS ImageIO（sips）接受本格式。
    """
    entries = [(code, _png_bytes(make_base(size, master))) for code, size in ICNS_ENTRIES]
    toc_len = len(entries) * 8
    # 布局：'icns'(4) + 总长(4) + 'TOC '(4) + TOC 长(4)，TOC 条目从偏移 16 开始。
    offset = 16 + toc_len
    toc = b""
    payload = b""
    for code, data in entries:
        toc += code.encode("ascii") + struct.pack(">I", offset)
        offset += len(data)
        payload += data
    total = offset
    with path.open("wb") as f:
        f.write(b"icns" + struct.pack(">I", total) + b"TOC " + struct.pack(">I", toc_len) + toc + payload)


def verify_icns(path: Path) -> None:
    """读回校验：'TOC ' chunk 存在、TOC 偏移必须指向尺寸匹配的 PNG 数据。"""
    raw = path.read_bytes()
    assert raw[:4] == b"icns", "bad icns magic"
    (total,) = struct.unpack(">I", raw[4:8])
    assert total == len(raw), f"icns total length mismatch: {total} != {len(raw)}"
    assert raw[8:12] == b"TOC ", f"missing 'TOC ' chunk at offset 8: {raw[8:12]!r}"
    toc_len = int.from_bytes(raw[12:16], "big")
    entries = []
    for i in range(toc_len // 8):
        base = 16 + i * 8
        code = raw[base : base + 4].decode("ascii")
        (offset,) = struct.unpack(">I", raw[base + 4 : base + 8])
        entries.append((code, offset))
    expected_sizes = {code: size for code, size in ICNS_ENTRIES}
    for code, offset in entries:
        img = Image.open(io.BytesIO(raw[offset:]))
        assert img.format == "PNG", f"{code} entry is not PNG"
        assert img.size == (expected_sizes[code],) * 2, f"{code} entry size mismatch: {img.size}"
    print(f"icns verified: {len(entries)} entries, TOC offsets valid")


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # 以 1024 渲染 artwork 作为 master，各尺寸统一缩放（含透明边距）。
    master = render_artwork(1024)

    sizes = {
        "32x32.png": 32,
        "128x128.png": 128,
        "128x128@2x.png": 256,
        "512.png": 512,
    }
    for name, size in sizes.items():
        make_base(size, master).save(OUT_DIR / name)
        print(f"wrote {name}")

    ico_sizes = [16, 24, 32, 48, 64, 128, 256]
    make_base(256, master).save(OUT_DIR / "icon.ico", format="ICO", sizes=[(s, s) for s in ico_sizes])
    print("wrote icon.ico")

    write_icns(OUT_DIR / "icon.icns", master)
    verify_icns(OUT_DIR / "icon.icns")
    print("wrote icon.icns")


if __name__ == "__main__":
    main()
