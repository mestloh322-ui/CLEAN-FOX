import os
import sys
import time
import shutil
import hashlib
import tempfile
import threading
import queue
import subprocess
from pathlib import Path
from datetime import datetime

import tkinter as tk
from tkinter import ttk, messagebox

APP_NAME = "CLEAN FOX"
APP_VERSION = "0.2.0"
APP_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "CLEAN_FOX"
QUARANTINE_DIR = APP_DIR / "Quarantine"
LOG_FILE = APP_DIR / "cleanfox.log"

TEMP_AGE_DAYS = 7
LARGE_FILE_BYTES = 500 * 1024 * 1024
DUPLICATE_MIN_BYTES = 1 * 1024 * 1024
SCAN_FOLDERS = ("Desktop", "Downloads", "Documents", "Videos", "Pictures")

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

def safe_path(p):
    try:
        return not p.is_symlink()
    except OSError:
        return False

def get_installed_apps():
    """Read-only inventory of installed apps from Windows uninstall registry keys."""
    if os.name != "nt":
        return []
    import winreg
    roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    found = {}
    for hive, subkey in roots:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                count = winreg.QueryInfoKey(key)[0]
                for i in range(count):
                    try:
                        child_name = winreg.EnumKey(key, i)
                        with winreg.OpenKey(key, child_name) as child:
                            def val(name):
                                try:
                                    return winreg.QueryValueEx(child, name)[0]
                                except OSError:
                                    return ""
                            name = val("DisplayName")
                            if not name or val("SystemComponent") == 1:
                                continue
                            publisher = val("Publisher")
                            date = val("InstallDate")
                            size = val("EstimatedSize")
                            size_text = human_size(int(size) * 1024) if str(size).isdigit() and int(size) > 0 else "—"
                            found[name.lower()] = (name, publisher or "—", date or "—", size_text)
                    except OSError:
                        continue
        except OSError:
            continue
    return sorted(found.values(), key=lambda x: x[0].lower())

def get_startup_items():
    """Read-only view of common Run keys and Startup folders."""
    items = []
    if os.name != "nt":
        return items
    import winreg
    keys = [
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", "Текущий пользователь"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Run", "Все пользователи"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run", "32-битные приложения"),
    ]
    for hive, path, label in keys:
        try:
            with winreg.OpenKey(hive, path) as key:
                for i in range(winreg.QueryInfoKey(key)[1]):
                    try:
                        name, value, _ = winreg.EnumValue(key, i)
                        items.append((name, str(value), label))
                    except OSError:
                        pass
        except OSError:
            pass
    startup_dirs = [
        Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs\Startup",
        Path(os.environ.get("PROGRAMDATA", "")) / r"Microsoft\Windows\Start Menu\Programs\Startup",
    ]
    for folder in startup_dirs:
        if folder.exists():
            try:
                for p in folder.iterdir():
                    items.append((p.name, str(p), "Папка автозагрузки"))
            except OSError:
                pass
    return items

class CleanFox(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{APP_NAME} — умная очистка")
        self.geometry("1120x760")
        self.minsize(900, 620)
        self.configure(bg="#111318")
        self.events = queue.Queue()
        self.temp_items = []
        self.large_items = []
        self.apps = []
        self.startup = []
        self.duplicates = []
        self.temp_map = {}
        self._build_ui()
        self.after(120, self._poll_events)
        self.refresh_overview()

    def button(self, parent, text, command, primary=False):
        return tk.Button(parent, text=text, command=command,
            bg="#ff7138" if primary else "#292f3a",
            fg="#111318" if primary else "#f2f2f2",
            activebackground="#ff8a5c", activeforeground="#111318",
            relief="flat", bd=0, padx=14, pady=9,
            font=("Segoe UI", 9, "bold"), cursor="hand2")

    def _build_ui(self):
        style = ttk.Style(self)
        try: style.theme_use("clam")
        except tk.TclError: pass
        style.configure("Treeview", background="#1b1f27", foreground="#f1f1f1",
            fieldbackground="#1b1f27", rowheight=27, borderwidth=0)
        style.configure("Treeview.Heading", background="#292f3a",
            foreground="#ffffff", relief="flat", font=("Segoe UI", 9, "bold"))
        style.map("Treeview", background=[("selected", "#75402c")])
        style.configure("TNotebook", background="#111318", borderwidth=0)
        style.configure("TNotebook.Tab", background="#242a34", foreground="#eeeeee", padding=(13, 8))
        style.map("TNotebook.Tab", background=[("selected", "#ff7138")],
                  foreground=[("selected", "#111318")])
        style.configure("TProgressbar", troughcolor="#292f3a", background="#ff7138")

        header = tk.Frame(self, bg="#171b22", padx=22, pady=14); header.pack(fill="x")
        tk.Label(header, text="🦊  CLEAN FOX", bg="#171b22", fg="#ff7138",
                 font=("Segoe UI", 21, "bold")).pack(side="left")
        tk.Label(header, text=f"SMART CLEANER  •  v{APP_VERSION}", bg="#171b22",
                 fg="#9aa3b2", font=("Segoe UI", 9, "bold")).pack(side="left", padx=16, pady=(7,0))
        self.status = tk.StringVar(value="Готов к анализу")
        tk.Label(header, textvariable=self.status, bg="#171b22", fg="#c5cbd5",
                 font=("Segoe UI", 9)).pack(side="right", pady=(7,0))

        summary = tk.Frame(self, bg="#111318", padx=20, pady=13); summary.pack(fill="x")
        self.disk_label = tk.Label(summary, text="Диски: проверка…", bg="#111318",
                                   fg="#f5f5f5", font=("Segoe UI", 12, "bold"))
        self.disk_label.pack(anchor="w")
        self.disk_detail = tk.Label(summary, text="", bg="#111318", fg="#9aa3b2",
                                    font=("Segoe UI", 9))
        self.disk_detail.pack(anchor="w", pady=(4,0))

        actions = tk.Frame(self, bg="#111318", padx=20); actions.pack(fill="x", pady=(0,10))
        self.scan_btn = self.button(actions, "Полный анализ", self.start_scan, True); self.scan_btn.pack(side="left")
        self.clean_btn = self.button(actions, "В карантин выбранное", self.clean_selected); self.clean_btn.pack(side="left", padx=8)
        self.restore_btn = self.button(actions, "Карантин / восстановление", self.open_quarantine); self.restore_btn.pack(side="left")
        self.progress = ttk.Progressbar(self, mode="indeterminate")
        self.progress.pack(fill="x", padx=20, pady=(0,10))

        nb = ttk.Notebook(self); nb.pack(fill="both", expand=True, padx=20, pady=(0,12))
        self.tabs = {}
        for key, title in [
            ("temp","Временный мусор"), ("large","Большие файлы"),
            ("apps","Установленные программы"), ("startup","Автозагрузка"),
            ("dupes","Дубликаты"), ("about","Безопасность")
        ]:
            frame = tk.Frame(nb, bg="#111318"); nb.add(frame, text=title); self.tabs[key] = frame
        self.temp_tree = self.make_tree(self.tabs["temp"], [("size","Размер",95),("age","Возраст",90),("path","Путь",780)])
        self.large_tree = self.make_tree(self.tabs["large"], [("size","Размер",100),("path","Файл",850)])
        self.apps_tree = self.make_tree(self.tabs["apps"], [("name","Программа",300),("publisher","Издатель",230),("date","Дата установки",130),("size","Размер (если известен)",160)])
        self.start_tree = self.make_tree(self.tabs["startup"], [("name","Название",220),("source","Источник / команда",600),("where","Расположение",170)])
        self.dupe_tree = self.make_tree(self.tabs["dupes"], [("size","Размер",100),("path","Файл",850)])
        about = (
            "Что нового в CLEAN FOX 0.2.0\n\n"
            "• Инвентаризация установленных программ из реестра Windows (только чтение).\n"
            "• Просмотр элементов автозагрузки (только чтение; ничего не отключается).\n"
            "• Поиск точных дубликатов по SHA-256 в папках пользователя.\n"
            "• Поиск больших файлов и старых файлов во временной папке.\n"
            "• Выбранные временные файлы можно переместить в карантин и восстановить.\n\n"
            "Важные ограничения\n"
            "• Дата установки и размер в реестре могут отсутствовать или быть неточными.\n"
            "• Наличие программы в автозагрузке не означает, что её нужно отключить.\n"
            "• Совпадение SHA-256 указывает на одинаковое содержимое, но не говорит, какую копию безопасно удалять.\n"
            "• CLEAN FOX не удаляет программы, не меняет реестр, не отключает автозагрузку и не чистит кэш игр автоматически.\n"
            "• Программа пока не умеет достоверно измерять частоту использования приложений. Для этого нужно отдельно собирать статистику после установки.\n"
        )
        tk.Label(self.tabs["about"], text=about, justify="left", anchor="nw",
                 wraplength=980, bg="#111318", fg="#c8cfda",
                 font=("Segoe UI",10), padx=18,pady=18).pack(fill="both",expand=True)
        footer = tk.Frame(self, bg="#171b22", padx=20, pady=9); footer.pack(fill="x",side="bottom")
        tk.Label(footer, text="Личные файлы, программы и настройки Windows не удаляются автоматически.",
                 bg="#171b22", fg="#aeb6c4", font=("Segoe UI",9)).pack(side="left")
        tk.Label(footer, text="Сначала анализ • затем решение пользователя",
                 bg="#171b22", fg="#ff9a70", font=("Segoe UI",9,"bold")).pack(side="right")

    def make_tree(self, parent, columns):
        wrapper = tk.Frame(parent, bg="#111318"); wrapper.pack(fill="both",expand=True,padx=12,pady=12)
        tree = ttk.Treeview(wrapper, columns=[x[0] for x in columns], show="headings", selectmode="extended")
        for key, title, width in columns:
            tree.heading(key,text=title); tree.column(key,width=width,stretch=True)
        y = ttk.Scrollbar(wrapper, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=y.set)
        tree.pack(side="left",fill="both",expand=True); y.pack(side="right",fill="y")
        return tree

    def refresh_overview(self):
        drives=[]
        if os.name=="nt":
            for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                root=f"{letter}:\\"
                if os.path.exists(root):
                    try: drives.append((root,shutil.disk_usage(root)))
                    except OSError: pass
        self.disk_label.config(text="Диски обнаружены: "+", ".join(x[0] for x in drives) if drives else "Диски не обнаружены")
        if drives:
            u=drives[0][1]
            self.disk_detail.config(text=f"{drives[0][0]} • свободно {human_size(u.free)} из {human_size(u.total)} ({u.free/max(u.total,1)*100:.0f}%)")

    def start_scan(self):
        if self.scan_btn["state"]=="disabled": return
        self.scan_btn.config(state="disabled"); self.clean_btn.config(state="disabled")
        self.status.set("Анализ временных файлов, приложений, автозагрузки и дубликатов…")
        self.progress.start(12)
        threading.Thread(target=self.scan_worker,daemon=True).start()

    def scan_worker(self):
        now=time.time(); temp=[]; large=[]; dupes=[]; apps=[]; startup=[]
        try:
            temp_root=Path(tempfile.gettempdir()); cutoff=now-TEMP_AGE_DAYS*86400
            for base,dirs,files in os.walk(temp_root):
                dirs[:]=[d for d in dirs if safe_path(Path(base)/d)]
                for name in files:
                    p=Path(base)/name
                    try:
                        if safe_path(p):
                            st=p.stat()
                            if st.st_mtime<cutoff and p.is_file():
                                temp.append((p,st.st_size,int((now-st.st_mtime)/86400)))
                    except OSError: pass

            roots=[Path.home()/x for x in SCAN_FOLDERS]
            size_groups={}
            for root in roots:
                if not root.exists(): continue
                for base,dirs,files in os.walk(root):
                    dirs[:]=[d for d in dirs if safe_path(Path(base)/d)]
                    for name in files:
                        p=Path(base)/name
                        try:
                            if not safe_path(p): continue
                            st=p.stat()
                            if st.st_size>=LARGE_FILE_BYTES: large.append((p,st.st_size))
                            if st.st_size>=DUPLICATE_MIN_BYTES:
                                size_groups.setdefault(st.st_size,[]).append(p)
                        except OSError: pass

            # Hash only files that have another same-size candidate; exact SHA-256 matching.
            for same_size in size_groups.values():
                if len(same_size)<2: continue
                hashes={}
                for p in same_size:
                    try:
                        h=hashlib.sha256()
                        with p.open("rb") as f:
                            for chunk in iter(lambda:f.read(1024*1024),b""): h.update(chunk)
                        hashes.setdefault(h.hexdigest(),[]).append(p)
                    except OSError: pass
                for group in hashes.values():
                    if len(group)>1:
                        for p in group: dupes.append((p,p.stat().st_size))

            apps=get_installed_apps()
            startup=get_startup_items()
            self.events.put(("done",temp,large,apps,startup,dupes))
        except Exception as e:
            self.events.put(("error",str(e)))

    def clear_tree(self, tree):
        for item in tree.get_children(): tree.delete(item)

    def poll(self):
        try:
            while True:
                ev=self.events.get_nowait()
                if ev[0]=="done":
                    _,self.temp_items,self.large_items,self.apps,self.startup,self.duplicates=ev
                    self.populate()
                    self.progress.stop(); self.scan_btn.config(state="normal"); self.clean_btn.config(state="normal")
                    self.status.set("Анализ завершён")
                elif ev[0]=="clean_done":
                    self.progress.stop(); self.clean_btn.config(state="normal")
                    self.status.set("Перемещение завершено")
                    messagebox.showinfo(APP_NAME,ev[1]); self.start_scan()
                elif ev[0]=="error":
                    self.progress.stop(); self.scan_btn.config(state="normal"); self.clean_btn.config(state="normal")
                    self.status.set("Ошибка анализа"); messagebox.showerror(APP_NAME,ev[1])
        except queue.Empty: pass
        self.after(120,self.poll)

    def populate(self):
        for t in (self.temp_tree,self.large_tree,self.apps_tree,self.start_tree,self.dupe_tree): self.clear_tree(t)
        self.temp_map={}
        for i,(p,size,age) in enumerate(self.temp_items):
            iid=f"t{i}"; self.temp_tree.insert("","end",iid=iid,values=(human_size(size),f"{age} дн.",str(p))); self.temp_map[iid]=p
        for p,size in self.large_items: self.large_tree.insert("","end",values=(human_size(size),str(p)))
        for row in self.apps: self.apps_tree.insert("","end",values=row)
        for row in self.startup: self.start_tree.insert("","end",values=row)
        for p,size in self.duplicates: self.dupe_tree.insert("","end",values=(human_size(size),str(p)))

    def clean_selected(self):
        chosen=self.temp_tree.selection()
        if not chosen:
            messagebox.showinfo(APP_NAME,"Выбери файлы во вкладке «Временный мусор»."); return
        paths=[self.temp_map[x] for x in chosen if x in self.temp_map]
        total=sum(p.stat().st_size for p in paths if p.exists())
        if not messagebox.askyesno(APP_NAME,f"Переместить {len(paths)} файлов ({human_size(total)}) в карантин?\n\nЭто не безвозвратное удаление."):
            return
        self.clean_btn.config(state="disabled"); self.progress.start(12); self.status.set("Перемещение в карантин…")
        threading.Thread(target=self.quarantine_worker,args=(paths,),daemon=True).start()

    def quarantine_worker(self,paths):
        QUARANTINE_DIR.mkdir(parents=True,exist_ok=True); moved=failed=0
        for p in paths:
            try:
                if not p.exists() or not safe_path(p): continue
                stamp=datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                dest=QUARANTINE_DIR/f"{stamp}__{p.name}"
                shutil.move(str(p),str(dest))
                dest.with_name(dest.name+".origin").write_text(str(p),encoding="utf-8")
                moved+=1; log_line(f"QUARANTINE {p} -> {dest}")
            except OSError: failed+=1
        self.events.put(("clean_done",f"В карантин перемещено: {moved}\nНе удалось: {failed}\n\n{QUARANTINE_DIR}"))

    def open_quarantine(self):
        QUARANTINE_DIR.mkdir(parents=True,exist_ok=True)
        win=tk.Toplevel(self); win.title("CLEAN FOX — карантин"); win.geometry("900x520"); win.configure(bg="#111318")
        tk.Label(win,text="Файлы в карантине",bg="#111318",fg="#f5f5f5",font=("Segoe UI",14,"bold")).pack(anchor="w",padx=16,pady=12)
        tree=self.make_tree(win,[("size","Размер",100),("path","Исходное расположение",700)])
        mapping={}
        for f in QUARANTINE_DIR.iterdir():
            if f.is_file() and not f.name.endswith(".origin"):
                side=f.with_name(f.name+".origin")
                try:
                    origin=side.read_text(encoding="utf-8") if side.exists() else "(путь неизвестен)"
                    iid=str(f); tree.insert("","end",iid=iid,values=(human_size(f.stat().st_size),origin))
                    mapping[iid]=(f,Path(origin) if origin!="(путь неизвестен)" else None,side)
                except OSError: pass
        def restore():
            restored=failed=0
            for iid in tree.selection():
                src,dest,side=mapping[iid]
                try:
                    if dest is None: raise OSError()
                    dest.parent.mkdir(parents=True,exist_ok=True)
                    if dest.exists(): dest=dest.with_name(dest.name+".restored")
                    shutil.move(str(src),str(dest))
                    if side.exists(): side.unlink()
                    log_line(f"RESTORE {src} -> {dest}"); tree.delete(iid); restored+=1
                except OSError: failed+=1
            messagebox.showinfo(APP_NAME,f"Восстановлено: {restored}\nНе удалось: {failed}",parent=win)
        self.button(win,"Восстановить выбранное",restore,True).pack(anchor="e",padx=16,pady=12)

    def _poll_events(self):
        self.poll()

if __name__=="__main__":
    app=CleanFox()
    app.mainloop()
