"""GUI for managing configured and scanned Tasmota devices."""

from __future__ import annotations

import ipaddress
import threading
import tkinter as tk
import webbrowser
from dataclasses import replace
from tkinter import messagebox, simpledialog, ttk

from .device_config import DeviceProfile
from .device_registry import DeviceRegistry
from .network_scan import scan_tasmota_network


class DeviceConfigView(ttk.Frame):
    COLUMNS = ("name", "hardware", "firmware", "info", "comment", "status", "active", "mcp", "read", "write")
    TITLES = {
        "host": "Host", "name": "Name", "hardware": "Hardware-Typ", "firmware": "Tasmota-Version",
        "info": "Info / Setup", "comment": "Kommentar", "status": "Status", "active": "Aktiv",
        "mcp": "MCP", "read": "Read-Tools", "write": "Write-Tools",
    }

    def __init__(self, master, store, project_root):
        super().__init__(master)
        self.store = store
        self.project_root = project_root
        self.registry = DeviceRegistry(store, project_root)
        self.profiles = {}
        self.sort_column = "host"
        self.sort_reverse = False
        self._scan_running = False
        self._config_signature = None

        toolbar = ttk.Frame(self, padding=8)
        toolbar.pack(fill="x")
        ttk.Button(toolbar, text="+ Gerät", command=self.add_device).pack(side="left")
        ttk.Button(toolbar, text="Netzwerk scannen", command=self.start_scan).pack(side="left", padx=6)
        ttk.Button(toolbar, text="Aktualisieren", command=self.refresh).pack(side="left")
        self.scan_status = tk.StringVar(value="Bereit")
        ttk.Label(toolbar, textvariable=self.scan_status).pack(side="left", padx=10)

        body = ttk.Frame(self, padding=(8, 0, 8, 8))
        body.pack(fill="both", expand=True)
        self.table = ttk.Treeview(body, columns=self.COLUMNS, show="tree headings", selectmode="browse")
        self.table.heading("#0", text=self.TITLES["host"], command=lambda: self.sort_by("host"))
        self.table.column("#0", width=180, minwidth=130, anchor="w")
        widths = {"name": 170, "hardware": 150, "firmware": 150, "info": 330, "comment": 190,
                  "status": 95, "active": 75, "mcp": 75, "read": 95, "write": 95}
        for column in self.COLUMNS:
            self.table.heading(column, text=self.TITLES[column], command=lambda c=column: self.sort_by(c))
            self.table.column(column, width=widths[column], minwidth=65, anchor="w")
        yscroll = ttk.Scrollbar(body, orient="vertical", command=self.table.yview)
        xscroll = ttk.Scrollbar(body, orient="horizontal", command=self.table.xview)
        self.table.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self.table.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)

        self.context_menu = tk.Menu(self, tearoff=False)
        self.context_menu.add_command(label="Bearbeiten…", command=self.edit_selected)
        self.context_menu.add_command(label="Kommentar bearbeiten…", command=self.edit_comment)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="Aktiv / Inaktiv umschalten", command=self.toggle_active)
        self.context_menu.add_command(label="MCP Start / Stop umschalten", command=self.toggle_mcp)
        self.context_menu.add_command(label="Read-Tools umschalten", command=lambda: self.toggle_permission("read"))
        self.context_menu.add_command(label="Write-Tools umschalten", command=lambda: self.toggle_permission("write"))
        self.context_menu.add_separator()
        self.context_menu.add_command(label="Entfernen…", command=self.remove_selected)
        self.table.bind("<Button-3>", self._show_context_menu)
        self.table.bind("<Double-1>", self._on_double_click)
        self.table.bind("<Button-1>", self._on_click, add="+")
        self.refresh()
        self.after(1500, self._poll_config)

    def _selected_profile(self):
        selection = self.table.selection()
        if not selection:
            return None
        return self.profiles.get(selection[0])

    def _show_context_menu(self, event):
        item = self.table.identify_row(event.y)
        if item:
            self.table.selection_set(item)
            self.context_menu.tk_popup(event.x_root, event.y_root)
        return "break"

    def _on_click(self, event):
        if self.table.identify_region(event.x, event.y) != "tree":
            return
        item = self.table.identify_row(event.y)
        profile = self.profiles.get(item)
        if profile:
            host = f"[{profile.host}]" if ":" in profile.host else profile.host
            webbrowser.open(f"http://{host}:{profile.port}/")
            return "break"

    def _on_double_click(self, event):
        if self.table.identify_region(event.x, event.y) == "cell" and self.table.identify_column(event.x) == "#5":
            item = self.table.identify_row(event.y)
            if item:
                self.table.selection_set(item)
                self.edit_comment()
                return "break"
        return None

    @staticmethod
    def _sort_value(column, profile):
        if column == "host":
            try:
                address = ipaddress.ip_address(profile.host)
                return (0, address.version, int(address))
            except ValueError:
                return (1, 0, profile.host.casefold())
        values = {
            "name": profile.name, "hardware": profile.hardware_type, "firmware": profile.firmware_version,
            "info": profile.setup_summary, "comment": profile.comment,
            "status": "Aktiv" if profile.active else "Inaktiv", "active": profile.active,
            "mcp": profile.enabled, "read": profile.allow_read_tools, "write": profile.allow_write_tools,
        }
        value = values[column]
        if column == "firmware":
            import re
            return tuple((1, int(piece)) if piece.isdigit() else (0, piece.casefold())
                         for piece in re.split(r"(\d+)", str(value)))
        return value.casefold() if isinstance(value, str) else value

    def sort_by(self, column):
        if self.sort_column == column:
            self.sort_reverse = not self.sort_reverse
        else:
            self.sort_column, self.sort_reverse = column, False
        self._update_sort_headings()
        self.refresh()

    def _update_sort_headings(self):
        for column in ("host", *self.COLUMNS):
            title = self.TITLES[column]
            if column == self.sort_column:
                title += " ▼" if self.sort_reverse else " ▲"
            if column == "host":
                self.table.heading("#0", text=title, command=lambda: self.sort_by("host"))
            else:
                self.table.heading(column, text=title, command=lambda c=column: self.sort_by(c))

    def refresh(self):
        try:
            profiles, errors = self.store.load()
        except Exception as exc:
            self.scan_status.set(f"Konfiguration konnte nicht gelesen werden: {exc}")
            return
        self.profiles = {profile.device_id: profile for profile in profiles}
        try:
            stat = self.store.path.stat()
            self._config_signature = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            self._config_signature = None
        self._update_sort_headings()
        for item in self.table.get_children(""):
            self.table.delete(item)
        ordered = sorted(profiles, key=lambda profile: self._sort_value(self.sort_column, profile),
                         reverse=self.sort_reverse)
        for profile in ordered:
            host = f"[{profile.host}]" if ":" in profile.host else profile.host
            values = (
                profile.name, profile.hardware_type or "—", profile.firmware_version or "—",
                profile.setup_summary or "—", profile.comment or "", "Online*" if profile.enabled else "Gestoppt",
                "Ja" if profile.active else "Nein", "Ja" if profile.enabled else "Nein",
                "Ja" if profile.allow_read_tools else "Nein", "Ja" if profile.allow_write_tools else "Nein",
            )
            self.table.insert("", "end", iid=profile.device_id, text=f"🌐 {host}:{profile.port}", values=values)
        if errors:
            self.scan_status.set(f"{len(profiles)} Gerät(e), {len(errors)} ungültige Profile")
        elif not self._scan_running:
            self.scan_status.set(f"{len(profiles)} Gerät(e) — Host anklicken öffnet Tasmota im Browser")

    def _poll_config(self):
        if not self.winfo_exists():
            return
        try:
            stat = self.store.path.stat()
            signature = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            signature = None
        if signature != self._config_signature and not self._scan_running:
            self.refresh()
        self.after(1500, self._poll_config)

    def start_scan(self):
        if self._scan_running:
            return
        self._scan_running = True
        self.scan_status.set("Scan läuft: 192.168.168.1–255 …")

        def worker():
            try:
                result = scan_tasmota_network(
                    self.store, self.project_root,
                    progress=lambda current, total: self.after(0, self.scan_status.set,
                                                               f"Scanne {current}/{total} …"),
                )
                self.after(0, self._scan_finished, result, None)
            except Exception as exc:
                self.after(0, self._scan_finished, None, exc)

        threading.Thread(target=worker, name="tasmota-network-scan", daemon=True).start()

    def _scan_finished(self, result, error):
        self._scan_running = False
        self.refresh()
        if error:
            self.scan_status.set(f"Scan fehlgeschlagen: {error}")
            return
        self.scan_status.set(f"Scan abgeschlossen: {result['found']} gefunden, {result['added']} neu/inaktiv gespeichert")

    def add_device(self):
        values = self._profile_dialog(title="Tasmota-Gerät hinzufügen")
        if not values:
            return
        try:
            self.registry.add(**values)
            self.refresh()
        except Exception as exc:
            messagebox.showerror("Gerät hinzufügen", str(exc), parent=self)

    def edit_selected(self):
        profile = self._selected_profile()
        if not profile:
            return
        values = self._profile_dialog(profile, title="Tasmota-Gerät bearbeiten")
        if values is None:
            return
        try:
            password = values.pop("password")
            self.store.upsert(replace(profile, **values), password=password)
            self.refresh()
        except Exception as exc:
            messagebox.showerror("Gerät bearbeiten", str(exc), parent=self)

    def _profile_dialog(self, profile=None, title="Tasmota-Gerät"):
        dialog = tk.Toplevel(self)
        dialog.title(title)
        dialog.transient(self.winfo_toplevel())
        dialog.grab_set()
        fields = {
            "name": tk.StringVar(value=profile.name if profile else ""),
            "host": tk.StringVar(value=profile.host if profile else ""),
            "port": tk.StringVar(value=str(profile.port if profile else 80)),
            "username": tk.StringVar(value=profile.username if profile else "admin"),
            "berry_dir": tk.StringVar(value=profile.berry_dir if profile else "lan-monitor-berry"),
        }
        password = tk.StringVar()
        remove_password = tk.BooleanVar(value=False)
        for row, (key, variable) in enumerate(fields.items()):
            ttk.Label(dialog, text={"name": "Name:", "host": "Host/IP:", "port": "HTTP-Port:",
                                   "username": "Benutzer:", "berry_dir": "Berry-Verzeichnis:"}[key]).grid(
                row=row, column=0, sticky="w", padx=10, pady=5)
            ttk.Entry(dialog, textvariable=variable, width=38).grid(row=row, column=1, sticky="ew", padx=10, pady=5)
        row = len(fields)
        ttk.Label(dialog, text="Web-Passwort:").grid(row=row, column=0, sticky="w", padx=10, pady=5)
        ttk.Entry(dialog, textvariable=password, width=38, show="*").grid(row=row, column=1, sticky="ew", padx=10, pady=5)
        if profile:
            ttk.Checkbutton(dialog, text="Gespeichertes Passwort entfernen", variable=remove_password).grid(
                row=row + 1, column=1, sticky="w", padx=10)
            ttk.Label(dialog, text="Leer lassen, um das gespeicherte Passwort beizubehalten.").grid(
                row=row + 2, column=1, sticky="w", padx=10)
        answer = {"value": None}

        def save():
            try:
                value = {key: variable.get().strip() for key, variable in fields.items()}
                value["port"] = int(value["port"])
                if remove_password.get() and password.get():
                    raise ValueError("Neues Passwort eingeben oder gespeichertes Passwort entfernen, nicht beides.")
                if profile:
                    probe = DeviceProfile.from_mapping({**profile.__dict__, **value})
                    answer["value"] = {key: getattr(probe, key) for key in fields}
                else:
                    answer["value"] = value
                answer["value"]["password"] = "" if remove_password.get() else (password.get() or None)
                dialog.destroy()
            except Exception as exc:
                messagebox.showerror("Ungültige Eingabe", str(exc), parent=dialog)

        buttons = ttk.Frame(dialog)
        buttons.grid(row=row + 3, column=0, columnspan=2, sticky="e", padx=10, pady=10)
        ttk.Button(buttons, text="Abbrechen", command=dialog.destroy).pack(side="right", padx=(5, 0))
        ttk.Button(buttons, text="Speichern", command=save).pack(side="right")
        dialog.columnconfigure(1, weight=1)
        self.wait_window(dialog)
        return answer["value"]

    def edit_comment(self):
        profile = self._selected_profile()
        if not profile:
            return
        comment = simpledialog.askstring("Kommentar bearbeiten", f"Kommentar für {profile.name}:",
                                         initialvalue=profile.comment, parent=self)
        if comment is None:
            return
        try:
            self.store.update(profile.device_id, comment=comment[:500])
            self.refresh()
            self.table.selection_set(profile.device_id)
        except Exception as exc:
            messagebox.showerror("Kommentar speichern", str(exc), parent=self)

    def remove_selected(self):
        profile = self._selected_profile()
        if not profile:
            return
        if not messagebox.askyesno("Gerät entfernen", f"Profil «{profile.name}» ({profile.host}) entfernen?",
                                   parent=self):
            return
        try:
            self.registry.remove(profile.device_id)
            self.refresh()
        except Exception as exc:
            messagebox.showerror("Gerät entfernen", str(exc), parent=self)

    def toggle_active(self):
        profile = self._selected_profile()
        if not profile:
            return
        try:
            self.registry.set_active(profile.device_id, not profile.active)
            self.refresh()
        except Exception as exc:
            messagebox.showerror("Gerätestatus", str(exc), parent=self)

    def toggle_mcp(self):
        profile = self._selected_profile()
        if not profile:
            return
        try:
            if profile.enabled:
                self.registry.stop(profile.device_id)
            else:
                result = self.registry.start(profile.device_id)
                if result.get("status") == "unreachable":
                    messagebox.showwarning("Tasmota nicht erreichbar", result.get("error", "Verbindung fehlgeschlagen"), parent=self)
            self.refresh()
        except Exception as exc:
            messagebox.showerror("MCP-Gerätestatus", str(exc), parent=self)

    def toggle_permission(self, which):
        profile = self._selected_profile()
        if not profile:
            return
        try:
            if which == "read":
                self.registry.set_permissions(profile.device_id, allow_read_tools=not profile.allow_read_tools)
            else:
                self.registry.set_permissions(profile.device_id, allow_write_tools=not profile.allow_write_tools)
            self.refresh()
        except Exception as exc:
            messagebox.showerror("MCP-Berechtigung", str(exc), parent=self)
