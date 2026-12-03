"""Access and activity log: logins (also failed ones), file opens, uploads, correspondence, deletions.

Shown to admins on /izleme. Behind Caddy the client address comes from the
forwarded headers (uvicorn runs with --proxy-headers).
"""
import sqlite3

EVENTS = {
    "giris": "Giriş",
    "giris_hatali": "Hatalı giriş denemesi",
    "cikis": "Çıkış",
    "oturum_reddedildi": "Silinmiş kullanıcının oturumu reddedildi",
    "dosya_acildi": "Belge açıldı",
    "video_izlendi": "Video açıldı",
    "yukleme": "Delil yüklendi",
    "sohbet_dosyasi": "Sohbete dosya eklendi",
    "sohbet_silindi": "Sohbet silindi",
    "yazisma": "Yazışma mesajı",
    "talep_durumu": "Talep durumu değişti",
    "kullanici_eklendi": "Kullanıcı eklendi / şifre değişti",
    "kullanici_silindi": "Kullanıcı silindi",
    "profil_guncellendi": "Profil güncellendi",
    "sifre_degisti": "Şifre değiştirildi",
    "sifre_hatali": "Şifre değiştirme reddedildi",
}


def log_once(conn: sqlite3.Connection, event: str, user: str, detail: str, request=None, minutes: int = 10) -> None:
    """Like log(), but skip repeats: a PDF or video opened once makes several (range) requests."""
    recent = conn.execute("SELECT 1 FROM audit WHERE event = ? AND user_name = ? AND detail = ? "
                          "AND ts >= strftime('%Y-%m-%dT%H:%M:%S', 'now', ?)",
                          (event, user, detail, f"-{minutes} minutes")).fetchone()
    if not recent:
        log(conn, event, user, detail, request)


def log(conn: sqlite3.Connection, event: str, user: str | None = None, detail: str = "", request=None) -> None:
    ip = ua = None
    if request is not None:
        ip = request.client.host if request.client else None
        ua = (request.headers.get("user-agent") or "")[:200]
    conn.execute("INSERT INTO audit(user_name, event, detail, ip, user_agent) VALUES (?,?,?,?,?)",
                 (user, event, detail[:500], ip, ua))
    conn.commit()
