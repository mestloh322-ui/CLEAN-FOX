import os
import sys
import time
import shutil
import hashlib
import tempfile
import threading
import queue
from pathlib import Path
from datetime import datetime

import tkinter as tk
from tkinter import ttk, messagebox, filedialog

APP_NAME = "CLEAN FOX"
APP_VERSION = "0.1.0"
APP_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "CLEAN_FOX"
QUARANTINE_DIR = APP_DIR / "Quarantine"
LOG_FILE = APP_DIR / "cleanfox.log"
OLD_TEMP_DAYS = 7
LARGE_FILE_BYTES = 500 * 1024 * 1024  # 500 MB

def human_size(n):
    units = ("Б", "КБ", "МБ", "ГБ", "ТБ")
    value = float(n)
    for unit in units:
        if value < 1024 or unit == units[-1]:
            return f"{value:.1f} {unit}"
        value /= 1024

def log_line(message):
    APP_DIR.mkdir(parents=True, exist_ok=True)
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(f"[{datetime.now().isoformat(timespec='seconds')}] {message}\n")

def is_reparse_or_symlink(path):
    try:
        return path.is_symlink()
    except OSError:
        return True

class CleanFox(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{APP_NAME} — умная очистка")
        self.geometry("1020x700")
        self.minsize(860, 600)
        self.configure(bg="#111318")
        self.events = queue.Queue()
        self.temp_items = []
        self.large_items = []
        self.selected_items = {}
        self._build_ui()
        self.after(120, self._poll_events)
        self.refresh_overview()

    def _build_ui(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Treeview", background="#1b1f27", foreground="#f1f1f1",
                        fieldbackground="#1b1f27", rowheight=28, borderwidth=0)
        style.configure("Treeview.Heading", background="#292f3a", foreground="#ffffff",
                        relief="flat", font=("Segoe UI", 9, "bold"))
        style.map("Treeview", background=[("selected", "#75402c")])
        style.configure("TNotebook", background="#111318", borderwidth=0)
        style.configure("TNotebook.Tab", background="#242a34", foreground="#eeeeee",
                        padding=(16, 9))
        style.map("TNotebook.Tab", background=[("selected", "#ff7138")],
                  foreground=[("selected", "#111318")])
        style.configure("TProgressbar", troughcolor="#292f3a", background="#ff7138")

        header = tk.Frame(self, bg="#171b22", padx=22, pady=16)
        header.pack(fill="x")
        tk.Label(header, text="🦊  CLEAN FOX", bg="#171b22", fg="#ff7138",
                 font=("Segoe UI", 22, "bold")).pack(side="left")
        tk.Label(header, text=f"SMART CLEANER  •  v{APP_VERSION}", bg="#171b22",
                 fg="#9aa3b2", font=("Segoe UI", 9, "bold")).pack(side="left", padx=18, pady=(8, 0))
        self.status = tk.StringVar(value="Готов к анализу")
        tk.Label(header, textvariable=self.status, bg="#171b22", fg="#c5cbd5",
                 font=("Segoe UI", 9)).pack(side="right", pady=(8, 0))

        summary = tk.Frame(self, bg="#111318", padx=20, pady=16)
        summary.pack(fill="x")
        self.disk_label = tk.Label(summary, text="Диск: анализ не выполнялся",
                                   bg="#111318", fg="#f5f5f5", font=("Segoe UI", 13, "bold"))
        self.disk_label.pack(anchor="w")
        self.disk_detail = tk.Label(summary, text="Нажми «Проверить систему», чтобы начать.",
                                    bg="#111318", fg="#9aa3b2", font=("Segoe UI", 10))
        self.disk_detail.pack(anchor="w", pady=(5, 0))

        actions = tk.Frame(self, bg="#111318", padx=20)
        actions.pack(fill="x", pady=(0, 12))
        self.scan_btn = self._button(actions, "Проверить систему", self.start_scan, primary=True)
        self.scan_btn.pack(side="left")
        self.clean_btn = self._button(actions, "Очистить безопасный мусор", self.clean_selected)
        self.clean_btn.pack(side="left", padx=10)
        self.restore_btn = self._button(actions, "Карантин / восстановление", self.open_quarantine)
        self.restore_btn.pack(side="left")

        self.progress = ttk.Progressbar(self, mode="indeterminate")
        self.progress.pack(fill="x", padx=20, pady=(0, 12))

        notebook = ttk.Notebook(self)
        notebook.pack(fill="both", expand=True, padx=20, pady=(0, 12))
        self.temp_tab = tk.Frame(notebook, bg="#111318")
        self.large_tab = tk.Frame(notebook, bg="#111318")
        self.info_tab = tk.Frame(notebook, bg="#111318")
        notebook.add(self.temp_tab, text="Безопасная очистка")
        notebook.add(self.large_tab, text="Большие файлы")
        notebook.add(self.info_tab, text="Как работает анализ")
        self._build_temp_tab()
        self._build_large_tab()
        self._build_info_tab()

        footer = tk.Frame(self, bg="#171b22", padx=20, pady=10)
        footer.pack(fill="x", side="bottom")
        tk.Label(footer, text="CLEAN FOX не удаляет документы, фото, проекты и сохранения игр.",
                 bg="#171b22", fg="#aeb6c4", font=("Segoe UI", 9)).pack(side="left")
        tk.Label(footer, text="Удаление → карантин → ручное восстановление",
                 bg="#171b22", fg="#ff9a70", font=("Segoe UI", 9, "bold")).pack(side="right")

    def _button(self, parent, text, command, primary=False):
        return tk.Button(parent, text=text, command=command, bg="#ff7138" if primary else "#292f3a",
                         fg="#111318" if primary else "#f2f2f2", activebackground="#ff8a5c",
                         activeforeground="#111318", relief="flat", bd=0, padx=16, pady=10,
                         font=("Segoe UI", 9, "bold"), cursor="hand2")

    def _build_temp_tab(self):
        tk.Label(self.temp_tab, text="Найденные временные файлы",
                 bg="#111318", fg="#f5f5f5", font=("Segoe UI", 12, "bold")).pack(anchor="w", padx=14, pady=(12, 4))
        tk.Label(self.temp_tab, text=f"В список попадают только файлы из временной папки пользователя старше {OLD_TEMP_DAYS} дней.",
                 bg="#111318", fg="#9aa3b2", font=("Segoe UI", 9)).pack(anchor="w", padx=14, pady=(0, 8))
        cols = ("size", "age", "path")
        self.temp_tree = ttk.Treeview(self.temp_tab, columns=cols, show="headings", selectmode="extended")
        self.temp_tree.heading("size", text="Размер")
        self.temp_tree.heading("age", text="Возраст")
        self.temp_tree.heading("path", text="Файл")
        self.temp_tree.column("size", width=100, anchor="e")
        self.temp_tree.column("age", width=100, anchor="center")
        self.temp_tree.column("path", width=650)
        self.temp_tree.pack(fill="both", expand=True, padx=14, pady=(0, 8))
        self.temp_total = tk.Label(self.temp_tab, text="Пока ничего не найдено",
                                   bg="#111318", fg="#ff9a70", font=("Segoe UI", 10, "bold"))
        self.temp_total.pack(anchor="w", padx=14, pady=(0, 12))

    def _build_large_tab(self):
        top = tk.Frame(self.large_tab, bg="#111318")
        top.pack(fill="x", padx=14, pady=12)
        tk.Label(top, text="Крупные файлы в пользовательских папках",
                 bg="#111318", fg="#f5f5f5", font=("Segoe UI", 12, "bold")).pack(side="left")
        self.large_tree = ttk.Treeview(self.large_tab, columns=("size", "path"), show="headings")
        self.large_tree.heading("size", text="Размер")
        self.large_tree.heading("path", text="Файл")
        self.large_tree.column("size", width=110, anchor="e")
        self.large_tree.column("path", width=760)
        self.large_tree.pack(fill="both", expand=True, padx=14, pady=(0, 8))
        tk.Label(self.large_tab, text="Эти файлы только показываются для проверки. CLEAN FOX не удаляет их автоматически.",
                 bg="#111318", fg="#ffb18f", font=("Segoe UI", 9)).pack(anchor="w", padx=14, pady=(0, 12))

    def _build_info_tab(self):
        text = (
            "SMART-режим — осторожная очистка.\n\n"
            "• Безопасная очистка: только старые файлы из временной папки текущего пользователя.\n"
            "• Перед очисткой выбранные файлы перемещаются в карантин CLEAN FOX.\n"
            "• Большие файлы не удаляются и не считаются мусором автоматически.\n"
            "• Давность открытия файла не доказывает, что он не нужен. Windows также может не обновлять "
            "время последнего доступа, поэтому программа не делает выводы только по нему.\n"
            "• Системные папки, реестр, драйверы, точки восстановления, браузерные профили, "
            "папки игр и личные документы не затрагиваются.\n\n"
            "Ограничения первой версии:\n"
            "Программа пока не определяет содержимое личных файлов и не может достоверно знать, "
            "какие приложения вам нужны. Она собирает безопасные технические признаки и показывает "
            "результат до любых действий."
        )
        tk.Label(self.info_tab, text=text, justify="left", anchor="nw", wraplength=900,
                 bg="#111318", fg="#c8cfda", font=("Segoe UI", 10), padx=18, pady=18).pack(fill="both", expand=True)

    def refresh_overview(self):
        drives = []
        if os.name == "nt":
            for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                root = f"{letter}:\\"
                if os.path.exists(root):
                    try:
                        usage = shutil.disk_usage(root)
                        drives.append((root, usage))
                    except OSError:
                        pass
        if drives:
            first = drives[0]
            u = first[1]
            self.disk_label.config(text=f"Диски обнаружены: {', '.join(d[0] for d in drives)}")
            self.disk_detail.config(text=f"{first[0]}  •  свободно {human_size(u.free)} из {human_size(u.total)} "
                                         f"({u.free / max(u.total, 1) * 100:.0f}%)")
        else:
            self.disk_label.config(text="Ожидается Windows 11")
            self.disk_detail.config(text="Сканирование дисков будет доступно в Windows.")

    def start_scan(self):
        if self.scan_btn["state"] == "disabled":
            return
        self.scan_btn.config(state="disabled")
        self.status.set("Идёт анализ…")
        self.progress.start(12)
        threading.Thread(target=self._scan_worker, daemon=True).start()

    def _scan_worker(self):
        temp_results = []
        large_results = []
        now = time.time()
        temp_root = Path(tempfile.gettempdir())
        cutoff = now - OLD_TEMP_DAYS * 86400
        try:
            for base, dirs, files in os.walk(temp_root, topdown=True):
                dirs[:] = [d for d in dirs if not is_reparse_or_symlink(Path(base) / d)]
                for name in files:
                    p = Path(base) / name
                    try:
                        if is_reparse_or_symlink(p):
                            continue
                        st = p.stat()
                        if st.st_mtime < cutoff and p.is_file():
                            temp_results.append((p, st.st_size, int((now - st.st_mtime) / 86400)))
                    except (OSError, PermissionError):
                        continue

            user = Path.home()
            scan_roots = [user / x for x in ("Desktop", "Downloads", "Documents", "Videos", "Pictures")]
            for root in scan_roots:
                if not root.exists():
                    continue
                for base, dirs, files in os.walk(root, topdown=True):
                    dirs[:] = [d for d in dirs if not is_reparse_or_symlink(Path(base) / d)]
                    for name in files:
                        p = Path(base) / name
                        try:
                            if is_reparse_or_symlink(p):
                                continue
                            st = p.stat()
                            if st.st_size >= LARGE_FILE_BYTES:
                                large_results.append((p, st.st_size))
                        except (OSError, PermissionError):
                            continue
            temp_results.sort(key=lambda x: x[1], reverse=True)
            large_results.sort(key=lambda x: x[1], reverse=True)
            self.events.put(("scan_done", temp_results, large_results))
        except Exception as e:
            self.events.put(("error", str(e)))

    def _poll_events(self):
        try:
            while True:
                event = self.events.get_nowait()
                if event[0] == "scan_done":
                    _, self.temp_items, self.large_items = event
                    self._populate_trees()
                    self.progress.stop()
                    self.scan_btn.config(state="normal")
                    self.status.set("Анализ завершён")
                elif event[0] == "clean_done":
                    self.progress.stop()
                    self.clean_btn.config(state="normal")
                    self.status.set("Очистка завершена")
                    messagebox.showinfo(APP_NAME, event[1])
                    self.start_scan()
                elif event[0] == "error":
                    self.progress.stop()
                    self.scan_btn.config(state="normal")
                    self.status.set("Ошибка анализа")
                    messagebox.showerror(APP_NAME, event[1])
        except queue.Empty:
            pass
        self.after(120, self._poll_events)

    def _populate_trees(self):
        for tree in (self.temp_tree, self.large_tree):
            for item in tree.get_children():
                tree.delete(item)
        self.selected_items.clear()
        for i, (p, size, age) in enumerate(self.temp_items):
            iid = f"t{i}"
            self.temp_tree.insert("", "end", iid=iid,
                                  values=(human_size(size), f"{age} дн.", str(p)))
            self.selected_items[iid] = p
        total = sum(x[1] for x in self.temp_items)
        self.temp_total.config(text=f"Найдено: {len(self.temp_items)} файлов • потенциально {human_size(total)}")
        for p, size in self.large_items:
            self.large_tree.insert("", "end", values=(human_size(size), str(p)))
        if not self.temp_items:
            self.temp_total.config(text="Старых временных файлов не найдено. Это хороший результат.")

    def clean_selected(self):
        chosen = self.temp_tree.selection()
        if not chosen:
            messagebox.showinfo(APP_NAME, "Сначала выбери файлы в разделе «Безопасная очистка».")
            return
        paths = [self.selected_items[x] for x in chosen if x in self.selected_items]
        total = sum(p.stat().st_size for p in paths if p.exists())
        if not messagebox.askyesno(APP_NAME,
            f"Переместить {len(paths)} файлов ({human_size(total)}) в карантин?\n\n"
            "Файлы не будут безвозвратно удалены. Их можно будет восстановить."):
            return
        self.clean_btn.config(state="disabled")
        self.status.set("Перемещение в карантин…")
        self.progress.start(12)
        threading.Thread(target=self._quarantine_worker, args=(paths,), daemon=True).start()

    def _quarantine_worker(self, paths):
        QUARANTINE_DIR.mkdir(parents=True, exist_ok=True)
        moved, failed = 0, 0
        for p in paths:
            try:
                if not p.exists() or is_reparse_or_symlink(p):
                    continue
                # Store original path in a sidecar file; use unique destination names.
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                dest = QUARANTINE_DIR / f"{stamp}__{p.name}"
                shutil.move(str(p), str(dest))
                (dest.with_name(dest.name + ".origin")).write_text(str(p), encoding="utf-8")
                moved += 1
                log_line(f"QUARANTINE {p} -> {dest}")
            except (OSError, PermissionError):
                failed += 1
        self.events.put(("clean_done", f"В карантин перемещено: {moved}\nНе удалось переместить: {failed}\n\n"
                                       f"Папка карантина:\n{QUARANTINE_DIR}"))

    def open_quarantine(self):
        QUARANTINE_DIR.mkdir(parents=True, exist_ok=True)
        win = tk.Toplevel(self)
        win.title("CLEAN FOX — карантин")
        win.geometry("850x500")
        win.configure(bg="#111318")
        tk.Label(win, text="Файлы в карантине", bg="#111318", fg="#f5f5f5",
                 font=("Segoe UI", 14, "bold")).pack(anchor="w", padx=16, pady=12)
        tree = ttk.Treeview(win, columns=("size", "path"), show="headings", selectmode="extended")
        tree.heading("size", text="Размер")
        tree.heading("path", text="Исходное расположение")
        tree.column("size", width=100, anchor="e")
        tree.column("path", width=700)
        tree.pack(fill="both", expand=True, padx=16, pady=(0, 10))
        mapping = {}
        for f in QUARANTINE_DIR.iterdir():
            if f.is_file() and not f.name.endswith(".origin"):
                origin_file = f.with_name(f.name + ".origin")
                try:
                    origin = origin_file.read_text(encoding="utf-8") if origin_file.exists() else "(путь неизвестен)"
                    size = f.stat().st_size
                    iid = str(f)
                    tree.insert("", "end", iid=iid, values=(human_size(size), origin))
                    mapping[iid] = (f, Path(origin) if origin != "(путь неизвестен)" else None, origin_file)
                except OSError:
                    pass

        def restore():
            selected = tree.selection()
            if not selected:
                messagebox.showinfo(APP_NAME, "Выбери файлы для восстановления.", parent=win)
                return
            restored, failed = 0, 0
            for iid in selected:
                src, dest, sidecar = mapping[iid]
                try:
                    if dest is None:
                        raise OSError("Неизвестен исходный путь")
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    if dest.exists():
                        dest = dest.with_name(dest.name + ".restored")
                    shutil.move(str(src), str(dest))
                    if sidecar.exists():
                        sidecar.unlink()
                    log_line(f"RESTORE {src} -> {dest}")
                    tree.delete(iid)
                    restored += 1
                except OSError:
                    failed += 1
            messagebox.showinfo(APP_NAME, f"Восстановлено: {restored}\nНе удалось: {failed}", parent=win)

        self._button(win, "Восстановить выбранное", restore, primary=True).pack(anchor="e", padx=16, pady=(0, 14))

if __name__ == "__main__":
    if os.name != "nt":
        print("CLEAN FOX предназначен для Windows 11.")
    app = CleanFox()
    app.mainloop()
