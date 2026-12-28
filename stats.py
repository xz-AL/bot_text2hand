"""Statistik ringan: jumlah pengguna dan jumlah tulisan. Hanya menyimpan ID Telegram.

Lihat tanpa Telegram:  python stats.py
"""
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path


class Stats:
    def __init__(self, path, tz_hours: int = 7):
        self.path = str(path)
        self.lock = threading.Lock()
        self.tz = timezone(timedelta(hours=tz_hours))
        self._exec("""CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL)""")
        self._exec("""CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, user_id INTEGER, pages INTEGER)""")
        self._exec("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")

    def _now(self) -> datetime:
        return datetime.now(self.tz)

    def _exec(self, sql, params=()):
        with self.lock:
            con = sqlite3.connect(self.path)
            try:
                con.execute(sql, params)
                con.commit()
            finally:
                con.close()

    def _one(self, sql, params=()):
        with self.lock:
            con = sqlite3.connect(self.path)
            try:
                return con.execute(sql, params).fetchone()[0] or 0
            finally:
                con.close()

    # ---- admin ----
    def admins(self) -> set:
        with self.lock:
            con = sqlite3.connect(self.path)
            try:
                row = con.execute("SELECT value FROM settings WHERE key='admins'").fetchone()
            finally:
                con.close()
        return {int(x) for x in (row[0] if row and row[0] else "").split(",") if x.strip().isdigit()}

    def add_admin(self, user_id: int):
        ids = self.admins() | {int(user_id)}
        self._exec("INSERT OR REPLACE INTO settings (key, value) VALUES ('admins', ?)",
                   (",".join(str(i) for i in sorted(ids)),))

    # ---- pencatatan ----
    def touch_user(self, user_id: int):
        ts = self._now().strftime("%Y-%m-%d %H:%M:%S")
        self._exec(
            """INSERT INTO users (user_id, first_seen, last_seen) VALUES (?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET last_seen = excluded.last_seen""",
            (user_id, ts, ts))

    def log_generation(self, user_id: int, pages: int):
        ts = self._now().strftime("%Y-%m-%d %H:%M:%S")
        self._exec("INSERT INTO events (ts, user_id, pages) VALUES (?, ?, ?)", (ts, user_id, pages))

    # ---- laporan ----
    def report(self) -> str:
        now = self._now()
        today = now.strftime("%Y-%m-%d")
        total = self._one("SELECT COUNT(*) FROM users")
        new_today = self._one("SELECT COUNT(*) FROM users WHERE substr(first_seen,1,10)=?", (today,))
        active_today = self._one("SELECT COUNT(*) FROM users WHERE substr(last_seen,1,10)=?", (today,))
        gen_total = self._one("SELECT COUNT(*) FROM events")
        gen_today = self._one("SELECT COUNT(*) FROM events WHERE substr(ts,1,10)=?", (today,))
        return (f"📊 Statistik bot ({now.strftime('%d %b %Y %H:%M')})\n\n"
                f"👥 Total pengguna: {total}\n"
                f"• Baru hari ini: {new_today}\n"
                f"• Aktif hari ini: {active_today}\n\n"
                f"🖼 Tulisan dibuat: {gen_total} (hari ini {gen_today})")


if __name__ == "__main__":
    db = Path(__file__).parent / "stats.db"
    print(Stats(db).report() if db.exists() else "Belum ada data (stats.db belum dibuat).")