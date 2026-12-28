"""Render teks menjadi tulisan tangan di atas kertas yang terlihat natural (tanpa watermark)."""
import io
import random
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

BICUBIC = Image.Resampling.BICUBIC

# Ukuran kertas dalam piksel @150dpi
PAGE_SIZES = {
    "A4": (1240, 1754),
    "A5": (874, 1240),
    "Folio": (1240, 1913),
    "Letter": (1275, 1650),
}

# Pengali ukuran tulisan
TEXT_SCALES = {"Kecil": 0.8, "Sedang": 1.0, "Besar": 1.25}


@dataclass
class Layout:
    w: int
    h: int
    font_size: int

    def __post_init__(self):
        self.line_h = round(self.font_size * 1.45)
        self.off = round(self.line_h * 0.12)  # tulisan sedikit di atas garis
        self.top = round(self.line_h * 2.6)
        self.bottom = self.h - round(self.line_h * 1.5)
        self.right = self.w - round(self.w * 0.07)
        self.margin_x = round(self.w * 0.14)  # garis margin merah
        self.lines_per_page = int((self.bottom - self.top) // self.line_h) + 1


def make_paper(style: str, lay: Layout, rng: random.Random) -> Image.Image:
    nrng = np.random.default_rng(rng.randint(0, 10**9))
    w, h = lay.w, lay.h
    img = np.ones((h, w, 3), dtype=np.float32) * np.array([248, 244, 232], dtype=np.float32)

    # grain halus + bercak kusam
    img += nrng.normal(0, 3.0, (h, w, 1)).astype(np.float32)
    small = nrng.normal(0, 1, (h // 90 + 2, w // 90 + 2)).astype(np.float32)
    blot = np.array(Image.fromarray(small).resize((w, h), BICUBIC))
    img += blot[..., None] * 2.5

    # cahaya tidak rata + vignette seperti difoto
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    cx, cy = rng.uniform(0.3, 0.6), rng.uniform(0.15, 0.4)
    d = (xx / w - cx) ** 2 + (yy / h - cy) ** 2
    img *= (1.03 - 0.12 * d)[..., None]

    paper = Image.fromarray(np.clip(img, 0, 255).astype(np.uint8)).convert("RGB")
    draw = ImageDraw.Draw(paper)

    if style == "bergaris":
        y = lay.top
        while y < h - lay.line_h:
            draw.line([(0, y), (w, y)], fill=(160 + rng.randint(-6, 6), 180, 205), width=2)
            y += lay.line_h
        draw.line([(lay.margin_x, 0), (lay.margin_x, h)], fill=(205, 110, 110), width=2)
    elif style == "kotak":
        step = lay.line_h // 2
        for y in range(lay.top - lay.line_h, h, step):
            draw.line([(0, y), (w, y)], fill=(185, 200, 220), width=1)
        for x in range(lay.margin_x % step, w, step):
            draw.line([(x, 0), (x, h)], fill=(185, 200, 220), width=1)

    return paper.filter(ImageFilter.GaussianBlur(0.5))


def _draw_char(layer, font, ch, x, yb, color, rng, size):
    pad = int(size * 0.5)
    base = int(size * 1.3)
    gw, gh = int(font.getlength(ch)) + pad * 2, int(size * 2)
    glyph = Image.new("RGBA", (gw, gh), (0, 0, 0, 0))
    r, g, b = (max(0, min(255, c + rng.randint(-6, 6))) for c in color)
    ImageDraw.Draw(glyph).text(
        (pad, base), ch, font=font, fill=(r, g, b, rng.randint(215, 255)), anchor="ls"
    )
    glyph = glyph.rotate(rng.uniform(-2.5, 2.5), resample=BICUBIC, center=(pad, base))
    dx, dy = int(x - pad), int(yb - base)
    if 0 <= dx < layer.width - gw and 0 <= dy < layer.height - gh:
        layer.alpha_composite(glyph, dest=(dx, dy))


def _wrap(paragraph, font, max_w, space):
    """Bungkus paragraf jadi baris (list kata). Kata kepanjangan dipecah per huruf."""
    lines, cur, cur_w = [], [], 0.0
    for wd in paragraph.split():
        # pecah kata yang lebih lebar dari satu baris
        pieces, buf = [], ""
        for ch in wd:
            if buf and font.getlength(buf + ch) > max_w:
                pieces.append(buf)
                buf = ch
            else:
                buf += ch
        pieces.append(buf)
        for piece in pieces:
            pw = font.getlength(piece)
            if cur and cur_w + space + pw > max_w:
                lines.append(cur)
                cur, cur_w = [piece], pw
            else:
                cur_w += (space if cur else 0) + pw
                cur.append(piece)
    if cur:
        lines.append(cur)
    return lines


def render_pages(text, font_path, ink=(20, 30, 110), paper="bergaris",
                 page_size="A4", text_scale="Sedang", max_pages=6,
                 align="kiri", fmt="JPEG", seed=None):
    """Return (list_bytes, terpotong).
    align: 'kiri'   = biasa, mulai dari kiri atas.
           'tengah' = di tengah halaman (horizontal & vertikal) bila teks muat satu halaman.
    """
    rng = random.Random(seed)
    w, h = PAGE_SIZES.get(page_size, PAGE_SIZES["A4"])
    font_size = max(18, round(w * 0.036 * TEXT_SCALES.get(text_scale, 1.0)))
    lay = Layout(w, h, font_size)
    font = ImageFont.truetype(font_path, font_size)
    space = font.getlength(" ")
    left = lay.margin_x + round(w * 0.02) if paper == "bergaris" else round(w * 0.09)
    k = font_size / 44  # skala jitter

    text = text.replace("\t", "    ").replace("\r", "")
    all_lines = []
    for para in text.split("\n"):
        wrapped = _wrap(para, font, lay.right - left, space)
        all_lines.extend(wrapped if wrapped else [[]])
    while all_lines and not all_lines[-1]:
        all_lines.pop()
    if not all_lines:
        return [], False

    n = lay.lines_per_page
    chunks = [all_lines[i:i + n] for i in range(0, len(all_lines), n)]
    truncated = len(chunks) > max_pages
    chunks = chunks[:max_pages]

    pages = []
    for chunk in chunks:
        layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))

        # posisi tengah vertikal: hanya bila seluruh teks muat di satu halaman,
        # digeser per baris supaya tulisan tetap tepat di atas garis kertas
        row_off = 0
        if align == "tengah" and len(chunks) == 1:
            k_lines = len(chunk)
            want = (h / 2 + 0.35 * lay.line_h + lay.off - lay.top) / lay.line_h - (k_lines - 1) / 2
            row_off = max(0, min(lay.lines_per_page - k_lines, round(want)))

        for i, words in enumerate(chunk):
            if not words:
                continue
            yb = lay.top + (i + row_off) * lay.line_h - lay.off
            if align == "tengah":
                line_w = sum(font.getlength(wd) for wd in words) + space * 1.125 * (len(words) - 1)
                x = left + max(0.0, (lay.right - left - line_w) / 2) + rng.uniform(-4, 4) * k
            else:
                x = left + rng.uniform(-4, 8) * k
            x0 = x
            slope = rng.uniform(-0.008, 0.008)
            for wd in words:
                wdy = rng.uniform(-2, 2) * k
                for ch in wd:
                    y = yb + wdy + slope * (x - x0) + rng.uniform(-0.8, 0.8) * k
                    _draw_char(layer, font, ch, x, y, ink, rng, font_size)
                    x += font.getlength(ch) + rng.uniform(-0.8, 0.8) * k
                x += space * rng.uniform(0.9, 1.35)

        base = make_paper(paper, lay, rng).convert("RGBA")
        out = Image.alpha_composite(base, layer.filter(ImageFilter.GaussianBlur(0.6)))

        arr = np.asarray(out.convert("RGB"), dtype=np.float32)
        arr = arr + np.random.default_rng(rng.randint(0, 10**9)).normal(0, 2, arr.shape[:2] + (1,))
        final = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
        buf = io.BytesIO()
        if fmt == "PNG":
            final.save(buf, "PNG", optimize=True)
        else:
            final.save(buf, "JPEG", quality=93)
        pages.append(buf.getvalue())

    return pages, truncated


def render_font_sampler(fonts: dict, sample="Halo, ini contoh tulisanku", page_size="A4", seed=1):
    """Gambar contoh: satu baris per font, bernomor sesuai tombol pilihan. Return bytes JPEG."""
    rng = random.Random(seed)
    w, h = PAGE_SIZES[page_size]
    base_size = round(w * 0.036)
    lay = Layout(w, h, base_size)
    left = lay.margin_x + round(w * 0.02)
    max_w = lay.right - left
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    for n, (name, path) in enumerate(list(fonts.items())[: lay.lines_per_page], 1):
        try:
            text = f"{n}. {sample}"
            size = base_size
            f = ImageFont.truetype(path, size)
            while f.getlength(text) > max_w and size > 16:
                size -= 2
                f = ImageFont.truetype(path, size)
            yb = lay.top + (n - 1) * lay.line_h - lay.off
            x = float(left)
            for ch in text:
                _draw_char(layer, f, ch, x, yb + rng.uniform(-0.8, 0.8), (20, 30, 110), rng, size)
                x += f.getlength(ch) + rng.uniform(-0.8, 0.8)
        except Exception:
            continue

    base = make_paper("bergaris", lay, rng).convert("RGBA")
    out = Image.alpha_composite(base, layer.filter(ImageFilter.GaussianBlur(0.6))).convert("RGB")
    buf = io.BytesIO()
    out.save(buf, "JPEG", quality=90)
    return buf.getvalue()