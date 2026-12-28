import asyncio
import io
import logging
import os
import secrets
from pathlib import Path

import httpx
from dotenv import load_dotenv
from telegram import (InlineKeyboardButton as Btn, InlineKeyboardMarkup,
                      InputMediaPhoto, Update)
from telegram.error import BadRequest
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler,
                          ContextTypes, MessageHandler, PicklePersistence, TypeHandler, filters)
from telegram.request import HTTPXRequest

from handwriting import PAGE_SIZES, TEXT_SCALES, render_font_sampler, render_pages
from stats import Stats

BASE = Path(__file__).parent
load_dotenv(BASE / ".env")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("tulisan-bot")
# jangan catat URL permintaan (URL Telegram memuat token bot)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

# ---- pengaturan (ubah di sini kalau perlu) ----
FONT_DIR = BASE / "fonts"
MAX_PAGES = 6        # maksimal halaman per permintaan
MAX_CHARS = 8000     # maksimal karakter per pesan
MAX_PARALLEL = 2     # jumlah gambar yang dibuat bersamaan
TZ_HOURS = 7         # zona waktu statistik (7 = WIB)

RENDER_LIMIT = asyncio.Semaphore(MAX_PARALLEL)
STATS = Stats(BASE / "stats.db", TZ_HOURS)
ADMIN_CODE = None  # diisi saat bot dijalankan kalau belum ada admin

INKS = {"Biru": (20, 30, 110), "Hitam": (25, 25, 30), "Biru Tua": (10, 20, 70)}
ALIGN_MODES = {"Biasa (kiri atas)": "kiri", "Tengah halaman": "tengah"}

# Urutan langkah: (kunci, judul, pilihan statis)
STEPS = [
    ("font", "Pilih font", None),
    ("size", "Pilih ukuran kertas", list(PAGE_SIZES)),
    ("paper", "Pilih jenis kertas", ["bergaris", "polos", "kotak"]),
    ("align", "Pilih posisi tulisan", list(ALIGN_MODES)),
    ("scale", "Pilih ukuran tulisan", list(TEXT_SCALES)),
    ("ink", "Pilih warna tinta", list(INKS)),
]
LABELS = {"font": "Font", "size": "Kertas", "paper": "Jenis kertas",
          "align": "Posisi tulisan", "scale": "Ukuran tulisan", "ink": "Tinta"}
KEYS = [s[0] for s in STEPS]

VALID_FONT_HEADERS = (b"\x00\x01\x00\x00", b"OTTO", b"true", b"ttcf")
_warned_fonts: set = set()


def _is_valid_font(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            ok = f.read(4) in VALID_FONT_HEADERS
    except OSError:
        ok = False
    if not ok and path.name not in _warned_fonts:
        _warned_fonts.add(path.name)
        log.warning("File %s bukan font yang valid, dilewati. Hapus atau unduh ulang.", path.name)
    return ok


def list_fonts() -> dict:
    return {p.stem: str(p) for p in sorted(FONT_DIR.glob("*"))
            if p.suffix.lower() in (".ttf", ".otf") and _is_valid_font(p)}


def choices(key: str) -> list:
    if key == "font":
        return list(list_fonts())
    return next(s[2] for s in STEPS if s[0] == key)


def settings_ok(ctx) -> bool:
    d = ctx.user_data
    return bool(d.get("ready")) and all(d.get(k) in choices(k) for k in KEYS)


def step_text(i: int) -> str:
    return f"Langkah {i + 1} dari {len(STEPS)}\n{STEPS[i][1]}:"


def step_kb(ctx, i: int) -> InlineKeyboardMarkup:
    key = STEPS[i][0]
    cur = ctx.user_data.get(key)
    btns = []
    for n, opt in enumerate(choices(key)):
        label = f"{n + 1}. {opt}" if key == "font" else opt
        if opt == cur:
            label = "✅ " + label
        btns.append(Btn(label, callback_data=f"pick:{key}:{n}"))
    per_row = 2 if (key == "font" or len(btns) > 3) else len(btns)
    rows = [btns[j:j + per_row] for j in range(0, len(btns), per_row)]
    if i > 0:
        rows.append([Btn("« Kembali", callback_data=f"back:{key}")])
    return InlineKeyboardMarkup(rows)


def summary_text(ctx) -> str:
    d = ctx.user_data
    lines = "\n".join(f"• {LABELS[k]}: {d.get(k)}" for k in KEYS)
    return (f"Siap! ✅\n\n{lines}\n\n"
            "Sekarang kirim teks yang mau ditulis: tempel atau ketik pesannya.\n"
            "Tips: tiap baris baru di pesanmu tetap jadi baris baru di kertas (cocok untuk puisi).")


async def safe_edit(q, text, kb=None):
    try:
        await q.edit_message_text(text, reply_markup=kb)
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            raise


_preview_cache: dict = {}


async def send_font_preview(msg):
    fonts = list_fonts()
    key = tuple((n, os.path.getmtime(p)) for n, p in fonts.items())
    try:
        if key not in _preview_cache:
            _preview_cache.clear()
            _preview_cache[key] = await asyncio.to_thread(render_font_sampler, fonts)
        photo = io.BytesIO(_preview_cache[key])
        photo.name = "contoh_font.jpg"
        await msg.reply_photo(photo, caption="Contoh tiap font. Pilih nomornya di tombol bawah 👇")
    except Exception:
        log.exception("Gagal membuat contoh font")


# ---------------- alur pemakai ----------------
async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    ctx.user_data["ready"] = False
    if not list_fonts():
        await msg.reply_text("Belum ada font. Taruh file .ttf di folder fonts/ lalu kirim /start lagi.")
        return
    await msg.reply_text(
        "Halo! Ini bot tulisan tangan ✍️\n"
        "Aku tanya beberapa pilihan dulu, tinggal tap tombolnya.\n\n")
    await send_font_preview(msg)
    await msg.reply_text(step_text(0), reply_markup=step_kb(ctx, 0))


async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    parts = q.data.split(":")
    action = parts[0]

    if action == "pick":
        key, idx = parts[1], int(parts[2])
        if key not in KEYS or not 0 <= idx < len(choices(key)):
            ctx.user_data["ready"] = False
            await safe_edit(q, step_text(0), step_kb(ctx, 0))
            return
        ctx.user_data[key] = choices(key)[idx]
        i = KEYS.index(key)
        if i + 1 < len(STEPS):
            await safe_edit(q, step_text(i + 1), step_kb(ctx, i + 1))
        else:
            ctx.user_data["ready"] = True
            await safe_edit(q, summary_text(ctx),
                            InlineKeyboardMarkup([[Btn("🔄 Pilih ulang", callback_data="restart")]]))

    elif action == "back":
        i = max(0, KEYS.index(parts[1]) - 1)
        await safe_edit(q, step_text(i), step_kb(ctx, i))

    elif action == "restart":
        ctx.user_data["ready"] = False
        await safe_edit(q, step_text(0), step_kb(ctx, 0))


async def deliver(msg, ctx, text: str, user_id: int = 0):
    d = ctx.user_data
    fonts = list_fonts()
    status = await msg.reply_text("Sedang menulis... ✍️")
    try:
        async with RENDER_LIMIT:
            pages, truncated = await asyncio.to_thread(
                render_pages, text, fonts[d["font"]],
                ink=INKS[d["ink"]], paper=d["paper"], page_size=d["size"],
                text_scale=d["scale"], max_pages=MAX_PAGES,
                align=ALIGN_MODES[d["align"]], fmt="JPEG",
            )
        if not pages:
            await status.edit_text("Tidak ada teks yang bisa ditulis.")
            return

        files = [io.BytesIO(b) for b in pages]
        for n, f in enumerate(files, 1):
            f.name = f"tulisan_{n}.jpg"

        if len(files) == 1:
            await msg.reply_photo(files[0])
        else:
            for n in range(0, len(files), 10):
                await msg.reply_media_group([InputMediaPhoto(f) for f in files[n:n + 10]])

        if truncated:
            await msg.reply_text(f"Teks dipotong sampai {MAX_PAGES} halaman. Kirim sisanya di pesan berikutnya.")
        await status.delete()

        try:
            STATS.log_generation(user_id, len(pages))
        except Exception:
            log.exception("Gagal mencatat statistik")

        await msg.reply_text(
            "Selesai ✅\nKirim teks lagi untuk pakai pengaturan yang sama, "
            "atau ketik /start untuk bikin dari awal.",
            reply_markup=InlineKeyboardMarkup([[Btn("🔄 Pilih ulang", callback_data="restart")]]))
    except Exception:
        log.exception("Gagal render")
        await status.edit_text("Maaf, terjadi kesalahan saat membuat gambar. Coba lagi ya.")


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    text = msg.text.strip()
    if not text:
        await msg.reply_text("Teksnya kosong. Kirim teks yang mau ditulis ya.")
        return
    if len(text) > MAX_CHARS:
        await msg.reply_text(f"Teks terlalu panjang (maks {MAX_CHARS} karakter). Pecah jadi beberapa pesan ya.")
        return
    if not settings_ok(ctx):
        await msg.reply_text("Pilih pengaturannya dulu ya. Ketik /start lalu tap tombolnya.")
        return
    await deliver(msg, ctx, text, update.effective_user.id)


# ---------------- pencatatan & admin ----------------
async def track(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    if u and not u.is_bot:
        try:
            STATS.touch_user(u.id)
        except Exception:
            log.exception("Gagal mencatat pengguna")


def is_admin(user_id: int) -> bool:
    return user_id in STATS.admins()


async def admin_only(update: Update) -> bool:
    if is_admin(update.effective_user.id):
        return True
    await update.message.reply_text("Perintah ini hanya untuk admin.")
    return False


async def cmd_admin(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    admins = STATS.admins()
    if uid in admins:
        await update.message.reply_text(
            "Kamu sudah jadi admin ✅\nKetik /statistik untuk melihat jumlah pengguna.")
    elif admins:
        await update.message.reply_text("Perintah ini hanya untuk admin.")
    elif ADMIN_CODE and ctx.args and secrets.compare_digest(ctx.args[0], ADMIN_CODE):
        STATS.add_admin(uid)
        log.info("Admin terdaftar: %s", uid)
        await update.message.reply_text(
            "Kamu sekarang admin ✅\nKetik /statistik untuk melihat jumlah pengguna.")
    else:
        await update.message.reply_text(
            "Kirim: /admin KODE\nKode admin tampil di terminal tempat bot dijalankan.")


async def cmd_stat(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if await admin_only(update):
        await update.message.reply_text(await asyncio.to_thread(STATS.report))


def main():
    global ADMIN_CODE
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("BOT_TOKEN belum diisi. Buat file .env berisi: BOT_TOKEN=tokenkamu")
    FONT_DIR.mkdir(exist_ok=True)
    persistence = PicklePersistence(filepath=str(BASE / "settings.pkl"))

    # paksa IPv4 (IPv6 di sebagian jaringan lambat/tidak tersedia)
    def make_request(read, write):
        return HTTPXRequest(
            connect_timeout=30, read_timeout=read, write_timeout=write, pool_timeout=30,
            httpx_kwargs={"transport": httpx.AsyncHTTPTransport(local_address="0.0.0.0")},
        )

    app = (Application.builder().token(token).persistence(persistence)
           .request(make_request(30, 60)).get_updates_request(make_request(40, 40)).build())

    app.add_handler(TypeHandler(Update, track), group=-1)
    app.add_handler(CommandHandler(["start", "menu", "pengaturan"], start))
    app.add_handler(CommandHandler("admin", cmd_admin))
    app.add_handler(CommandHandler(["statistik", "stats"], cmd_stat))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

    if not STATS.admins():
        ADMIN_CODE = secrets.token_hex(4)
        print(f"\n>>> Belum ada admin. Kirim ke bot di Telegram:  /admin {ADMIN_CODE}\n", flush=True)
    log.info("Bot berjalan...")
    app.run_polling()


if __name__ == "__main__":
    main()