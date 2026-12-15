import queue
import json
import threading
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from drive_sync_config import AppConfig, load_config, save_config
from drive_sync_sync import DriveDownloader, generate_remote_manifest


BG = "#f3f5f9"
INK = "#182230"
MUTED = "#64748b"
ACCENT = "#2563eb"


def _choose_setup(root, initial_repository, initial_config=None):
    result = {"config": None}
    window = tk.Toplevel(root)
    window.title("Set up Drive Sync")
    window.configure(bg=BG)
    window.resizable(False, False)
    window.transient(root)
    window.grab_set()
    frame = ttk.Frame(window, padding=28, style="Card.TFrame")
    frame.pack(fill="both", expand=True, padx=22, pady=22)
    ttk.Label(frame, text="Connect a repository", style="Title.TLabel").pack(anchor="w")
    ttk.Label(frame, text="Choose what to compare with one or more public Google Drive folders.", style="Muted.TLabel").pack(anchor="w", pady=(5, 20))

    repo = tk.StringVar(value=initial_config.repository_path if initial_config else str(initial_repository))
    tracked = tk.StringVar(value=str(initial_config.tracked_path) if initial_config else str(initial_repository))
    drive = tk.Text(frame, width=58, height=4, wrap="word", relief="solid", borderwidth=1, font=("Segoe UI", 10))
    if initial_config:
        drive.insert("1.0", "\n".join(initial_config.drive_folder_urls))
    recursive = tk.BooleanVar(value=initial_config.recursive if initial_config else False)

    def field(label, variable, browse_command=None):
        ttk.Label(frame, text=label, style="Field.TLabel").pack(anchor="w", pady=(10, 5))
        row = ttk.Frame(frame)
        row.pack(fill="x")
        ttk.Entry(row, textvariable=variable, width=58).pack(side="left", fill="x", expand=True)
        if browse_command:
            ttk.Button(row, text="Browse…", command=browse_command).pack(side="left", padx=(8, 0))

    def choose_repo():
        selected = filedialog.askdirectory(title="Select repository", initialdir=repo.get())
        if selected:
            repo.set(selected)
            if tracked.get() == str(initial_repository):
                tracked.set(selected)

    def choose_tracked():
        selected = filedialog.askdirectory(title="Select folder to track", initialdir=repo.get())
        if selected:
            tracked.set(selected)

    field("Repository", repo, choose_repo)
    field("Folder to track", tracked, choose_tracked)
    ttk.Label(frame, text="Public Google Drive folder links (one per line)", style="Field.TLabel").pack(anchor="w", pady=(10, 5))
    drive.pack(fill="x")
    ttk.Checkbutton(frame, text="Include subfolders", variable=recursive).pack(anchor="w", pady=(14, 2))
    ttk.Label(frame, text="Files are compared by SHA-256. Downloads happen when you run a scan.", style="Muted.TLabel", wraplength=480).pack(anchor="w", pady=(3, 18))

    def save():
        try:
            repository_path = Path(repo.get()).expanduser().resolve()
            tracked_path = Path(tracked.get()).expanduser().resolve()
            tracked_setting = str(tracked_path.relative_to(repository_path)) if tracked_path != repository_path else "."
            drive_urls = [line.strip() for line in drive.get("1.0", "end").splitlines() if line.strip()]
            config = AppConfig(str(repository_path), tracked_setting, drive_urls, recursive.get())
            save_config(config)
            result["config"] = config
            window.destroy()
        except (ValueError, OSError) as error:
            messagebox.showerror("Check your settings", str(error), parent=window)

    buttons = ttk.Frame(frame)
    buttons.pack(fill="x", pady=(4, 0))
    button_text = "Save and continue" if initial_config is None else "Save and re-link"
    ttk.Button(buttons, text=button_text, style="Accent.TButton", command=save).pack(side="right")
    window.protocol("WM_DELETE_WINDOW", window.destroy)
    root.wait_window(window)
    return result["config"]


def _choose_destination_folder(root, folder_ids):
    if not folder_ids:
        return None
    if len(folder_ids) == 1:
        return folder_ids[0]
    result = {"folder_id": None}
    window = tk.Toplevel(root)
    window.title("Choose Drive destination")
    window.configure(bg=BG)
    window.resizable(False, False)
    window.transient(root)
    window.grab_set()
    frame = ttk.Frame(window, padding=22, style="Card.TFrame")
    frame.pack(fill="both", expand=True, padx=16, pady=16)
    ttk.Label(frame, text="Where should new files go?", style="Title.TLabel").pack(anchor="w")
    ttk.Label(
        frame,
        text="Choose the Drive folder for selected local-only files. Upload those files there, then upload the global manifest to any linked folder.",
        style="Muted.TLabel", wraplength=440,
    ).pack(anchor="w", pady=(6, 14))
    labels = [f"Drive folder {index + 1} — {folder_id}" for index, folder_id in enumerate(folder_ids)]
    choice = tk.StringVar(value=labels[0])
    ttk.Combobox(frame, textvariable=choice, values=labels, state="readonly", width=55).pack(fill="x")

    def confirm():
        result["folder_id"] = folder_ids[labels.index(choice.get())]
        window.destroy()

    ttk.Button(frame, text="Continue", style="Accent.TButton", command=confirm).pack(anchor="e", pady=(16, 0))
    window.protocol("WM_DELETE_WINDOW", window.destroy)
    root.wait_window(window)
    return result["folder_id"]


def open_gui(repository=None):
    repository = Path(repository or Path.cwd()).expanduser().resolve()
    root = tk.Tk()
    root.title("Drive Sync")
    root.geometry("1120x720")
    root.minsize(850, 560)
    root.configure(bg=BG)

    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure(".", font=("Segoe UI", 10), background=BG, foreground=INK)
    style.configure("TFrame", background=BG)
    style.configure("Card.TFrame", background="white")
    style.configure("Title.TLabel", font=("Segoe UI", 22, "bold"), background="white", foreground=INK)
    style.configure("Muted.TLabel", background="white", foreground=MUTED)
    style.configure("Field.TLabel", background="white", foreground=INK, font=("Segoe UI", 10, "bold"))
    style.configure("Header.TLabel", font=("Segoe UI", 20, "bold"), background=BG, foreground=INK)
    style.configure("Treeview", rowheight=34, background="white", fieldbackground="white", borderwidth=0)
    style.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"), background="#e9eef6", foreground="#344054", relief="flat")
    style.map("Treeview", background=[("selected", "#dbeafe")], foreground=[("selected", INK)])
    style.configure("Accent.TButton", background=ACCENT, foreground="white", padding=(14, 8), borderwidth=0)
    style.map("Accent.TButton", background=[("active", "#1d4ed8")])
    style.configure("TButton", padding=(11, 7))

    try:
        app_config = load_config(repository)
    except ValueError as error:
        messagebox.showerror("Configuration problem", str(error), parent=root)
        app_config = None
    if app_config is None:
        app_config = _choose_setup(root, repository)
    if app_config is None:
        root.destroy()
        return 0

    events = queue.Queue()
    downloader = DriveDownloader(app_config)
    state = {"busy": False, "rows": {}, "local_rows": {}, "result": None}
    status_text = tk.StringVar(value="Ready to scan the selected Drive folders.")
    progress_text = tk.StringVar(value="")

    header = ttk.Frame(root, padding=(24, 20, 24, 8))
    header.pack(fill="x")
    ttk.Label(header, text="Drive Sync", style="Header.TLabel").pack(anchor="w")
    repository_label = ttk.Label(header, text=f"{app_config.tracked_path}  ·  {len(app_config.drive_folder_urls)} Drive folder(s)", foreground=MUTED, wraplength=1030)
    repository_label.pack(anchor="w", pady=(5, 2))
    ttk.Label(header, textvariable=status_text, foreground=INK).pack(anchor="w", pady=(8, 0))
    ttk.Label(header, textvariable=progress_text, foreground=ACCENT).pack(anchor="w", pady=(3, 0))

    card = ttk.Frame(root, padding=12, style="Card.TFrame")
    card.pack(fill="both", expand=True, padx=24, pady=(12, 12))
    table = ttk.Treeview(card, columns=("select", "name", "status", "size", "sha", "modified"), show="headings")
    for column, title, width in (("select", "Select", 90), ("name", "File", 330), ("status", "Comparison", 125), ("size", "Size", 115), ("sha", "SHA-256", 165), ("modified", "Modified", 170)):
        table.heading(column, text=title)
        table.column(column, width=width, anchor="center" if column in {"select", "status"} else "w")
    scrollbar = ttk.Scrollbar(card, orient="vertical", command=table.yview)
    table.configure(yscrollcommand=scrollbar.set)
    table.pack(side="left", fill="both", expand=True)
    scrollbar.pack(side="right", fill="y")

    controls = ttk.Frame(root, padding=(24, 0, 24, 20))
    controls.pack(fill="x")
    refresh_button = ttk.Button(controls, text="Scan Drive")
    check_all_button = ttk.Button(controls, text="Check all")
    toggle_local_button = ttk.Button(controls, text="Toggle local")
    toggle_remote_button = ttk.Button(controls, text="Toggle remote")
    manifest_button = ttk.Button(controls, text="Prepare remote manifest")
    relink_button = ttk.Button(controls, text="Re-link")
    download_button = ttk.Button(controls, text="Download selected", style="Accent.TButton")
    refresh_button.pack(side="left")
    check_all_button.pack(side="left", padx=(8, 0))
    toggle_local_button.pack(side="left", padx=(8, 0))
    toggle_remote_button.pack(side="left", padx=(8, 0))
    manifest_button.pack(side="left", padx=(8, 0))
    relink_button.pack(side="left", padx=(8, 0))
    download_button.pack(side="right")

    def set_busy(busy, message=None):
        state["busy"] = busy
        for button in (refresh_button, check_all_button, toggle_local_button, toggle_remote_button, manifest_button, relink_button, download_button):
            button.configure(state="disabled" if busy else "normal")
        if message:
            status_text.set(message)

    def refresh_list():
        if state["busy"]:
            return
        set_busy(True, f"Scanning {len(app_config.drive_folder_urls)} Drive folder(s) and comparing SHA-256 signatures…")
        progress_text.set("")

        def work():
            try:
                result = downloader.scan(progress=lambda name, size, total: events.put(("progress", name, size, total)))
                events.put(("scan_done", result))
            except Exception as error:
                events.put(("error", str(error)))
        threading.Thread(target=work, daemon=True).start()

    def toggle_selection(event):
        if state["busy"] or table.identify_column(event.x) != "#1":
            return
        item_id = table.identify_row(event.y)
        if item_id not in state["rows"] and item_id not in state["local_rows"]:
            return
        values = list(table.item(item_id, "values"))
        values[0] = "☑" if values[0] == "☐" else "☐"
        table.item(item_id, values=values)
    table.bind("<Button-1>", toggle_selection)

    def relink():
        nonlocal app_config, downloader
        if state["busy"]:
            return
        updated = _choose_setup(root, app_config.repository, app_config)
        if updated is None:
            return
        app_config = updated
        downloader = DriveDownloader(app_config)
        table.delete(*table.get_children())
        state["rows"] = {}
        state["local_rows"] = {}
        state["result"] = None
        repository_label.configure(text=f"{app_config.tracked_path}  ·  {len(app_config.drive_folder_urls)} Drive folder(s)")
        status_text.set("Settings saved. Scan Drive to compare the new links.")
        progress_text.set("")

    relink_button.configure(command=relink)

    def toggle_group(item_ids):
        if state["busy"] or not item_ids:
            return
        select = not all(table.set(item_id, "select") == "☑" for item_id in item_ids)
        for item_id in item_ids:
            values = list(table.item(item_id, "values"))
            values[0] = "☑" if select else "☐"
            table.item(item_id, values=values)

    def check_all():
        for item_id in (*state["rows"].keys(), *state["local_rows"].keys()):
            values = list(table.item(item_id, "values"))
            values[0] = "☑"
            table.item(item_id, values=values)

    def download_selected():
        if state["busy"] or state["result"] is None:
            return
        selected = {drive_id for drive_id in state["rows"] if table.set(drive_id, "select") == "☑"}
        if not selected:
            messagebox.showinfo("Nothing selected", "Select the files you want to download.", parent=root)
            return
        set_busy(True, f"Downloading {len(selected)} file(s)…")

        def work():
            try:
                downloaded, failures = downloader.download(selected_ids=selected, progress=lambda name, size, total: events.put(("progress", name, size, total)))
                events.put(("download_done", downloaded, failures))
            except Exception as error:
                events.put(("error", str(error)))
        threading.Thread(target=work, daemon=True).start()

    def prepare_manifests():
        if state["busy"]:
            return
        selected_names = {
            name for item_id, name in state["local_rows"].items()
            if table.set(item_id, "select") == "☑"
        }
        selected_names.update(
            compared.metadata["name"]
            for drive_id, compared in state["rows"].items()
            if table.set(drive_id, "select") == "☑"
        )
        if not selected_names:
            messagebox.showinfo("Nothing selected", "Mark the files to include in the global manifest.", parent=root)
            return
        destination_folder_id = None
        if any(table.set(item_id, "select") == "☑" for item_id in state["local_rows"]):
            destination_folder_id = _choose_destination_folder(root, downloader.folder_ids)
            if destination_folder_id is None:
                return
        set_busy(True, "Preparing remote manifest…")

        def work():
            try:
                path = generate_remote_manifest(app_config, selected_names, destination_folder_id)
                events.put(("manifest_done", path, destination_folder_id))
            except Exception as error:
                events.put(("error", str(error)))
        threading.Thread(target=work, daemon=True).start()

    def render_result(result):
        table.delete(*table.get_children())
        state["rows"] = {}
        state["local_rows"] = {}
        for compared in result.files:
            item = compared.metadata
            drive_id = compared.drive_file.drive_id
            state["rows"][drive_id] = compared
            table.insert("", "end", iid=drive_id, values=("☐", item["name"], compared.status, f"{item['size_bytes']:,} bytes", item["sha256"][:16], item["modified_at"]))
        for index, name in enumerate(result.local_only):
            item_id = f"local-only-{index}"
            state["local_rows"][item_id] = name
            table.insert("", "end", iid=item_id, values=("☐", name, "local only", "—", "—", "—"))
        status_text.set(
            f"{len(result.files)} linked · {len(result.local_only)} local only"
        )

    def poll_events():
        try:
            while True:
                event = events.get_nowait()
                if event[0] == "progress":
                    _, name, size, total = event
                    progress_text.set(f"{name}: {size:,}" + (f" / {total:,} bytes" if total else " bytes"))
                elif event[0] == "scan_done":
                    state["result"] = event[1]
                    render_result(event[1])
                    progress_text.set("")
                    set_busy(False)
                    if event[1].manifest_issues:
                        messagebox.showwarning(
                            "Scan completed with manifest issues",
                            "The scan still listed local and remote files.\n\n"
                            + "\n".join(event[1].manifest_issues),
                            parent=root,
                        )
                elif event[0] == "download_done":
                    _, downloaded, failures = event
                    progress_text.set("")
                    set_busy(False, f"Downloaded {len(downloaded)} file(s)" + (f" · {len(failures)} failed" if failures else ""))
                    if failures:
                        messagebox.showerror("Some downloads failed", "\n".join(f"{name}: {error}" for name, error in failures), parent=root)
                    else:
                        refresh_list()
                elif event[0] == "manifest_done":
                    _, path, destination_folder_id = event
                    set_busy(False, "Prepared the global remote manifest.")
                    pending = []
                    try:
                        manifest = json.loads(Path(path).read_text(encoding="utf-8"))
                        pending = [row["name"] for row in manifest["files"] if row.get("drive_id") is None]
                    except (OSError, UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError):
                        pass
                    upload_note = (
                        "The manifest records the selected local files' SHA-256 values. Make sure the corresponding Drive files contain those exact bytes before uploading the manifest. "
                        + ("Upload these pending files to the selected destination folder: " + ", ".join(pending) + ". " if pending else "")
                        + "Then upload the manifest JSON to the root of any linked Drive folder.\n\n"
                    )
                    messagebox.showinfo(
                        "Manifest ready",
                        upload_note + str(path),
                        parent=root,
                    )
                elif event[0] == "error":
                    progress_text.set("")
                    set_busy(False, "The operation failed.")
                    messagebox.showerror("Drive error", event[1], parent=root)
        except queue.Empty:
            pass
        root.after(150, poll_events)

    def close_window():
        if state["busy"]:
            messagebox.showwarning("Operation in progress", "Wait for the current operation to finish.", parent=root)
            return
        downloader.close()
        root.destroy()

    refresh_button.configure(command=refresh_list)
    check_all_button.configure(command=check_all)
    toggle_local_button.configure(command=lambda: toggle_group(list(state["local_rows"])))
    toggle_remote_button.configure(command=lambda: toggle_group(list(state["rows"])))
    manifest_button.configure(command=prepare_manifests)
    download_button.configure(command=download_selected)
    root.protocol("WM_DELETE_WINDOW", close_window)
    poll_events()
    root.after(100, refresh_list)
    root.mainloop()
    return 0
