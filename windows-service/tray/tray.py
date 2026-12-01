"""SuperBackup tepsi ikonu (saatin yanında).

Bilgisayara giriş yapan her kullanıcıda çalışır (kurulum Windows'un "açılışta çalıştır" listesine ekler).
İkona tıklayınca küçük bir pencere açılır:
- About: bu bilgisayarın hangi hesaba bağlı olduğu, servisin durumu, sunucu, kurulma zamanı
- Remove: panelden alınan kaldırma koduyla SuperBackup'ı bu bilgisayardan kaldırır

Tepsi programı dosyalara ve sunucuya kendisi dokunmaz: her şeyi servise sorar (named pipe \\\\.\\pipe\\superbackup).
Servis SYSTEM hesabıyla çalışır; kodu sunucuda kontrol eder ve kaldırmayı o yapar.
Kapatma (Exit) seçeneği yok: kurulu yazılım her zaman görünür kalsın.
"superbackup-tray.exe --remove": Ayarlar › Uygulamalar › Uninstall'ın açtığı mod. Sadece Remove penceresi açılır
(ikon yok); kod doğruysa çıkış kodu 0 olur ve kaldırıcı devam eder, pencere kapatılırsa 1 (hiçbir şey silinmez).
Ekrandaki yazılar İngilizce.
"""
import json
import queue
import sys
import threading
import time
import tkinter as tk
import webbrowser
from datetime import datetime
from tkinter import ttk

import pystray
import pywintypes
import win32api
import win32event
import win32file
import win32pipe
import winerror
from PIL import Image, ImageDraw, ImageFont

PIPE_NAME = r"\\.\pipe\superbackup"
TITLE = "SuperBackup"
REFRESH_SECONDS = 5          # ikonun üstündeki yazı (Running / not running) kaç saniyede bir yenilenir
ACCENT = "#0067c0"
ERROR = "#c42b1c"


# ---------------- Servisle konuşmak ----------------
def ask_service(request):
    """Servise bir istek gönderir, cevabı döndürür. Servis çalışmıyorsa None.
    (Remove'da servis kodu sunucuya sorar: cevap birkaç saniye sürebilir.)"""
    # Servis aynı anda tek isteğe bakar: meşgulse biraz bekleyip tekrar dene
    for _ in range(5):
        try:
            win32pipe.WaitNamedPipe(PIPE_NAME, 2000)
            handle = win32file.CreateFile(PIPE_NAME, win32file.GENERIC_READ | win32file.GENERIC_WRITE,
                                          0, None, win32file.OPEN_EXISTING, 0, None)
            break
        except pywintypes.error as error:
            if error.winerror != winerror.ERROR_PIPE_BUSY:
                return None   # servis çalışmıyor
            time.sleep(0.5)
    else:
        return None
    try:
        win32pipe.SetNamedPipeHandleState(handle, win32pipe.PIPE_READMODE_MESSAGE, None, None)
        win32file.WriteFile(handle, json.dumps(request).encode("utf-8"))
        _, data = win32file.ReadFile(handle, 65536)
        return json.loads(data.decode("utf-8"))
    except (pywintypes.error, ValueError):
        return None
    finally:
        win32file.CloseHandle(handle)


# ---------------- İkon ----------------
def icon_image(size=64):
    """Tepsi ikonu: mavi yuvarlak köşeli kare, içinde "S" (dosya gerekmez, burada çizilir)."""
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((2, 2, size - 3, size - 3), radius=size // 5, fill=(0, 103, 192, 255))
    try:
        font = ImageFont.truetype("segoeuib.ttf", int(size * 0.62))
    except OSError:
        font = ImageFont.load_default()
    draw.text((size / 2, size / 2), "S", fill="white", font=font, anchor="mm")
    return image


def time_text(value):
    """"2026-11-30T14:05:12" -> "30.11.2026 14:05" """
    if not value:
        return "—"
    try:
        return datetime.fromisoformat(value).strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return value


def ago_text(value):
    if not value:
        return "—"
    try:
        seconds = int((datetime.now() - datetime.fromisoformat(value)).total_seconds())
    except ValueError:
        return value
    if seconds < 60:
        return "%d seconds ago" % max(seconds, 0)
    if seconds < 3600:
        return "%d minutes ago" % (seconds // 60)
    return time_text(value)


# ---------------- Pencere ----------------
class Window:
    """About ve Remove sekmeleri olan küçük pencere (tek bir tane açılır)."""

    def __init__(self, root, apps_mode=False):
        self.root = root
        self.top = None
        self.info = None
        self.apps_mode = apps_mode   # Uygulamalar listesinden açıldı: kaldırmayı kaldırıcı yapar
        self.removed = False

    def show(self, tab="about"):
        if self.top is not None and self.top.winfo_exists():
            self.top.deiconify()
            self.top.lift()
            self.top.focus_force()
            self.notebook.select(self.about_tab if tab == "about" else self.remove_tab)
            return
        top = self.top = tk.Toplevel(self.root)
        top.title(TITLE)
        top.resizable(False, False)
        self.icon_photo = tk.PhotoImage(data=self.root.icon_png)   # referans tutulmalı, yoksa ikon kaybolur
        top.iconphoto(True, self.icon_photo)
        self.notebook = ttk.Notebook(top)
        self.notebook.pack(fill="both", expand=True, padx=10, pady=10)
        self.about_tab = ttk.Frame(self.notebook, padding=16)
        self.remove_tab = ttk.Frame(self.notebook, padding=16)
        self.notebook.add(self.about_tab, text="About")
        self.notebook.add(self.remove_tab, text="Remove")
        self.build_about()
        self.build_remove()
        self.notebook.select(self.about_tab if tab == "about" else self.remove_tab)
        self.refresh_about()
        top.update_idletasks()
        x = top.winfo_screenwidth() - top.winfo_width() - 40
        y = top.winfo_screenheight() - top.winfo_height() - 90
        top.geometry("+%d+%d" % (x, y))   # saatin yakınında açılsın
        top.focus_force()

    # ----- About -----
    def build_about(self):
        frame = self.about_tab
        self.about_values = {}
        rows = [("version", "Version"), ("service", "Service"), ("account", "Account"), ("name", "Machine name"),
                ("server", "Server"), ("installed", "Installed"), ("last_contact", "Last contact")]
        for i, (key, label) in enumerate(rows):
            ttk.Label(frame, text=label, foreground="#666").grid(row=i, column=0, sticky="w", padx=(0, 18), pady=3)
            value = ttk.Label(frame, text="…")
            value.grid(row=i, column=1, sticky="w", pady=3)
            self.about_values[key] = value
        ttk.Label(frame, text="This computer is backed up by SuperBackup.\nBackups are managed from the company panel.",
                  foreground="#555", justify="left").grid(row=len(rows), column=0, columnspan=2, sticky="w", pady=(14, 0))
        buttons = ttk.Frame(frame)
        buttons.grid(row=len(rows) + 1, column=0, columnspan=2, sticky="e", pady=(14, 0))
        ttk.Button(buttons, text="Open panel", command=self.open_panel).pack(side="left", padx=(0, 6))
        ttk.Button(buttons, text="Close", command=self.close).pack(side="left")

    def refresh_about(self):
        def work():
            info = ask_service({"cmd": "about"})
            self.root.after(0, lambda: self.show_about(info))
        threading.Thread(target=work, daemon=True).start()

    def show_about(self, info):
        if self.top is None or not self.top.winfo_exists():
            return
        self.info = info
        v = self.about_values
        if info is None:
            v["service"].config(text="● Not running", foreground=ERROR)
            for key in ("version", "account", "name", "server", "installed", "last_contact"):
                v[key].config(text="—")
            return
        running = info.get("service") == "running"
        v["service"].config(text="● Running" if running else "● Removing…", foreground="#1f7a4d" if running else ERROR)
        v["version"].config(text=info.get("version") or "—")
        v["account"].config(text=info.get("account") or ("Not linked to an account" if not info.get("linked") else "—"))
        v["name"].config(text=info.get("name") or "—")
        v["server"].config(text=(info.get("server") or "—").replace("https://", ""))
        v["installed"].config(text=time_text(info.get("installed")))
        v["last_contact"].config(text=ago_text(info.get("last_contact")))

    def open_panel(self):
        if self.info and self.info.get("server"):
            webbrowser.open(self.info["server"])

    # ----- Remove -----
    def build_remove(self):
        frame = self.remove_tab
        self.remove_form = ttk.Frame(frame)
        self.remove_form.pack(fill="both", expand=True)
        ttk.Label(self.remove_form, wraplength=360, justify="left",
                  text="Removing deletes the service and all its files from this computer. "
                       "Backups already in the cloud are kept.").pack(anchor="w")
        ttk.Label(self.remove_form, wraplength=360, justify="left", foreground="#555",
                  text="Get a removal code in the panel:\nSettings › Machines › this machine › Get removal code"
                  ).pack(anchor="w", pady=(10, 12))
        ttk.Label(self.remove_form, text="Removal code:").pack(anchor="w")
        self.code = tk.StringVar()
        self.code_entry = ttk.Entry(self.remove_form, textvariable=self.code, width=28, font=("Consolas", 12))
        self.code_entry.pack(anchor="w", fill="x", pady=(4, 0))
        self.code_entry.bind("<Return>", lambda _: self.remove())
        self.message = ttk.Label(self.remove_form, text="", foreground=ERROR, wraplength=360, justify="left")
        self.message.pack(anchor="w", pady=(8, 0))
        buttons = ttk.Frame(self.remove_form)
        buttons.pack(anchor="e", pady=(12, 0))
        ttk.Button(buttons, text="Cancel", command=self.close).pack(side="left", padx=(0, 6))
        self.remove_button = ttk.Button(buttons, text="Remove", command=self.remove)
        self.remove_button.pack(side="left")
        self.locked_until = 0

    def remove(self):
        code = "".join(ch for ch in self.code.get().upper() if ch.isalnum() or ch == "-")
        if time.time() < self.locked_until:
            return
        if not code:
            self.message.config(text="Enter the removal code.")
            return
        self.remove_button.config(state="disabled", text="Checking…")
        self.message.config(text="")

        def work():
            answer = ask_service({"cmd": "remove", "code": code, "via": "apps" if self.apps_mode else "tray"})
            self.root.after(0, lambda: self.removal_answer(answer))
        threading.Thread(target=work, daemon=True).start()

    def removal_answer(self, answer):
        if self.top is None or not self.top.winfo_exists():
            return
        self.remove_button.config(state="normal", text="Remove")
        if answer is None:
            self.message.config(text="The SuperBackup service is not running, so it cannot be removed from here. "
                                     "Start it in Services, or remove SuperBackup from Settings › Apps.")
            return
        if answer.get("ok"):
            self.show_removed()
            return
        error = answer.get("error")
        if error == "blocked":
            minutes = max(1, (answer.get("retry_after") or 600) // 60)
            self.locked_until = time.time() + (answer.get("retry_after") or 600)
            self.remove_button.config(state="disabled")
            self.root.after(int((answer.get("retry_after") or 600) * 1000), lambda: self.unlock())
            text = "Too many wrong codes. Try again in %d minutes." % minutes
        elif error == "setup_code":
            text = "This is a setup code. Use a removal code for this machine."
        elif error == "other_machine_code":
            text = "This removal code belongs to another machine."
        elif error == "unreachable":
            text = "Cannot reach the server. Check the internet connection and try again. Nothing was removed."
        elif error == "rejected":
            text = "The server did not accept the removal. Nothing was removed."
        else:
            text = "The code is wrong or has expired. Get a new removal code in the panel."
        if answer.get("left") is not None and error != "blocked":
            text += " Attempts left: %d." % answer["left"]
        self.message.config(text=text)

    def unlock(self):
        self.locked_until = 0
        if self.top is not None and self.top.winfo_exists():
            self.remove_button.config(state="normal")
            self.message.config(text="")

    def show_removed(self):
        self.removed = True
        for child in self.remove_tab.winfo_children():
            child.destroy()
        ttk.Label(self.remove_tab, text="SuperBackup was removed.", font=("Segoe UI", 10, "bold")).pack(anchor="w")
        ttk.Label(self.remove_tab, wraplength=360, justify="left", foreground="#555",
                  text="The service and all its files are being deleted. The panel and the account e-mail "
                       "were notified.").pack(anchor="w", pady=(8, 0))
        ttk.Button(self.remove_tab, text="Close", command=lambda: self.root.event_generate("<<Quit>>")).pack(
            anchor="e", pady=(14, 0))

    def close(self):
        if self.top is not None:
            self.top.destroy()
            self.top = None
        if self.apps_mode:
            self.root.quit()


# ---------------- Program ----------------
def remove_only():
    """Uygulamalar listesinden kaldırma: sadece Remove penceresi; kod doğruysa 0, değilse 1 ile çıkar."""
    root = tk.Tk()
    root.withdraw()
    import base64
    import io
    buffer = io.BytesIO()
    icon_image(32).save(buffer, format="PNG")
    root.icon_png = base64.b64encode(buffer.getvalue())
    window = Window(root, apps_mode=True)
    window.show("remove")
    window.top.protocol("WM_DELETE_WINDOW", window.close)
    root.bind("<<Quit>>", lambda _: root.quit())
    root.mainloop()
    return 0 if window.removed else 1


def main():
    if "--remove" in sys.argv[1:]:
        sys.exit(remove_only())
    # Her kullanıcı oturumunda tek bir tepsi programı çalışsın
    mutex = win32event.CreateMutex(None, False, "Local\\SuperBackupTray")
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        return
    root = tk.Tk()
    root.withdraw()   # ana pencere görünmez; About/Remove penceresi ikona tıklanınca açılır
    import base64
    import io
    buffer = io.BytesIO()
    icon_image(32).save(buffer, format="PNG")
    root.icon_png = base64.b64encode(buffer.getvalue())
    window = Window(root)
    actions = queue.Queue()   # tepsi ikonunun thread'inden pencereye (tkinter sadece kendi thread'inde çalışır)

    icon = pystray.Icon("superbackup", icon_image(), TITLE + " – starting…", menu=pystray.Menu(
        pystray.MenuItem("Open SuperBackup", lambda: actions.put("about"), default=True),
        pystray.MenuItem("About", lambda: actions.put("about")),
        pystray.MenuItem("Remove…", lambda: actions.put("remove"))))

    def poll():
        while not actions.empty():
            window.show(actions.get())
        root.after(200, poll)

    def tooltip_loop():
        # İkonun üstüne gelince görünen yazı: servis çalışıyor mu?
        while True:
            info = ask_service({"cmd": "about"})
            if info is None:
                icon.title = TITLE + " – service not running"
            elif info.get("service") == "removing":
                icon.title = TITLE + " – removing…"
            else:
                icon.title = TITLE + " – Running"
            time.sleep(REFRESH_SECONDS)

    def quit_app(_=None):
        icon.stop()
        root.destroy()

    root.bind("<<Quit>>", quit_app)
    icon.run_detached()
    threading.Thread(target=tooltip_loop, daemon=True).start()
    root.after(200, poll)
    root.mainloop()
    del mutex


if __name__ == "__main__":
    main()