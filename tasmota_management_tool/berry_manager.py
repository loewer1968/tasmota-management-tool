"""Local Berry file editor and synchronizer for a Tasmota UFS filesystem."""

import base64
import json
import logging
import mimetypes
import os
import queue
import threading
import time
import tkinter as tk
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk


MAX_TASMOTA_FILENAME = 31


class BerryManagerWindow(tk.Toplevel):
    """Edit local files, compare with a Tasmota device, upload on confirmation."""

    def __init__(self, parent):
        super().__init__(parent)
        self.title("Berry-Dateimanager für Tasmota")
        self.geometry("1120x780")
        self.minsize(850, 600)
        self.parent = parent
        self.local_dir = tk.StringVar(value=str(Path.cwd()))
        self.host = tk.StringVar()
        self.http_port = tk.StringVar(value="80")
        self.username = tk.StringVar(value="admin")
        self.password = tk.StringVar()
        self.status = tk.StringVar(value="Lokales Verzeichnis auswählen und Gerätedaten eingeben.")
        self.local_files = {}
        self.remote_files = {}
        self.file_statuses = {}
        self.upload_selection = set()
        self.comparison_ready = False
        self.compared_device = None
        self.selected_local = None
        self.remote_cache = {}
        self.console_index = 0
        self.console_queue = queue.Queue()
        self.console_stop = threading.Event()
        self.console_thread = None
        self._build()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(100, self._drain_console_queue)

    def _build(self):
        connection = ttk.LabelFrame(self, text="Tasmota-Gerät und lokaler Ordner", padding=8)
        connection.pack(fill="x", padx=10, pady=(10, 5))
        ttk.Label(connection, text="Geräte-IP / Host:").grid(row=0, column=0, sticky="w")
        ttk.Entry(connection, textvariable=self.host, width=20).grid(row=0, column=1, padx=(5, 12), sticky="w")
        ttk.Label(connection, text="HTTP-Port:").grid(row=0, column=2, sticky="w")
        ttk.Entry(connection, textvariable=self.http_port, width=7).grid(row=0, column=3, padx=(5, 12), sticky="w")
        ttk.Label(connection, text="Benutzer:").grid(row=0, column=4, sticky="w")
        ttk.Entry(connection, textvariable=self.username, width=12).grid(row=0, column=5, padx=(5, 12), sticky="w")
        ttk.Label(connection, text="Web-Passwort:").grid(row=0, column=6, sticky="w")
        ttk.Entry(connection, textvariable=self.password, show="*", width=16).grid(row=0, column=7, padx=(5, 12), sticky="w")
        ttk.Label(connection, text="Berry-Ordner:").grid(row=1, column=0, sticky="w", pady=(7, 0))
        ttk.Entry(connection, textvariable=self.local_dir).grid(row=1, column=1, columnspan=6, padx=(5, 5), pady=(7, 0), sticky="ew")
        ttk.Button(connection, text="Ordner…", command=self.choose_directory).grid(row=1, column=7, pady=(7, 0), sticky="ew")
        connection.columnconfigure(1, weight=1)

        actions = ttk.Frame(self, padding=(10, 3))
        actions.pack(fill="x")
        ttk.Button(actions, text="Lokale Dateien laden", command=self.scan_local).pack(side="left")
        ttk.Button(actions, text="Mit Gerät vergleichen", command=self.compare_remote).pack(side="left", padx=5)
        ttk.Button(actions, text="Ausgewählte hochladen…", command=self.confirm_upload).pack(side="left", padx=5)
        ttk.Button(actions, text="Gerät neu starten…", command=self.restart_device).pack(side="right")

        split = ttk.Panedwindow(self, orient="vertical")
        split.pack(fill="both", expand=True, padx=10, pady=5)
        files_frame = ttk.Panedwindow(split, orient="horizontal")
        split.add(files_frame, weight=3)
        list_frame = ttk.LabelFrame(files_frame, text="Dateivergleich", padding=5)
        files_frame.add(list_frame, weight=2)
        columns = ("upload", "local", "remote", "state")
        self.file_tree = ttk.Treeview(list_frame, columns=columns, show="tree headings", selectmode="browse")
        self.file_tree.heading("#0", text="Datei")
        self.file_tree.heading("upload", text="Upload")
        self.file_tree.heading("local", text="Lokal")
        self.file_tree.heading("remote", text="Gerät")
        self.file_tree.heading("state", text="Vergleich")
        self.file_tree.column("#0", width=230, anchor="w")
        self.file_tree.column("upload", width=58, anchor="center", stretch=False)
        self.file_tree.column("local", width=75, anchor="e")
        self.file_tree.column("remote", width=75, anchor="e")
        self.file_tree.column("state", width=110, anchor="w")
        self.file_tree.pack(fill="both", expand=True)
        self.file_tree.bind("<<TreeviewSelect>>", self._select_file)
        self.file_tree.bind("<Button-1>", self._toggle_upload_checkbox, add="+")

        editor_frame = ttk.LabelFrame(files_frame, text="Lokaler Berry-Editor", padding=5)
        files_frame.add(editor_frame, weight=3)
        editor_toolbar = ttk.Frame(editor_frame)
        editor_toolbar.pack(fill="x", pady=(0, 5))
        self.filename_label = ttk.Label(editor_toolbar, text="Keine Datei ausgewählt")
        self.filename_label.pack(side="left", fill="x", expand=True)
        ttk.Button(editor_toolbar, text="Neue .be-Datei", command=self.new_file).pack(side="left", padx=4)
        ttk.Button(editor_toolbar, text="Lokal speichern", command=self.save_local).pack(side="left")
        editor_body = ttk.Frame(editor_frame)
        editor_body.pack(fill="both", expand=True)
        self.editor = tk.Text(editor_body, wrap="none", undo=True, font=("Consolas", 10), tabs=("4c",))
        editor_y = ttk.Scrollbar(editor_body, orient="vertical", command=self.editor.yview)
        editor_x = ttk.Scrollbar(editor_body, orient="horizontal", command=self.editor.xview)
        self.editor.configure(yscrollcommand=editor_y.set, xscrollcommand=editor_x.set)
        self.editor.grid(row=0, column=0, sticky="nsew")
        editor_y.grid(row=0, column=1, sticky="ns")
        editor_x.grid(row=1, column=0, sticky="ew")
        editor_body.rowconfigure(0, weight=1)
        editor_body.columnconfigure(0, weight=1)

        console_frame = ttk.LabelFrame(split, text="Tasmota-Konsole (HTTP)", padding=5)
        split.add(console_frame, weight=2)
        console_controls = ttk.Frame(console_frame)
        console_controls.pack(fill="x", pady=(0, 5))
        ttk.Button(console_controls, text="Konsole verbinden", command=self.connect_console).pack(side="left")
        ttk.Button(console_controls, text="Trennen", command=self.disconnect_console).pack(side="left", padx=5)
        ttk.Label(console_controls, text="Befehl:").pack(side="left", padx=(12, 4))
        self.command = tk.StringVar()
        command_entry = ttk.Entry(console_controls, textvariable=self.command)
        command_entry.pack(side="left", fill="x", expand=True)
        command_entry.bind("<Return>", self.send_command)
        self.console = tk.Text(console_frame, height=8, wrap="word", state="disabled", font=("Consolas", 9))
        console_scroll = ttk.Scrollbar(console_frame, orient="vertical", command=self.console.yview)
        self.console.configure(yscrollcommand=console_scroll.set)
        self.console.pack(side="left", fill="both", expand=True)
        console_scroll.pack(side="right", fill="y")

        ttk.Label(self, textvariable=self.status, anchor="w", padding=(10, 4)).pack(fill="x")

    def choose_directory(self):
        selected = filedialog.askdirectory(title="Berry-Dateiverzeichnis auswählen", initialdir=self.local_dir.get())
        if selected:
            self.local_dir.set(selected)
            self.scan_local()

    def _directory(self):
        path = Path(self.local_dir.get()).expanduser().resolve()
        if not path.is_dir():
            raise ValueError("Bitte ein vorhandenes lokales Verzeichnis auswählen.")
        return path

    def scan_local(self):
        try:
            folder = self._directory()
            self.local_files = {item.name: item for item in folder.iterdir() if item.is_file()}
            self.upload_selection.intersection_update(self.local_files)
            self.comparison_ready = False
            self._refresh_tree()
            self.status.set(f"{len(self.local_files)} lokale Dateien in {folder}")
            return True
        except (OSError, ValueError) as exc:
            messagebox.showerror("Lokales Verzeichnis", str(exc), parent=self)
            return False

    def _save_pending_edits(self):
        if not self.editor.edit_modified():
            return True
        if not messagebox.askyesno("Ungespeicherte Änderung", "Änderung vor dem Vergleich lokal speichern?", parent=self):
            return False
        return self.save_local()

    def _connection(self):
        host = self.host.get().strip()
        if not host:
            raise ValueError("Bitte die IP-Adresse oder den Hostnamen des Tasmota-Geräts eingeben.")
        port = int(self.http_port.get().strip())
        if not 1 <= port <= 65535:
            raise ValueError("Der HTTP-Port muss zwischen 1 und 65535 liegen.")
        host_for_url = host.strip("[]")
        if ":" in host_for_url:
            host_for_url = f"[{host_for_url}]"
        base = f"http://{host_for_url}:{port}"
        headers = {"User-Agent": "Tasmota-Management-Tool/0.1", "Referer": f"http://{host.strip('[]')}/"}
        username = self.username.get().strip()
        password = self.password.get()
        if password:
            token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
            headers["Authorization"] = "Basic " + token
        return base, headers, username, password

    def _request(self, path, *, data=None, headers=None, timeout=10, connection=None):
        base, common_headers, username, password = connection or self._connection()
        url = base + path
        request_headers = dict(common_headers)
        if headers:
            request_headers.update(headers)
        # Tasmota's command API accepts credentials as query parameters.
        if path.startswith(("/cm?", "/cs?")) and password:
            separator = "&" if "?" in path else "?"
            url += separator + urllib.parse.urlencode({"user": username, "password": password})
        request = urllib.request.Request(url, data=data, headers=request_headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(f"HTTP {exc.code}: {body}") from exc

    def _command(self, command, connection=None):
        path = "/cm?" + urllib.parse.urlencode({"cmnd": command})
        status, body = self._request(path, timeout=10, connection=connection)
        if status != 200:
            raise RuntimeError(f"Tasmota antwortete mit HTTP {status}.")
        return json.loads(body.decode("utf-8", errors="replace"))

    @staticmethod
    def _remote_listing(payload):
        if isinstance(payload, dict) and isinstance(payload.get("UfsList"), list):
            result = {}
            for entry in payload["UfsList"]:
                if isinstance(entry, list) and entry and isinstance(entry[0], str):
                    filename = entry[0].rsplit("/", 1)[-1]
                    if filename:
                        result[filename] = int(entry[2]) if len(entry) > 2 else None
            return result
        if isinstance(payload, dict) and "UfsList" in payload:
            # Some Tasmota builds represent an empty UFS directory as null/empty text.
            listing = payload["UfsList"]
            if listing is None or listing == "" or listing == 0 or listing == {}:
                return {}
        if isinstance(payload, dict):
            for value in payload.values():
                found = BerryManagerWindow._remote_listing(value)
                if found is not None:
                    return found
        return None

    def compare_remote(self):
        if not self._save_pending_edits() or not self.scan_local():
            return
        try:
            connection = self._connection()
            self.comparison_ready = False
            local_snapshot = dict(self.local_files)
            self.status.set("Lese Dateiliste und Inhalte vom Tasmota-Gerät…")
            threading.Thread(target=self._compare_worker, args=(local_snapshot, connection), daemon=True).start()
        except (OSError, ValueError) as exc:
            messagebox.showerror("Vergleich fehlgeschlagen", str(exc), parent=self)

    def _compare_worker(self, local_files, connection):
        try:
            payload = self._command("UfsList", connection)
            listing = self._remote_listing(payload)
            if listing is None:
                raise RuntimeError("UfsList lieferte keine Dateiliste. Prüfe Firmware, Webserver-Zugang und UFS.")
            remote_cache = {}
            statuses = {}
            for name in set(local_files) | set(listing):
                local = local_files.get(name)
                remote_size = listing.get(name)
                if local is None:
                    statuses[name] = "Nur Gerät"
                elif remote_size is None:
                    statuses[name] = "Nur lokal"
                elif local.stat().st_size != remote_size:
                    statuses[name] = "Unterschiedlich"
                else:
                    encoded = urllib.parse.urlencode({"download": "/" + name})
                    status, remote_data = self._request("/ufsd?" + encoded, timeout=20, connection=connection)
                    if status != 200:
                        raise RuntimeError(f"Download von {name} fehlgeschlagen (HTTP {status}).")
                    remote_cache[name] = remote_data
                    local_data = local.read_bytes()
                    statuses[name] = "Identisch" if local_data == remote_data else "Unterschiedlich"
            self.console_queue.put(("compare_done", (listing, remote_cache, statuses, connection[0])))
        except Exception as exc:
            logging.exception("Berry-Dateien konnten nicht verglichen werden")
            self.console_queue.put(("compare_error", str(exc)))

    def _refresh_tree(self, statuses=None):
        if statuses is not None:
            self.file_statuses = statuses
        statuses = self.file_statuses
        selected = self.selected_local.name if self.selected_local else None
        self.file_tree.delete(*self.file_tree.get_children())
        names = sorted(set(self.local_files) | set(self.remote_files), key=str.casefold)
        for name in names:
            local = self.local_files.get(name)
            remote_size = self.remote_files.get(name)
            state = statuses.get(name)
            if state is None:
                state = "Lokal" if local else "Nur Gerät"
            self.file_tree.insert("", "end", iid=name, text=name,
                                  values=("[x]" if name in self.upload_selection else "[ ]",
                                          local.stat().st_size if local else "—",
                                          remote_size if remote_size is not None else ("vorhanden" if name in self.remote_files else "—"),
                                          state))
        if selected and selected in self.local_files:
            self.file_tree.selection_set(selected)

    def _toggle_upload_checkbox(self, event):
        if self.file_tree.identify_region(event.x, event.y) != "cell":
            return
        if self.file_tree.identify_column(event.x) != "#1":
            return
        name = self.file_tree.identify_row(event.y)
        if not name or name not in self.local_files:
            return
        if name in self.upload_selection:
            self.upload_selection.remove(name)
        else:
            self.upload_selection.add(name)
        self._refresh_tree()
        return "break"

    def _select_file(self, _event=None):
        selection = self.file_tree.selection()
        if not selection:
            return
        name = selection[0]
        path = self.local_files.get(name)
        if not path:
            self._append_console(f"{name} liegt nur auf dem Gerät; ein Download in den lokalen Ordner ist noch nicht implementiert.\n")
            return
        if self.selected_local == path:
            return
        if self.editor.edit_modified() and self.selected_local and self.selected_local != path:
            if not messagebox.askyesno("Ungespeicherte Änderung", "Lokale Änderungen verwerfen und andere Datei öffnen?", parent=self):
                self.file_tree.selection_set(self.selected_local.name)
                return
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            messagebox.showerror("Datei konnte nicht geöffnet werden", str(exc), parent=self)
            return
        self.selected_local = path
        self.filename_label.configure(text=str(path))
        self.editor.delete("1.0", "end")
        self.editor.insert("1.0", content)
        self.editor.edit_modified(False)

    def new_file(self):
        folder = self._directory()
        name = simpledialog.askstring("Neue Datei", "Dateiname (Berry-Datei mit .be):", parent=self)
        if not name:
            return
        if Path(name).name != name or not name.endswith(".be"):
            messagebox.showerror("Ungültiger Dateiname", "Bitte einen einfachen Dateinamen ohne Ordnerpfad mit Endung .be eingeben.", parent=self)
            return
        path = folder / name
        if path.exists():
            messagebox.showerror("Datei existiert", f"{name} ist bereits vorhanden.", parent=self)
            return
        self.selected_local = path
        self.filename_label.configure(text=str(path) + " (neu)")
        self.editor.delete("1.0", "end")
        self.editor.edit_modified(False)

    def save_local(self):
        if not self.selected_local:
            messagebox.showinfo("Keine Datei ausgewählt", "Wähle zuerst eine lokale Datei aus oder erstelle eine neue .be-Datei.", parent=self)
            return False
        try:
            self.selected_local.write_text(self.editor.get("1.0", "end-1c"), encoding="utf-8", newline="\n")
            self.editor.edit_modified(False)
            self.scan_local()
            self.status.set(f"Lokal gespeichert: {self.selected_local.name}")
            return True
        except OSError as exc:
            messagebox.showerror("Speichern fehlgeschlagen", str(exc), parent=self)
            return False

    def _upload_one(self, path, connection):
        name = path.name
        if len(name) > MAX_TASMOTA_FILENAME:
            raise ValueError(f"{name}: Dateiname länger als {MAX_TASMOTA_FILENAME} Zeichen; Tasmota UFS lehnt ihn ab.")
        if any(character in name for character in '\r\n"\\'):
            raise ValueError(f"{name}: Dateiname enthält für den Upload nicht unterstützte Zeichen.")
        content = path.read_bytes()
        # Fetch the UFS manager first: Tasmota uses this GET to initialize the upload type.
        self._request("/ufsd", timeout=10, connection=connection)
        boundary = "----TasmotaManagementTool" + str(int(time.time() * 1000))
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"ufsu\"; filename=\"{name}\"\r\n"
                f"Content-Type: {mime}\r\n\r\n").encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("ascii")
        encoded = urllib.parse.urlencode({"fsz": str(len(content))})
        status, response = self._request("/ufsu?" + encoded, data=body,
                                         headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                                         timeout=30, connection=connection)
        page = response.decode("utf-8", errors="replace")
        if status != 200:
            raise RuntimeError(f"Upload von {name} fehlgeschlagen (HTTP {status}). {page[:300]}")
        # Read back and compare so a success page alone is not treated as proof.
        _, downloaded = self._request("/ufsd?" + urllib.parse.urlencode({"download": "/" + name}),
                                      timeout=20, connection=connection)
        if downloaded != content:
            raise RuntimeError(f"{name}: Rücklesen nach Upload stimmt nicht mit der lokalen Datei überein.")
        return len(content)

    def confirm_upload(self):
        if not self._save_pending_edits():
            return
        if not self.comparison_ready:
            messagebox.showinfo("Erst vergleichen", "Bitte zuerst «Mit Gerät vergleichen» ausführen.", parent=self)
            return
        try:
            connection = self._connection()
        except ValueError as exc:
            messagebox.showerror("Geräteverbindung", str(exc), parent=self)
            return
        if connection[0] != self.compared_device:
            messagebox.showerror("Gerät gewechselt", "Die Gerätedaten wurden seit dem Vergleich geändert. Bitte erneut vergleichen.", parent=self)
            return
        selected = [self.local_files[name] for name in sorted(self.upload_selection)
                    if name in self.local_files]
        if not selected:
            messagebox.showinfo("Keine Dateien ausgewählt", "Markiere in der Spalte «Upload» mindestens eine lokale Datei.", parent=self)
            return
        too_long = [path.name for path in selected if len(path.name) > MAX_TASMOTA_FILENAME]
        display = "\n".join(f"• {path.name}" for path in selected)
        warning = ("Folgende Dateien werden auf das Gerät hochgeladen und gleichnamige Dateien überschrieben:\n\n"
                   + display + "\n\nFortfahren?")
        if too_long:
            messagebox.showerror("Dateiname zu lang", "Diese Dateien überschreiten das Tasmota-Limit von 31 Zeichen:\n\n" + "\n".join(too_long), parent=self)
            return
        if not messagebox.askyesno("Upload bestätigen", warning, parent=self):
            return
        self.status.set(f"Lade {len(selected)} ausgewählte Datei(en) hoch…")
        threading.Thread(target=self._upload_worker, args=(selected, connection), daemon=True).start()

    def _upload_worker(self, changed, connection):
        try:
            for path in changed:
                count = self._upload_one(path, connection)
                self.console_queue.put(("line", f"Upload erfolgreich: {path.name} ({count} Bytes), Rückleseprüfung OK.\n"))
            self.console_queue.put(("upload_done", None))
        except Exception as exc:
            logging.exception("Berry-Datei-Upload fehlgeschlagen")
            self.console_queue.put(("upload_error", str(exc)))

    def restart_device(self):
        host = self.host.get().strip()
        if not host:
            messagebox.showerror("Geräte-IP fehlt", "Bitte zuerst die Tasmota-IP eingeben.", parent=self)
            return
        if not messagebox.askyesno("Tasmota neu starten?", f"Das Gerät {host} wird sofort neu gestartet. Fortfahren?", parent=self):
            return
        try:
            connection = self._connection()
        except ValueError as exc:
            messagebox.showerror("Geräteverbindung", str(exc), parent=self)
            return
        threading.Thread(target=self._restart_worker, args=(connection,), daemon=True).start()

    def _restart_worker(self, connection):
        try:
            result = self._command("Restart 1", connection)
            self.console_queue.put(("line", f"Neustart ausgelöst: {result}\n"))
        except Exception as exc:
            self.console_queue.put(("line", f"Neustart fehlgeschlagen: {exc}\n"))

    def connect_console(self):
        if not self.host.get().strip():
            messagebox.showerror("Geräte-IP fehlt", "Bitte zuerst die Tasmota-IP eingeben.", parent=self)
            return
        if self.console_thread and self.console_thread.is_alive():
            return
        self.console_stop.clear()
        self.console_index = 0
        try:
            self.console_connection = self._connection()
        except ValueError as exc:
            messagebox.showerror("Geräteverbindung", str(exc), parent=self)
            return
        self.console_thread = threading.Thread(target=self._console_worker, daemon=True)
        self.console_thread.start()
        self._append_console("\n--- Tasmota-Konsole verbunden ---\n")

    def _console_worker(self):
        while not self.console_stop.is_set():
            try:
                path = "/cs?" + urllib.parse.urlencode({"c2": str(self.console_index)})
                status, body = self._request(path, timeout=8, connection=self.console_connection)
                if status != 200:
                    raise RuntimeError(f"HTTP {status}")
                fields = body.decode("utf-8", errors="replace").split("}1")
                if len(fields) >= 3:
                    try:
                        self.console_index = int(fields[0])
                    except ValueError:
                        pass
                    text = "\n".join(part for part in fields[2:] if part.strip())
                    if text:
                        self.console_queue.put(("line", text + "\n"))
                elif body.strip():
                    self.console_queue.put(("line", "Unerwartete Konsolenantwort: " + body[:300].decode("utf-8", errors="replace") + "\n"))
            except Exception as exc:
                if not self.console_stop.is_set():
                    self.console_queue.put(("line", f"Konsolenverbindung: {exc}\n"))
                break
            self.console_stop.wait(1.0)

    def disconnect_console(self):
        self.console_stop.set()

    def send_command(self, _event=None):
        command = self.command.get().strip()
        if not command:
            return "break"
        self.command.set("")
        self._append_console(f"\n> {command}\n")
        try:
            connection = self._connection()
        except ValueError as exc:
            self._append_console(f"Befehl fehlgeschlagen: {exc}\n")
            return "break"

        def worker():
            try:
                result = self._command(command, connection)
                self.console_queue.put(("line", json.dumps(result, ensure_ascii=False) + "\n"))
            except Exception as exc:
                self.console_queue.put(("line", f"Befehl fehlgeschlagen: {exc}\n"))

        threading.Thread(target=worker, daemon=True).start()
        return "break"

    def _append_console(self, text):
        self.console.configure(state="normal")
        self.console.insert("end", text.replace("\r\n", "\n").replace("\r", "\n"))
        self.console.see("end")
        self.console.configure(state="disabled")

    def _drain_console_queue(self):
        try:
            while True:
                kind, payload = self.console_queue.get_nowait()
                if kind == "line":
                    self._append_console(payload)
                elif kind == "compare_done":
                    self.remote_files, self.remote_cache, statuses, self.compared_device = payload
                    self.comparison_ready = True
                    self.file_statuses = statuses
                    self.upload_selection = {name for name, state in statuses.items()
                                             if name in self.local_files and state != "Identisch"}
                    self._refresh_tree(statuses)
                    changed = sum(1 for value in statuses.values() if value != "Identisch")
                    if not self.remote_files:
                        self.status.set(f"Geräte-UFS ist leer; {len(self.local_files)} lokale Datei(en) sind neu und vorausgewählt.")
                    else:
                        self.status.set(f"Vergleich abgeschlossen: {len(statuses)} Dateien, {changed} Abweichungen.")
                elif kind == "compare_error":
                    self.status.set("Vergleich fehlgeschlagen.")
                    messagebox.showerror("Vergleich fehlgeschlagen", payload, parent=self)
                elif kind == "upload_done":
                    self.status.set("Upload abgeschlossen; gleiche Dateien werden erneut verglichen…")
                    self.compare_remote()
                elif kind == "upload_error":
                    self.status.set("Upload fehlgeschlagen.")
                    messagebox.showerror("Upload fehlgeschlagen", payload, parent=self)
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(100, self._drain_console_queue)

    def close(self):
        if self.editor.edit_modified():
            if not messagebox.askyesno("Ungespeicherte Änderung", "Ungespeicherte lokale Änderungen verwerfen und Fenster schließen?", parent=self):
                return
        self.disconnect_console()
        self.destroy()
        self.file_tree.column("upload", width=58, anchor="center", stretch=False)
