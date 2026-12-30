"""
Arama Engelleyici - Windows için yasaklı kelime/arama engelleyici.
CustomTkinter arayüzü, pystray sistem tepsisi, win32gui ile pencere izleme.
"""

import ctypes
import hashlib
import hmac
import json
import logging
import os
import queue
import secrets
import sys
import threading
import time
import uuid
import winreg
from copy import deepcopy
from pathlib import Path
from tkinter import messagebox, simpledialog

import customtkinter as ctk
import psutil
import pystray
import win32gui
import win32process
from PIL import Image, ImageDraw

try:
    import uiautomation as AUTO  # Chromium adres çubuğunu okumak için (isteğe bağlı)
except Exception:
    AUTO = None


# ----------------------------------------------------------------------------
# Sabitler
# ----------------------------------------------------------------------------
APP_NAME = "AramaEngelleyici"
APP_TITLE = "Arama Engelleyici"
MUTEX_NAME = "Local\\AramaEngelleyiciTekKopya"
DATA_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / APP_NAME
DATA_FILE = DATA_DIR / "veri.json"
LOG_FILE = DATA_DIR / "log.txt"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

BROWSERS = {
    "chrome.exe", "msedge.exe", "firefox.exe",
    "opera.exe", "opera_gx.exe", "brave.exe", "vivaldi.exe",
}
CHROMIUM = {"chrome.exe", "msedge.exe", "opera.exe", "opera_gx.exe", "brave.exe", "vivaldi.exe"}

MODE_CLOSE = "close"
MODE_WARN = "warn"
MODE_LABELS = {"Sekmeyi kapat": MODE_CLOSE, "Uyar": MODE_WARN}

# Türkçe harfler için büyük/küçük ve i/ı, ş/s gibi farkları yok sayan dönüşüm
TR_FOLD = str.maketrans({
    "İ": "i", "I": "i", "ı": "i",
    "Ş": "s", "ş": "s", "Ğ": "g", "ğ": "g",
    "Ü": "u", "ü": "u", "Ö": "o", "ö": "o",
    "Ç": "c", "ç": "c",
})

log = logging.getLogger(APP_NAME)


def setup_logging():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=str(LOG_FILE),
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        encoding="utf-8",
    )


def fold(text: str) -> str:
    return text.translate(TR_FOLD).lower()


def hash_password(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), 200_000
    ).hex()


# ----------------------------------------------------------------------------
# Veri katmanı (JSON)
# ----------------------------------------------------------------------------
class Store:
    def __init__(self):
        self.lock = threading.RLock()
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.data = {
            "words": [],
            "mode": MODE_CLOSE,
            "protection": False,
            "password": None,
            "autostart": False,
        }
        if DATA_FILE.exists():
            try:
                with open(DATA_FILE, "r", encoding="utf-8") as f:
                    self.data.update(json.load(f))
            except (OSError, json.JSONDecodeError):
                log.exception("veri.json okunamadı, varsayılanlar kullanılıyor")

    def _save(self):
        tmp = DATA_FILE.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, DATA_FILE)

    def get(self, key):
        with self.lock:
            return deepcopy(self.data.get(key))

    def set(self, key, value):
        with self.lock:
            self.data[key] = value
            self._save()

    # Kelimeler
    def get_words(self):
        return self.get("words") or []

    def add_word(self, word: str):
        with self.lock:
            self.data["words"].append({"id": uuid.uuid4().hex, "word": word, "active": True})
            self._save()
        log.info("Kelime eklendi: %s", word)

    def set_active(self, word_id: str, active: bool):
        with self.lock:
            for w in self.data["words"]:
                if w["id"] == word_id:
                    w["active"] = active
            self._save()

    def delete_word(self, word_id: str):
        with self.lock:
            self.data["words"] = [w for w in self.data["words"] if w["id"] != word_id]
            self._save()

    def word_exists(self, word: str) -> bool:
        target = fold(word)
        return any(fold(w["word"]) == target for w in self.get_words())

    def find_blocked(self, text: str):
        if not text:
            return None
        haystack = fold(text)
        with self.lock:
            for w in self.data["words"]:
                if w["active"] and fold(w["word"]) in haystack:
                    return w["word"]
        return None

    # Şifre
    def has_password(self) -> bool:
        return bool(self.get("password"))

    def set_password(self, password: str):
        salt = secrets.token_hex(16)
        with self.lock:
            self.data["password"] = {"salt": salt, "hash": hash_password(password, salt)}
            self._save()

    def check_password(self, password: str) -> bool:
        p = self.get("password")
        if not p:
            return False
        return hmac.compare_digest(hash_password(password, p["salt"]), p["hash"])


# ----------------------------------------------------------------------------
# Windows yardımcıları
# ----------------------------------------------------------------------------
user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
VK_CONTROL, VK_W = 0x11, 0x57
KEYEVENTF_KEYUP = 0x0002
ERROR_ALREADY_EXISTS = 183


def send_ctrl_w():
    """Ön plandaki pencerede aktif sekmeyi kapatır."""
    user32.keybd_event(VK_CONTROL, 0, 0, 0)
    user32.keybd_event(VK_W, 0, 0, 0)
    user32.keybd_event(VK_W, 0, KEYEVENTF_KEYUP, 0)
    user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)


def set_autostart(enable: bool):
    if getattr(sys, "frozen", False):
        cmd = f'"{sys.executable}" --gizli'
    else:
        cmd = f'"{sys.executable}" "{os.path.abspath(sys.argv[0])}" --gizli'
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enable:
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(key, APP_NAME)
            except FileNotFoundError:
                pass


def single_instance() -> bool:
    """Programın ikinci kez açılmasını engeller. Mutex tutamacı süreç boyunca açık kalır."""
    kernel32.CreateMutexW(None, False, MUTEX_NAME)
    return kernel32.GetLastError() != ERROR_ALREADY_EXISTS


# ----------------------------------------------------------------------------
# Arka plan izleyici
# ----------------------------------------------------------------------------
class Monitor(threading.Thread):
    CHECK_INTERVAL = 0.5     # saniye: pencere kontrol aralığı
    URL_INTERVAL = 2.0       # saniye: adres çubuğu okuma aralığı (UIA yavaş olabilir)
    ACTION_COOLDOWN = 1.2    # saniye: iki kapatma arasında bekleme

    def __init__(self, store: Store, ui_queue: queue.Queue):
        super().__init__(daemon=True)
        self.store = store
        self.ui_queue = ui_queue
        self.stop_event = threading.Event()
        self.last_title = None
        self.last_action = 0.0
        self.last_url_read = 0.0
        self.last_url = ""
        self.last_error_log = 0.0
        self.warned = set()

    def run(self):
        log.info("İzleyici başladı. UIAutomation: %s", "var" if AUTO else "yok")
        # uiautomation COM kullandığı için her thread kendi COM ortamını başlatmalı
        if AUTO is not None:
            try:
                with AUTO.UIAutomationInitializerInThread():
                    self._loop()
                return
            except Exception:
                log.exception("UIAutomation başlatılamadı, URL okuması kapalı")
        self._loop()

    def _loop(self):
        while not self.stop_event.is_set():
            try:
                self._check()
            except Exception:
                # Aynı hatayı saniyede yüzlerce kez yazmamak için 30 saniyede bir kaydet
                if time.time() - self.last_error_log > 30:
                    log.exception("İzleme hatası")
                    self.last_error_log = time.time()
            self.stop_event.wait(self.CHECK_INTERVAL)

    def _check(self):
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd or not win32gui.IsWindowVisible(hwnd):
            return

        proc = self._process_name(hwnd)
        if proc not in BROWSERS:
            return

        title = win32gui.GetWindowText(hwnd)
        if title != self.last_title:
            self.last_title = title
            log.info("Tarayıcı penceresi: %s | Başlık: %s", proc, title)
            self.ui_queue.put(("seen", f"{proc} | {title}"))

        if time.time() - self.last_action < self.ACTION_COOLDOWN:
            return

        # 1) Önce başlığa bak (hızlı)
        hit = self.store.find_blocked(title)
        url = ""

        # 2) Başlıkta yoksa adres çubuğuna bak (yavaş, aralıklı)
        if not hit and time.time() - self.last_url_read > self.URL_INTERVAL:
            self.last_url_read = time.time()
            url = self._read_url(hwnd, proc)
            if url != self.last_url:
                self.last_url = url
                log.info("Adres çubuğu: %s", url)
            hit = self.store.find_blocked(url)

        if not hit:
            return

        if self.store.get("mode") == MODE_CLOSE:
            self.last_action = time.time()
            # Tuş kombinasyonunun doğru pencereye gitmesi için tarayıcıyı öne al
            try:
                win32gui.SetForegroundWindow(hwnd)
            except Exception:
                pass
            time.sleep(0.15)
            send_ctrl_w()
            log.info("Sekme kapatıldı. Eşleşen kelime: %s | Başlık: %s", hit, title)
            self.ui_queue.put(("info", f"'{hit}' içeren sekme kapatıldı."))
        else:
            key = (hwnd, title, url)
            if key in self.warned:
                return
            if len(self.warned) > 500:
                self.warned.clear()
            self.warned.add(key)
            log.info("Uyarı gösterildi. Eşleşen kelime: %s | Başlık: %s", hit, title)
            self.ui_queue.put(("warn", hit))

    @staticmethod
    def _process_name(hwnd) -> str:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        return psutil.Process(pid).name().lower()

    @staticmethod
    def _read_url(hwnd, proc_name: str) -> str:
        """Chromium tarayıcılarda adres çubuğu değerini UI Automation ile okur."""
        if AUTO is None or proc_name not in CHROMIUM:
            return ""
        try:
            window = AUTO.ControlFromHandle(hwnd)
            for name in ("Adres ve arama çubuğu", "Address and search bar"):
                edit = window.EditControl(searchDepth=15, Name=name)
                if edit.Exists(0, 0):
                    return edit.GetValuePattern().Value or ""
        except Exception:
            log.debug("Adres çubuğu okunamadı", exc_info=True)
        return ""


# ----------------------------------------------------------------------------
# Arayüz
# ----------------------------------------------------------------------------
class App(ctk.CTk):
    def __init__(self, store: Store, ui_queue: queue.Queue, on_exit):
        super().__init__()
        self.store = store
        self.ui_queue = ui_queue
        self.on_exit = on_exit

        self.title(APP_TITLE)
        self.geometry("580x760")
        self.minsize(540, 680)
        self.protocol("WM_DELETE_WINDOW", self.hide_window)  # X: tepsiye gizle
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(4, weight=1)

        # Başlık
        ctk.CTkLabel(self, text=APP_TITLE,
                     font=ctk.CTkFont(size=24, weight="bold")).grid(
            row=0, column=0, padx=20, pady=(18, 0), sticky="w")
        ctk.CTkLabel(self, text="Yasaklı kelime içeren tarayıcı sekmeleri engellenir.",
                     text_color="gray70").grid(row=1, column=0, padx=20, pady=(0, 6), sticky="w")

        # Ayarlar
        sf = ctk.CTkFrame(self)
        sf.grid(row=2, column=0, padx=20, pady=8, sticky="ew")
        sf.grid_columnconfigure((0, 1), weight=1)

        self.prot_var = ctk.BooleanVar(value=store.get("protection"))
        ctk.CTkSwitch(sf, text="Şifre koruması", variable=self.prot_var,
                      command=self.on_protection).grid(
            row=0, column=0, padx=14, pady=(12, 6), sticky="w")

        self.auto_var = ctk.BooleanVar(value=store.get("autostart"))
        ctk.CTkSwitch(sf, text="Bilgisayar açılınca otomatik başlat",
                      variable=self.auto_var, command=self.on_autostart).grid(
            row=0, column=1, padx=14, pady=(12, 6), sticky="w")

        ctk.CTkLabel(sf, text="Eşleşme durumunda:").grid(
            row=1, column=0, padx=14, pady=(4, 12), sticky="w")
        self.mode_seg = ctk.CTkSegmentedButton(sf, values=list(MODE_LABELS.keys()),
                                               command=self.on_mode)
        current_label = next((k for k, v in MODE_LABELS.items()
                              if v == store.get("mode")), "Sekmeyi kapat")
        self.mode_seg.set(current_label)
        self.mode_seg.grid(row=1, column=1, padx=14, pady=(4, 12), sticky="e")

        # Kelime ekleme
        af = ctk.CTkFrame(self, fg_color="transparent")
        af.grid(row=3, column=0, padx=20, pady=4, sticky="ew")
        af.grid_columnconfigure(0, weight=1)
        self.entry = ctk.CTkEntry(af, placeholder_text="Yasaklı kelime veya ifade ekleyin...")
        self.entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.entry.bind("<Return>", lambda e: self.add_word())
        ctk.CTkButton(af, text="Ekle", width=90, command=self.add_word).grid(row=0, column=1)

        # Kelime listesi
        self.list_frame = ctk.CTkScrollableFrame(self, label_text="Yasaklı kelimeler")
        self.list_frame.grid(row=4, column=0, padx=20, pady=8, sticky="nsew")

        # Son görülen tarayıcı penceresi (hata ayıklama için)
        self.seen_label = ctk.CTkLabel(self, text="Son görülen tarayıcı penceresi: henüz yok",
                                       text_color="gray70", anchor="w", wraplength=520)
        self.seen_label.grid(row=5, column=0, padx=20, pady=(0, 4), sticky="ew")

        # Alt bar
        bf = ctk.CTkFrame(self, fg_color="transparent")
        bf.grid(row=6, column=0, padx=20, pady=(4, 14), sticky="ew")
        bf.grid_columnconfigure(0, weight=1)
        self.status = ctk.CTkLabel(bf, text="", anchor="w", text_color="gray70")
        self.status.grid(row=0, column=0, sticky="w")
        ctk.CTkButton(bf, text="Günlük", width=80,
                      command=self.open_log).grid(row=0, column=1, padx=4)
        ctk.CTkButton(bf, text="Şifreyi değiştir", width=130,
                      command=self.change_password).grid(row=0, column=2, padx=4)
        ctk.CTkButton(bf, text="Programdan çık", width=130,
                      fg_color="#b33a3a", hover_color="#8f2c2c",
                      command=self.request_quit).grid(row=0, column=3, padx=4)

        self.refresh_list()
        self.set_status("Arka planda izleniyor.")
        self.after(200, self.poll_queue)

    # --- Yardımcılar -------------------------------------------------------
    def set_status(self, text: str):
        self.status.configure(text=text)

    def open_log(self):
        try:
            os.startfile(str(LOG_FILE))
        except OSError:
            messagebox.showinfo("Günlük", f"Günlük dosyası henüz yok:\n{LOG_FILE}", parent=self)

    def require_password(self, prompt: str) -> bool:
        """Koruma açıksa şifre ister. Kapalıysa her zaman True döner."""
        if not self.store.get("protection"):
            return True
        pw = simpledialog.askstring("Şifre", prompt, show="*", parent=self)
        if pw is None:
            return False
        if self.store.check_password(pw):
            return True
        messagebox.showerror("Hata", "Şifre yanlış.", parent=self)
        return False

    def ask_new_password(self):
        p1 = simpledialog.askstring("Yeni şifre", "Yeni şifreyi girin (en az 4 karakter):",
                                    show="*", parent=self)
        if not p1:
            return None
        if len(p1) < 4:
            messagebox.showwarning("Uyarı", "Şifre en az 4 karakter olmalı.", parent=self)
            return None
        p2 = simpledialog.askstring("Yeni şifre", "Şifreyi tekrar girin:",
                                    show="*", parent=self)
        if p1 != p2:
            messagebox.showerror("Hata", "Şifreler eşleşmedi.", parent=self)
            return None
        return p1

    # --- Ayar olayları ------------------------------------------------------
    def on_protection(self):
        if self.prot_var.get():
            if not self.store.has_password():
                pw = self.ask_new_password()
                if not pw:
                    self.prot_var.set(False)
                    return
                self.store.set_password(pw)
            self.store.set("protection", True)
            self.set_status("Şifre koruması açık.")
        else:
            if not self.require_password("Korumayı kapatmak için şifreyi girin:"):
                self.prot_var.set(True)
                return
            self.store.set("protection", False)
            self.set_status("Şifre koruması kapalı.")

    def on_autostart(self):
        enable = self.auto_var.get()
        try:
            set_autostart(enable)
        except OSError as e:
            log.exception("Otomatik başlatma ayarlanamadı")
            messagebox.showerror("Hata", f"Başlangıç ayarı yapılamadı:\n{e}", parent=self)
            self.auto_var.set(not enable)
            return
        self.store.set("autostart", enable)
        self.set_status("Otomatik başlatma açık." if enable else "Otomatik başlatma kapalı.")

    def on_mode(self, value: str):
        self.store.set("mode", MODE_LABELS.get(value, MODE_CLOSE))

    def change_password(self):
        if self.store.has_password() and not self.require_password("Mevcut şifreyi girin:"):
            return
        pw = self.ask_new_password()
        if pw:
            self.store.set_password(pw)
            self.set_status("Şifre güncellendi.")

    # --- Kelime listesi -----------------------------------------------------
    def add_word(self):
        word = self.entry.get().strip()
        if not word:
            return
        if self.store.word_exists(word):
            messagebox.showinfo("Bilgi", "Bu kelime zaten listede.", parent=self)
            return
        self.store.add_word(word)
        self.entry.delete(0, "end")
        self.refresh_list()

    def toggle_word(self, word_id: str, var: ctk.BooleanVar):
        self.store.set_active(word_id, var.get())

    def delete_word(self, word_id: str):
        if not self.require_password("Kelimeyi silmek için şifreyi girin:"):
            self.refresh_list()  # Checkbox durumunu geri al
            return
        self.store.delete_word(word_id)
        self.refresh_list()

    def refresh_list(self):
        for child in self.list_frame.winfo_children():
            child.destroy()
        words = self.store.get_words()
        if not words:
            ctk.CTkLabel(self.list_frame, text="Henüz yasaklı kelime yok.",
                         text_color="gray").pack(pady=20)
            return
        for item in words:
            row = ctk.CTkFrame(self.list_frame)
            row.pack(fill="x", padx=4, pady=3)
            var = ctk.BooleanVar(value=item["active"])
            ctk.CTkCheckBox(
                row, text=item["word"], variable=var,
                command=lambda i=item["id"], v=var: self.toggle_word(i, v),
            ).pack(side="left", padx=10, pady=8)
            ctk.CTkButton(
                row, text="Sil", width=60, fg_color="#b33a3a", hover_color="#8f2c2c",
                command=lambda i=item["id"]: self.delete_word(i),
            ).pack(side="right", padx=8, pady=6)

    # --- Pencere ------------------------------------------------------------
    def show_window(self):
        self.deiconify()
        self.lift()
        self.focus_force()

    def hide_window(self):
        self.withdraw()

    def request_quit(self):
        if not self.require_password("Programı kapatmak için şifreyi girin:"):
            return
        log.info("Program kapatılıyor")
        self.on_exit()
        self.destroy()

    # --- Arka plan kuyruğunu ana thread'de işle ----------------------------
    def poll_queue(self):
        try:
            while True:
                cmd, payload = self.ui_queue.get_nowait()
                if cmd == "show":
                    self.show_window()
                elif cmd == "quit":
                    self.show_window()
                    self.request_quit()
                elif cmd == "seen":
                    self.seen_label.configure(text=f"Son görülen tarayıcı penceresi: {payload}")
                elif cmd == "info":
                    self.set_status(payload)
                elif cmd == "warn":
                    messagebox.showwarning(
                        "Yasaklı içerik",
                        f"'{payload}' kelimesi içeren bir sayfa açık. Lütfen sekmeyi kapatın.",
                        parent=self,
                    )
        except queue.Empty:
            pass
        self.after(200, self.poll_queue)


# ----------------------------------------------------------------------------
# Sistem tepsisi
# ----------------------------------------------------------------------------
def make_icon_image() -> Image.Image:
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((2, 2, 62, 62), fill=(200, 40, 40, 255))
    d.line((20, 20, 44, 44), fill=(255, 255, 255, 255), width=6)
    d.line((44, 20, 20, 44), fill=(255, 255, 255, 255), width=6)
    return img


def create_tray(ui_queue: queue.Queue) -> pystray.Icon:
    menu = pystray.Menu(
        pystray.MenuItem("Göster", lambda icon, item: ui_queue.put(("show", None)),
                         default=True),
        pystray.MenuItem("Çıkış (şifre gerekebilir)",
                         lambda icon, item: ui_queue.put(("quit", None))),
    )
    return pystray.Icon("arama_engelleyici", make_icon_image(), APP_TITLE, menu)


# ----------------------------------------------------------------------------
# Giriş noktası
# ----------------------------------------------------------------------------
def main():
    setup_logging()
    log.info("Uygulama başlatıldı")

    if not single_instance():
        log.info("Program zaten çalışıyor, yeni kopya kapatıldı")
        ctypes.windll.user32.MessageBoxW(0, "Program zaten çalışıyor.", APP_TITLE, 0x40)
        return

    store = Store()
    ui_queue = queue.Queue()

    monitor = Monitor(store, ui_queue)
    monitor.start()

    icon = create_tray(ui_queue)
    threading.Thread(target=icon.run, daemon=True).start()

    def on_exit():
        monitor.stop_event.set()
        icon.stop()

    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("blue")

    app = App(store, ui_queue, on_exit)
    if "--gizli" in sys.argv:
        app.withdraw()  # Windows başlangıcında doğrudan tepsiye iner
    app.mainloop()


if __name__ == "__main__":
    main()
