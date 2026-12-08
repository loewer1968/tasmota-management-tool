#!/usr/bin/env python3
"""Simple German GUI for viewing Tasmota JSON and binary backup files."""

import json
import glob
import logging
import os
import queue
import importlib.util
import shutil
import site
import subprocess
import sys
import sysconfig
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from .data import device_details, device_network_details, flatten
from .device_config import DeviceConfigStore
from .device_config_view import DeviceConfigView


PROJECT_ROOT = Path(__file__).resolve().parent.parent
MCP_CALL_LOG_PATH = Path(os.environ.get("TASMOTA_MCP_LOG", PROJECT_ROOT / "logs" / "tasmota_mcp_calls.jsonl"))
MCP_SERVER_URL = "http://127.0.0.1:8765/mcp"
MCP_SERVER_LOG_PATH = PROJECT_ROOT / "logs" / "tasmota_mcp_server.log"


class ConsoleLogView(ttk.Frame):
    """Searchable console output; filtering never removes the underlying log."""

    def __init__(self, parent):
        super().__init__(parent)
        self.query = tk.StringVar()
        self.regex = tk.BooleanVar(value=False)
        self.mark = tk.BooleanVar(value=True)
        self.filter = tk.BooleanVar(value=False)
        self.autoscroll = tk.BooleanVar(value=True)
        self.search_status = tk.StringVar()
        self.pattern = None

        toolbar = ttk.Frame(self)
        toolbar.pack(fill="x", pady=(0, 5))
        ttk.Label(toolbar, text="Suchen:").pack(side="left")
        ttk.Entry(toolbar, textvariable=self.query, width=24).pack(side="left", fill="x", expand=True, padx=5)
        ttk.Checkbutton(toolbar, text="Regex", variable=self.regex).pack(side="left")
        ttk.Checkbutton(toolbar, text="Treffer markieren", variable=self.mark).pack(side="left", padx=(5, 0))
        ttk.Checkbutton(toolbar, text="Nur Treffer", variable=self.filter).pack(side="left", padx=(5, 0))
        ttk.Checkbutton(toolbar, text="Autoscroll", variable=self.autoscroll,
                        command=self._scroll_if_enabled).pack(side="left", padx=(5, 0))
        ttk.Label(self, textvariable=self.search_status, foreground="red").pack(anchor="w")

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        self.text = tk.Text(body, wrap="none", font=("Consolas", 10), state="disabled")
        scroll_y = ttk.Scrollbar(body, orient="vertical", command=self.text.yview)
        scroll_x = ttk.Scrollbar(body, orient="horizontal", command=self.text.xview)
        self.text.configure(yscrollcommand=scroll_y.set, xscrollcommand=scroll_x.set)
        self.text.grid(row=0, column=0, sticky="nsew")
        scroll_y.grid(row=0, column=1, sticky="ns")
        scroll_x.grid(row=1, column=0, sticky="ew")
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)
        self.text.tag_configure("search_match", background="#ffe066", foreground="#000000")
        self.text.tag_configure("search_hidden", elide=True)
        for variable in (self.query, self.regex, self.mark, self.filter):
            variable.trace_add("write", self._search_changed)

    def _scroll_if_enabled(self):
        if self.autoscroll.get():
            self.text.see("end")

    def _search_changed(self, *_):
        query = self.query.get()
        self.pattern = None
        self.search_status.set("")
        if query:
            try:
                self.pattern = re.compile(query if self.regex.get() else re.escape(query), re.IGNORECASE)
            except re.error as exc:
                self.search_status.set(f"Ungültiger regulärer Ausdruck: {exc}")
        self._apply_search("1.0")
        self._scroll_if_enabled()

    def _apply_search(self, start):
        self.text.tag_remove("search_match", start, "end")
        self.text.tag_remove("search_hidden", start, "end")
        if self.pattern is None:
            return
        first_line = int(self.text.index(start).split(".")[0])
        content = self.text.get(start, "end-1c")
        lines = content.split("\n")
        for offset, value in enumerate(lines):
            number = first_line + offset
            matches = list(self.pattern.finditer(value))
            line_start = f"{number}.0"
            if self.filter.get() and not matches:
                line_end = f"{number}.end+1c" if offset < len(lines) - 1 else f"{number}.end"
                self.text.tag_add("search_hidden", line_start, line_end)
            if self.mark.get():
                for match in matches:
                    if match.start() != match.end():
                        self.text.tag_add("search_match", f"{line_start}+{match.start()}c",
                                          f"{line_start}+{match.end()}c")

    def append(self, text):
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        start = self.text.index("end-1c linestart")
        self.text.configure(state="normal")
        self.text.insert("end", text)
        self._apply_search(start)
        self._scroll_if_enabled()
        self.text.configure(state="disabled")


def configure_logging():
    """Write diagnostics next to the program, in a dedicated logs folder."""
    log_dir = PROJECT_ROOT / "logs"
    os.makedirs(log_dir, exist_ok=True)
    log_path = log_dir / "tasmota_management_tool.log"
    # FileHandler supports UTF-8 on older Python versions too; the `encoding`
    # argument to basicConfig itself was added only in Python 3.9.
    logging.basicConfig(
        handlers=[logging.FileHandler(log_path, encoding="utf-8")],
        level=logging.DEBUG,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    logging.info("Tasmota Management Tool gestartet; Programmordner=%s; Python=%s", PROJECT_ROOT, sys.executable)
    return str(log_path)


class MCPCallLogWindow(tk.Toplevel):
    """Live, expandable table for MCP calls and their send/receive data."""

    def __init__(self, parent):
        super().__init__(parent)
        self.title("Tasmota MCP-Aufrufprotokoll")
        self.geometry("1120x620")
        self.minsize(720, 360)
        self.log_path = MCP_CALL_LOG_PATH
        self.offset = 0
        self.file_id = None
        self.calls = {}
        self.follow_tail = tk.BooleanVar(value=True)
        try:
            capture_raw = parent.device_store.get_settings()["capture_raw_data"]
        except Exception:
            capture_raw = False
        self.capture_raw = tk.BooleanVar(value=capture_raw)

        toolbar = ttk.Frame(self, padding=8)
        toolbar.pack(fill="x")
        ttk.Label(toolbar, text=f"MCP-Aufrufe: {self.log_path}").pack(side="left", fill="x", expand=True)
        ttk.Checkbutton(toolbar, text="Raw-Daten mitschreiben", variable=self.capture_raw,
                        command=self._save_raw_setting).pack(side="left", padx=8)
        ttk.Checkbutton(toolbar, text="Zum neuesten Eintrag springen", variable=self.follow_tail).pack(side="left", padx=8)
        ttk.Button(toolbar, text="Raw-Daten anzeigen…", command=self._show_selected_raw).pack(side="right")

        body = ttk.Frame(self, padding=(8, 0, 8, 8))
        body.pack(fill="both", expand=True)
        columns = ("time", "device", "tool", "status", "duration", "summary")
        self.table = ttk.Treeview(body, columns=columns, show="tree headings")
        self.table.heading("#0", text="Aufruf / Richtung")
        for col, title in zip(columns, ("Zeit", "Gerät", "Tool", "Status", "Dauer", "Send / Receive-Info")):
            self.table.heading(col, text=title)
        self.table.column("#0", width=170, anchor="w")
        self.table.column("time", width=90, anchor="w")
        self.table.column("device", width=150, anchor="w")
        self.table.column("tool", width=150, anchor="w")
        self.table.column("status", width=100, anchor="center")
        self.table.column("duration", width=75, anchor="e")
        self.table.column("summary", width=420, anchor="w")
        yscroll = ttk.Scrollbar(body, orient="vertical", command=self.table.yview)
        xscroll = ttk.Scrollbar(body, orient="horizontal", command=self.table.xview)
        self.table.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self.table.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)
        self._load_recent()
        self.after(400, self._poll)

    @staticmethod
    def _clock(event):
        stamp = event.get("time", "")
        return stamp.split("T", 1)[1].split("+", 1)[0] if "T" in stamp else stamp

    def _save_raw_setting(self):
        if self.capture_raw.get() and not messagebox.askyesno(
                "Raw-Aufzeichnung aktivieren?",
                "MCP-Argumente und Ergebnisse können Berry-Code oder Geräteinhalte enthalten. "
                "Passwörter werden redigiert, andere Nutzdaten werden begrenzt im lokalen Log gespeichert. "
                "Raw-Aufzeichnung einschalten?", parent=self):
            self.capture_raw.set(False)
            return
        try:
            self.master.device_store.set_capture_raw_data(self.capture_raw.get())
        except Exception as exc:
            messagebox.showerror("Protokolleinstellung", str(exc), parent=self)
            self.capture_raw.set(False)

    def _ingest(self, event):
        call_id = event.get("call_id")
        if not call_id:
            return False
        call = self.calls.setdefault(call_id, {"events": {}, "open": False})
        call["events"][event.get("phase", "unknown")] = event
        if len(self.calls) > 500:
            self.calls.pop(next(iter(self.calls)))
        return True

    def _render(self):
        opened = {iid for iid in self.table.get_children("") if self.table.item(iid, "open")}
        selected = self.table.selection()
        selected = selected[0] if selected else None
        for item in self.table.get_children(""):
            self.table.delete(item)
        for call_id, call in self.calls.items():
            events = call["events"]
            start = events.get("start", {})
            done = events.get("done", {})
            error = events.get("error", {})
            final = error or done
            device = start.get("device_name") or start.get("device_id") or "—"
            status = "Fehler" if error else ("Erfolgreich" if done else "läuft")
            summary = final.get("summary", "Aufruf gestartet")
            iid = "call:" + call_id
            self.table.insert("", "end", iid=iid, text="MCP-Aufruf", open=iid in opened,
                              values=(self._clock(start), device, start.get("tool", ""), status,
                                      f"{final.get('duration_ms', '')} ms" if final else "", summary))
            for phase, title in (("send", "Senden →"), ("receive", "← Empfangen")):
                detail = events.get(phase)
                if detail is None:
                    continue
                child_iid = f"{iid}:{phase}"
                self.table.insert(iid, "end", iid=child_iid, text=title,
                                  values=(self._clock(detail), detail.get("device_name") or device,
                                          detail.get("tool", ""), "Raw verfügbar" if detail.get("raw_available") else "Kurzinfo",
                                          "", detail.get("summary", "")))
        if selected and self.table.exists(selected):
            self.table.selection_set(selected)
        if self.follow_tail.get():
            children = self.table.get_children("")
            if children:
                self.table.see(children[-1])

    def _show_selected_raw(self):
        selection = self.table.selection()
        if not selection or ":" not in selection[0]:
            messagebox.showinfo("MCP-Rohdaten", "Klappe einen Aufruf auf und wähle die Senden- oder Empfangen-Zeile aus.", parent=self)
            return
        _parent, phase = selection[0].rsplit(":", 1)
        call_id = selection[0].split(":", 2)[1]
        event = self.calls.get(call_id, {}).get("events", {}).get(phase, {})
        raw = event.get("raw")
        if raw is None:
            messagebox.showinfo("MCP-Rohdaten", "Für diesen Eintrag sind keine Raw-Daten gespeichert. Aktiviere «Raw-Daten mitschreiben» für künftige Aufrufe.", parent=self)
            return
        dialog = tk.Toplevel(self)
        dialog.title(f"MCP-Raw-Daten — {phase}")
        dialog.geometry("850x500")
        text = tk.Text(dialog, wrap="none", font=("Consolas", 10))
        text.insert("1.0", raw + ("\n\n[gekürzt]" if event.get("raw_truncated") else ""))
        scroll_y = ttk.Scrollbar(dialog, orient="vertical", command=text.yview)
        scroll_x = ttk.Scrollbar(dialog, orient="horizontal", command=text.xview)
        text.configure(yscrollcommand=scroll_y.set, xscrollcommand=scroll_x.set)
        text.grid(row=0, column=0, sticky="nsew", padx=(8, 0), pady=8)
        scroll_y.grid(row=0, column=1, sticky="ns", pady=8)
        scroll_x.grid(row=1, column=0, sticky="ew", padx=(8, 0))
        buttons = ttk.Frame(dialog)
        buttons.grid(row=2, column=0, columnspan=2, sticky="e", padx=8, pady=8)
        ttk.Button(buttons, text="Alles markieren", command=lambda: (text.tag_add("sel", "1.0", "end"), text.focus_set())).pack(side="left", padx=4)
        ttk.Button(buttons, text="Kopieren", command=lambda: self._copy_raw(text)).pack(side="left", padx=4)
        ttk.Button(buttons, text="Schließen", command=dialog.destroy).pack(side="left", padx=4)
        dialog.rowconfigure(0, weight=1)
        dialog.columnconfigure(0, weight=1)

    @staticmethod
    def _copy_raw(widget):
        try:
            value = widget.get("sel.first", "sel.last")
        except tk.TclError:
            value = widget.get("1.0", "end-1c")
        widget.clipboard_clear()
        widget.clipboard_append(value)

    def _read_new_events(self, start=0):
        if not self.log_path.exists():
            return
        with self.log_path.open("rb") as source:
            source.seek(start)
            data = source.read()
        complete = data.rfind(b"\n") + 1
        self.offset = start + complete
        for raw in data[:complete].splitlines():
            try:
                self._ingest(json.loads(raw.decode("utf-8")))
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
        self._render()

    def _load_recent(self):
        try:
            stat = self.log_path.stat() if self.log_path.exists() else None
            size = stat.st_size if stat else 0
            self.file_id = (stat.st_dev, stat.st_ino) if stat else None
            start = max(0, size - 500_000)
            if start:
                with self.log_path.open("rb") as source:
                    source.seek(start)
                    source.readline()
                    start = source.tell()
            self._read_new_events(start)
        except OSError:
            return

    def _poll(self):
        if not self.winfo_exists():
            return
        try:
            stat = self.log_path.stat() if self.log_path.exists() else None
            size = stat.st_size if stat else 0
            file_id = (stat.st_dev, stat.st_ino) if stat else None
            if file_id != self.file_id or size < self.offset:
                self.offset = 0
                self.calls.clear()
                self.file_id = file_id
            self._read_new_events(self.offset)
        except OSError:
            pass
        self.after(400, self._poll)


class ManagementToolApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Tasmota Management Tool")
        self.geometry("900x650")
        self.minsize(650, 420)
        self.rows = []
        self.pin_rows = []
        self.path = None
        self.mcp_process = None
        self._mcp_failure_reported_pid = None
        self.mcp_log_window = None
        self.device_store = DeviceConfigStore()
        self._build()

    def _build(self):
        bar = ttk.Frame(self, padding=10)
        bar.pack(fill="x")
        ttk.Button(bar, text="Backupdatei öffnen…", command=self.open_file).pack(side="left")
        ttk.Button(bar, text="Berry-Dateien öffnen…", command=self.open_berry_files).pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="Berry-Dateimanager…", command=self.open_berry_manager).pack(side="left", padx=(6, 0))
        ttk.Label(bar, text="Suchen:").pack(side="left", padx=(18, 5))
        self.query = tk.StringVar()
        self.query.trace_add("write", lambda *_: self.refresh())
        ttk.Entry(bar, textvariable=self.query, width=30).pack(side="left", fill="x", expand=True)
        mcp_bar = ttk.Frame(self, padding=(10, 0, 10, 6))
        mcp_bar.pack(fill="x")
        ttk.Label(mcp_bar, text="Tasmota MCP:").pack(side="left")
        self.mcp_status = tk.StringVar(value="gestoppt")
        ttk.Label(mcp_bar, textvariable=self.mcp_status).pack(side="left", padx=(5, 12))
        self.mcp_start_button = ttk.Button(mcp_bar, text="MCP starten", command=self.start_mcp_server)
        self.mcp_start_button.pack(side="left")
        self.mcp_stop_button = ttk.Button(mcp_bar, text="MCP stoppen", command=self.stop_mcp_server, state="disabled")
        self.mcp_stop_button.pack(side="left", padx=(5, 0))
        ttk.Button(mcp_bar, text="MCP-Aufruflog…", command=self.open_mcp_call_log).pack(side="left", padx=(5, 0))
        self.status = ttk.Label(self, text="Bitte eine Tasmota-Backupdatei auswählen.", padding=(10, 0, 10, 8))
        self.status.pack(fill="x")
        notebook = ttk.Notebook(self)
        self.notebook = notebook
        notebook.pack(fill="both", expand=True, padx=10, pady=(0, 10))

        devices_frame = DeviceConfigView(notebook, self.device_store, PROJECT_ROOT)
        notebook.add(devices_frame, text="Tasmota-Geräte")
        self.devices_frame = devices_frame

        device_frame = ttk.Frame(notebook, padding=10)
        notebook.add(device_frame, text="Gerät & Pinbelegung")
        self.device_label = ttk.Label(device_frame, text="Geräteinformationen erscheinen nach dem Öffnen eines Backups.",
                                      anchor="w", justify="left")
        self.device_label.pack(fill="x", pady=(0, 10))
        pin_frame = ttk.Frame(device_frame)
        pin_frame.pack(fill="both", expand=True)
        self.pin_tree = ttk.Treeview(pin_frame, columns=("pin", "function", "code"), show="headings")
        self.pin_tree.heading("pin", text="Pin")
        self.pin_tree.heading("function", text="Belegung")
        self.pin_tree.heading("code", text="Tasmota-Code")
        self.pin_tree.column("pin", width=130, anchor="w")
        self.pin_tree.column("function", width=420, anchor="w")
        self.pin_tree.column("code", width=120, anchor="w")
        pin_scroll = ttk.Scrollbar(pin_frame, orient="vertical", command=self.pin_tree.yview)
        self.pin_tree.configure(yscrollcommand=pin_scroll.set)
        self.pin_tree.pack(side="left", fill="both", expand=True)
        pin_scroll.pack(side="right", fill="y")

        settings_frame = ttk.Frame(notebook, padding=10)
        notebook.add(settings_frame, text="Alle Einstellungen")
        frame = ttk.Frame(settings_frame)
        frame.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(frame, columns=("key", "value"), show="headings")
        self.tree.heading("key", text="Einstellung")
        self.tree.heading("value", text="Wert")
        self.tree.column("key", width=330, anchor="w")
        self.tree.column("value", width=520, anchor="w")
        yscroll = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        xscroll = ttk.Scrollbar(frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)

        rules_frame = ttk.Frame(notebook, padding=10)
        notebook.add(rules_frame, text="Rules")
        self.rules_text = self._make_code_view(rules_frame)

        script_frame = ttk.Frame(notebook, padding=10)
        notebook.add(script_frame, text="Tasmota-Script")
        self.script_text = self._make_code_view(script_frame)

        berry_frame = ttk.Frame(notebook, padding=10)
        notebook.add(berry_frame, text="Berry-Scripte")
        self.berry_text = self._make_code_view(berry_frame)
        self._set_text(self.berry_text,
                       "Berry-Quelldateien (.be) liegen normalerweise im Dateisystem des Geräts, "
                       "nicht im .dmp-Backup. Mit «Berry-Dateien öffnen…» kannst du exportierte .be-Dateien anzeigen.\n\n"
                       "Hinweis: Tasmota Berry wird auf ESP32 unterstützt, nicht auf ESP8266.")

        restore_frame = ttk.Frame(notebook, padding=12)
        notebook.add(restore_frame, text="Backup wiederherstellen")
        ttk.Label(restore_frame, text=(
            "Ein Tasmota-.dmp-Backup lässt sich nicht direkt per USB-Flash schreiben. "
            "Dieses Tool kann es mit decode-config über HTTP auf ein gestartetes Tasmota-Gerät übertragen.\n"
            "Für die USB-Wiederherstellung zuerst ein Factory-Image flashen, Gerät starten und mit dem Netzwerk verbinden."
        ), wraplength=820, justify="left").grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 12))
        ttk.Label(restore_frame, text="Backupdatei:").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=4)
        self.restore_path = tk.StringVar()
        ttk.Entry(restore_frame, textvariable=self.restore_path).grid(row=1, column=1, sticky="ew", pady=4)
        ttk.Button(restore_frame, text="Auswählen…", command=self.choose_restore_file).grid(row=1, column=2, padx=(8, 0), pady=4)
        ttk.Label(restore_frame, text="IP / Hostname:").grid(row=2, column=0, sticky="w", padx=(0, 8), pady=4)
        self.restore_host = tk.StringVar()
        ttk.Entry(restore_frame, textvariable=self.restore_host, width=32).grid(row=2, column=1, sticky="w", pady=4)
        ttk.Label(restore_frame, text="Web-Passwort (optional):").grid(row=3, column=0, sticky="w", padx=(0, 8), pady=4)
        self.restore_password = tk.StringVar()
        ttk.Entry(restore_frame, textvariable=self.restore_password, show="*", width=32).grid(row=3, column=1, sticky="w", pady=4)
        self.restore_button = ttk.Button(restore_frame, text="Backup über HTTP wiederherstellen…", command=self.start_restore)
        self.restore_button.grid(row=4, column=1, sticky="w", pady=(10, 4))
        restore_frame.columnconfigure(1, weight=1)

        usb_frame = ttk.Frame(notebook, padding=12)
        self.usb_frame = usb_frame
        notebook.add(usb_frame, text="USB / Firmware flashen")
        ttk.Label(usb_frame, text="Serieller Port:").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=4)
        self.port_var = tk.StringVar()
        self.port_box = ttk.Combobox(usb_frame, textvariable=self.port_var, width=18)
        self.port_box.grid(row=0, column=1, sticky="w", pady=4)
        ttk.Button(usb_frame, text="Ports suchen", command=self.refresh_ports).grid(row=0, column=2, sticky="w", padx=8)
        ttk.Label(usb_frame, text="Baudrate:").grid(row=0, column=3, sticky="w", padx=(14, 8), pady=4)
        self.baud_var = tk.StringVar(value="460800")
        ttk.Entry(usb_frame, textvariable=self.baud_var, width=12).grid(row=0, column=4, sticky="w", pady=4)
        ttk.Label(usb_frame, text="Firmware-Image (.bin):").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=4)
        self.firmware_path = tk.StringVar()
        ttk.Entry(usb_frame, textvariable=self.firmware_path).grid(row=1, column=1, columnspan=3, sticky="ew", pady=4)
        ttk.Button(usb_frame, text="Auswählen…", command=self.choose_firmware).grid(row=1, column=4, sticky="w", padx=(8, 0), pady=4)
        ttk.Label(usb_frame, text="Für Tasmota ESP32: Factory-Image (factory.bin) verwenden; dieses wird ab Adresse 0x0 geschrieben.",
                  wraplength=800).grid(row=2, column=0, columnspan=5, sticky="w", pady=(4, 8))
        ttk.Label(usb_frame, text=("ESP32-ETH01 benötigt meist einen USB-zu-UART-Adapter mit 3,3-V-Logik. "
                                   "Zum Flashen das Board nach Herstelleranleitung in den Bootloader-Modus setzen."),
                  wraplength=800).grid(row=3, column=0, columnspan=5, sticky="w", pady=(0, 5))
        self.erase_before_flash = tk.BooleanVar(value=False)
        ttk.Checkbutton(usb_frame, text="Vorher gesamten Flash löschen (entfernt Einstellungen und Dateisystem)",
                        variable=self.erase_before_flash).grid(row=4, column=0, columnspan=4, sticky="w", pady=3)
        self.flash_button = ttk.Button(usb_frame, text="Firmware über USB flashen…", command=self.start_flash)
        self.flash_button.grid(row=4, column=4, sticky="e", pady=3)
        self.progress = ttk.Progressbar(usb_frame, mode="determinate", maximum=100)
        self.progress.grid(row=5, column=0, columnspan=5, sticky="ew", pady=(8, 5))
        self.progress_label = ttk.Label(usb_frame, text="Bereit")
        self.progress_label.grid(row=6, column=0, columnspan=5, sticky="w")
        log_frame = ttk.LabelFrame(usb_frame, text="Live-Log", padding=5)
        log_frame.grid(row=7, column=0, columnspan=5, sticky="nsew", pady=(7, 0))
        self.operation_log = tk.Text(log_frame, height=11, wrap="word", state="disabled", font=("Consolas", 9))
        log_scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.operation_log.yview)
        self.operation_log.configure(yscrollcommand=log_scroll.set)
        self.operation_log.pack(side="left", fill="both", expand=True)
        log_scroll.pack(side="right", fill="y")
        usb_frame.columnconfigure(1, weight=1)
        usb_frame.columnconfigure(2, weight=0)
        usb_frame.columnconfigure(3, weight=0)
        usb_frame.rowconfigure(7, weight=1)
        self.operation_queue = queue.Queue()
        self.operation_busy = False
        self.after(100, self._drain_operation_queue)
        self.refresh_ports()

        console_frame = ttk.Frame(notebook, padding=10)
        self.console_frame = console_frame
        notebook.add(console_frame, text="Serielle Konsole")
        ttk.Label(console_frame, text="COM-Port:").grid(row=0, column=0, sticky="w", padx=(0, 6))
        self.console_port_box = ttk.Combobox(console_frame, textvariable=self.port_var, width=16)
        self.console_port_box.grid(row=0, column=1, sticky="w")
        ttk.Label(console_frame, text="Baudrate:").grid(row=0, column=2, sticky="w", padx=(12, 6))
        self.console_baud_var = tk.StringVar(value="115200")
        ttk.Entry(console_frame, textvariable=self.console_baud_var, width=12).grid(row=0, column=3, sticky="w")
        self.console_connect_button = ttk.Button(console_frame, text="Verbinden", command=self.connect_console)
        self.console_connect_button.grid(row=0, column=4, padx=(12, 4))
        self.console_disconnect_button = ttk.Button(console_frame, text="Trennen", command=self.disconnect_console, state="disabled")
        self.console_disconnect_button.grid(row=0, column=5)
        ttk.Label(console_frame, text="TCP/IP Host oder IP:").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.console_host_var = tk.StringVar()
        ttk.Entry(console_frame, textvariable=self.console_host_var, width=24).grid(row=1, column=1, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Label(console_frame, text="HTTP-Port:").grid(row=1, column=3, sticky="e", padx=(8, 4), pady=(8, 0))
        self.console_http_port_var = tk.StringVar(value="80")
        ttk.Entry(console_frame, textvariable=self.console_http_port_var, width=8).grid(row=1, column=4, sticky="w", pady=(8, 0))
        ttk.Label(console_frame, text="Benutzer:").grid(row=2, column=0, sticky="w", pady=(5, 0))
        self.console_user_var = tk.StringVar(value="admin")
        ttk.Entry(console_frame, textvariable=self.console_user_var, width=14).grid(row=2, column=1, sticky="w", pady=(5, 0))
        ttk.Label(console_frame, text="Web-Passwort:").grid(row=2, column=2, sticky="e", padx=(8, 4), pady=(5, 0))
        self.console_password_var = tk.StringVar()
        ttk.Entry(console_frame, textvariable=self.console_password_var, width=16, show="*").grid(row=2, column=3, sticky="w", pady=(5, 0))
        self.console_tcp_connect_button = ttk.Button(console_frame, text="TCP verbinden", command=self.connect_tcp_console)
        self.console_tcp_connect_button.grid(row=2, column=4, columnspan=2, padx=(8, 4), pady=(5, 0))
        device_info_frame = ttk.LabelFrame(console_frame, text="Geräteidentität des aktuellen Hosts", padding=5)
        device_info_frame.grid(row=3, column=0, columnspan=6, sticky="ew", pady=(8, 5))
        device_info_toolbar = ttk.Frame(device_info_frame)
        device_info_toolbar.pack(fill="x", pady=(0, 4))
        self.device_info_button = ttk.Button(device_info_toolbar, text="Geräteinfo aktualisieren",
                                             command=self.refresh_device_info)
        self.device_info_button.pack(side="left")
        self.device_info_status = tk.StringVar(value="Noch nicht abgefragt")
        ttk.Label(device_info_toolbar, textvariable=self.device_info_status).pack(side="left", padx=8)
        device_info_columns = ("esp_chip_id", "wlan_mac", "ethernet_mac", "wlan_ip", "ethernet_ip")
        self.device_info_tree = ttk.Treeview(device_info_frame, columns=device_info_columns,
                                             show="headings", height=1)
        for column, heading, width in (
                ("esp_chip_id", "ESP Chip ID", 100),
                ("wlan_mac", "WLAN MAC", 150),
                ("ethernet_mac", "Ethernet MAC", 150),
                ("wlan_ip", "WLAN-IP", 130),
                ("ethernet_ip", "Ethernet-IP", 130)):
            self.device_info_tree.heading(column, text=heading)
            self.device_info_tree.column(column, width=width, minwidth=80, anchor="w")
        self.device_info_tree.pack(fill="x", expand=True)
        ttk.Label(console_frame, text=("Netzwerk-Konsole über Tasmota-Webserver (HTTP über TCP); Webserver muss erreichbar sein. "
                                       "Derzeit HTTP; Webserver-Port eintragen."),
                  wraplength=1000).grid(row=4, column=0, columnspan=6, sticky="w", pady=(0, 5))
        ttk.Label(console_frame, text=("Serielle Tasmota-Konsole (Standard: 115200 Baud). "
                                       "Nur mit Niederspannungsversorgung verbinden; nicht an netzbetriebenen Geräten."),
                  wraplength=1000).grid(row=5, column=0, columnspan=6, sticky="w", pady=(0, 5))
        self.console_log_view = ConsoleLogView(console_frame)
        self.console_log_view.grid(row=6, column=0, columnspan=6, sticky="nsew")
        self.console_output = self.console_log_view.text
        self.console_output.bind("<ButtonRelease-1>", self._copy_selection_after_release)
        self.console_output.bind("<Control-c>", self._copy_selection)
        self.console_output.bind("<Control-C>", self._copy_selection)
        self.console_output.bind("<Control-Insert>", self._copy_selection)
        ttk.Label(console_frame, text="Befehl:").grid(row=7, column=0, sticky="w", pady=(8, 0))
        self.console_command = tk.StringVar()
        self.console_command_entry = ttk.Entry(console_frame, textvariable=self.console_command)
        self.console_command_entry.grid(row=7, column=1, columnspan=4, sticky="ew", pady=(8, 0))
        self.console_command_entry.bind("<Return>", self.send_console_command)
        self.console_command_entry.bind("<Control-r>", self._history_reverse_search)
        self.console_command_entry.bind("<KeyPress>", self._history_search_key)
        self.console_command_entry.bind("<Up>", self._history_up)
        self.console_command_entry.bind("<Down>", self._history_down)
        self.console_command_entry.bind("<ButtonRelease-1>", self._copy_selection_after_release)
        self.console_command_entry.bind("<Control-c>", self._copy_selection)
        self.console_command_entry.bind("<Control-C>", self._copy_selection)
        self.console_command_entry.bind("<Control-Insert>", self._copy_selection)
        self.console_send_button = ttk.Button(console_frame, text="Senden", command=self.send_console_command, state="disabled")
        self.console_send_button.grid(row=7, column=5, sticky="e", padx=(6, 0), pady=(8, 0))
        self.history_status = ttk.Label(console_frame, text="Befehlsverlauf: Strg+R zum Rückwärtssuchen")
        self.history_status.grid(row=8, column=1, columnspan=5, sticky="w", pady=(3, 0))
        console_frame.columnconfigure(1, weight=1)
        console_frame.rowconfigure(6, weight=1)
        self.history_path = str(PROJECT_ROOT / "command.hist")
        self.command_history = self._load_command_history()
        self.history_search_active = False
        self.history_query = ""
        self.history_search_index = 0
        self.history_original_command = ""
        self.history_nav_index = len(self.command_history)
        self.history_draft = ""
        self.console_queue = queue.Queue()
        self.console_serial = None
        self.console_stop = None
        self.console_reader = None
        self.console_tcp_connected = False
        self.console_connection = None
        self.device_info_queue = queue.Queue()
        self.after(100, self._drain_console_queue)
        self.after(100, self._drain_device_info_queue)
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.refresh_ports()
        self.after(500, self._refresh_mcp_server_state)

    @staticmethod
    def _make_code_view(parent):
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True)
        text = tk.Text(frame, wrap="none", font=("Consolas", 10), state="disabled")
        yscroll = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        xscroll = ttk.Scrollbar(frame, orient="horizontal", command=text.xview)
        text.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        text.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        return text

    @staticmethod
    def _set_text(widget, content):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", content)
        widget.configure(state="disabled")

    def _show_scripts(self, data):
        rules = data.get("rules", []) if isinstance(data, dict) else []
        if isinstance(rules, str):
            rules = [rules]
        if isinstance(rules, list):
            sections = [f"Rule {index + 1}:\n{rule or '(leer)'}" for index, rule in enumerate(rules)]
            self._set_text(self.rules_text, "\n\n".join(sections) if sections else "Keine Rules im Backup gefunden.")
        else:
            self._set_text(self.rules_text, str(rules))

        script = data.get("script", "") if isinstance(data, dict) else ""
        self._set_text(self.script_text, str(script) if script else "Kein Tasmota-Script im Backup gefunden.")

        berry_values = []
        if isinstance(data, dict):
            for key in ("berry", "berry_script", "berry_scripts"):
                value = data.get(key)
                if value:
                    berry_values.append(f"[{key}]\n{value}")
        if berry_values:
            self._set_text(self.berry_text, "\n\n".join(map(str, berry_values)))
        else:
            self._set_text(self.berry_text,
                           "Berry-Quelldateien (.be) sind normalerweise nicht im .dmp-Backup enthalten.\n"
                           "Mit «Berry-Dateien öffnen…» kannst du exportierte .be-Dateien anzeigen.\n\n"
                           "Tasmota Berry wird auf ESP32 unterstützt, nicht auf ESP8266.")

    def open_berry_files(self):
        paths = filedialog.askopenfilenames(
            title="Berry-Quelldateien auswählen",
            filetypes=[("Berry-Quelldateien", "*.be *.berry *.txt"), ("Alle Dateien", "*.*")],
        )
        if not paths:
            return
        sections = []
        for path in paths:
            try:
                with open(path, "r", encoding="utf-8-sig", errors="replace") as handle:
                    sections.append(f"===== {os.path.basename(path)} =====\n{handle.read()}")
                logging.info("Berry-Quelldatei geladen: %s", path)
            except OSError:
                logging.exception("Berry-Quelldatei konnte nicht gelesen werden: %s", path)
                sections.append(f"===== {os.path.basename(path)} =====\nDatei konnte nicht gelesen werden.")
        self._set_text(self.berry_text, "\n\n".join(sections))

    def open_berry_manager(self):
        from .berry_manager import BerryManagerWindow

        BerryManagerWindow(self)

    def choose_firmware(self):
        path = filedialog.askopenfilename(
            title="ESP Factory-Image auswählen",
            filetypes=[("Firmware-Binärdatei", "*.bin"), ("Alle Dateien", "*.*")],
        )
        if path:
            self.firmware_path.set(path)

    def choose_restore_file(self):
        path = filedialog.askopenfilename(
            title="Tasmota-Konfigurationsbackup auswählen",
            filetypes=[("Tasmota-Backups", "*.dmp *.json"), ("Alle Dateien", "*.*")],
        )
        if path:
            self.restore_path.set(path)

    def refresh_ports(self):
        try:
            from serial.tools import list_ports
            ports = [port.device for port in list_ports.comports()]
            self.port_box.configure(values=ports)
            if hasattr(self, "console_port_box"):
                self.console_port_box.configure(values=ports)
            if ports and self.port_var.get() not in ports:
                self.port_var.set(ports[0])
            if not ports:
                self.progress_label.config(text="Kein COM-Port erkannt; Port kann manuell eingegeben werden.")
        except ImportError:
            self.progress_label.config(text="Porterkennung nicht verfügbar; COM-Port kann manuell eingegeben werden.")

    def connect_console(self):
        if self.operation_busy:
            messagebox.showinfo("Flashvorgang läuft", "Während des Flashens ist der COM-Port belegt.")
            return
        if self.console_tcp_connected:
            self.disconnect_console()
        port = self.port_var.get().strip()
        if not port:
            messagebox.showerror("COM-Port fehlt", "Bitte einen COM-Port auswählen oder eingeben.")
            return
        try:
            baud = int(self.console_baud_var.get().strip())
            import serial
        except (ValueError, ImportError) as exc:
            messagebox.showerror("Serielle Verbindung nicht verfügbar",
                                 "Bitte pyserial installieren (z. B. py -3.13 -m pip install pyserial).\n\n" + str(exc))
            return
        try:
            self.console_serial = serial.Serial(port=port, baudrate=baud, timeout=0.2, write_timeout=2)
            self.console_serial.dtr = False
            self.console_serial.rts = False
        except Exception as exc:
            self.console_serial = None
            messagebox.showerror("COM-Port konnte nicht geöffnet werden", str(exc))
            return
        self.console_stop = threading.Event()
        self.console_connect_button.configure(state="disabled")
        self.console_disconnect_button.configure(state="normal")
        self.console_send_button.configure(state="normal")
        self._append_console(f"\n--- Verbunden: {port}, {baud} Baud ---\n")
        self.console_reader = threading.Thread(target=self._read_console,
                                               args=(self.console_stop, self.console_serial), daemon=True)
        self.console_reader.start()

    def _network_console_settings(self):
        host = self.console_host_var.get().strip()
        port = int(self.console_http_port_var.get().strip())
        if not host:
            raise ValueError("Bitte eine IP-Adresse oder einen DNS-Namen eingeben.")
        if not 1 <= port <= 65535:
            raise ValueError("Der HTTP-Port muss zwischen 1 und 65535 liegen.")
        return host, port, self.console_user_var.get().strip(), self.console_password_var.get()

    def refresh_device_info(self):
        try:
            connection = self._network_console_settings()
        except ValueError as exc:
            messagebox.showerror("Geräteinfo", str(exc), parent=self)
            return
        for item in self.device_info_tree.get_children():
            self.device_info_tree.delete(item)
        self.device_info_status.set(f"Frage {connection[0]} ab …")
        self.device_info_button.configure(state="disabled")
        threading.Thread(target=self._fetch_device_info, args=(connection,), daemon=True).start()

    def _fetch_device_info(self, connection):
        try:
            url, referer = self._network_console_url({"cmnd": "Status 0"}, "cm", connection)
            request = urllib.request.Request(url, headers={"Referer": referer})
            with urllib.request.urlopen(request, timeout=8) as response:
                payload = json.loads(response.read().decode("utf-8", errors="replace"))
            details = device_network_details(payload)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            self.device_info_queue.put(("error", str(exc)))
        else:
            self.device_info_queue.put(("success", details))

    def _drain_device_info_queue(self):
        try:
            while True:
                kind, payload = self.device_info_queue.get_nowait()
                self.device_info_button.configure(state="normal")
                if kind == "error":
                    logging.error("Geräteinfo konnte nicht geladen werden: %s", payload)
                    self.device_info_status.set(f"Fehler: {payload}")
                else:
                    self.device_info_tree.insert(
                        "", "end", iid=payload["esp_chip_id"],
                        values=tuple(payload[column] for column in
                                     ("esp_chip_id", "wlan_mac", "ethernet_mac", "wlan_ip", "ethernet_ip")))
                    self.device_info_status.set(f"Chip-ID {payload['esp_chip_id']} — abgefragt")
        except queue.Empty:
            pass
        self.after(100, self._drain_device_info_queue)

    @staticmethod
    def _network_console_url(args, endpoint, connection):
        host, port, username, password = connection
        referer_host = host.strip("[]")
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"  # IPv6 literals need brackets in an HTTP URL.
        query = dict(args)
        if password:
            query["user"] = username
            query["password"] = password
        url = f"http://{host}:{port}/{endpoint}?{urllib.parse.urlencode(query)}"
        # Tasmota's HTTP API checks the Referer by default. Its check expects
        # the device host directly followed by '/', so omit the port here.
        referer = f"http://{referer_host}/"
        return url, referer

    def connect_tcp_console(self):
        if self.operation_busy:
            messagebox.showinfo("Flashvorgang läuft", "Während des Flashens ist der COM-Port belegt.")
            return
        try:
            connection = self._network_console_settings()
        except ValueError as exc:
            messagebox.showerror("TCP-Verbindung", str(exc))
            return
        self.disconnect_console()
        self.console_stop = threading.Event()
        self.console_connection = connection
        self.console_tcp_connected = True
        self.console_connect_button.configure(state="disabled")
        self.console_tcp_connect_button.configure(state="disabled")
        self.console_disconnect_button.configure(state="normal")
        self.console_send_button.configure(state="normal")
        self._append_console(f"\n--- Verbinde mit Tasmota-Webkonsole: {self.console_host_var.get().strip()}:{self.console_http_port_var.get().strip()} ---\n")
        self.console_reader = threading.Thread(target=self._poll_tcp_console,
                                               args=(self.console_stop, connection), daemon=True)
        self.console_reader.start()

    def _poll_tcp_console(self, stop, connection):
        index = 0
        retry_delay = 1
        reconnecting = False
        while not stop.is_set():
            try:
                url, referer = self._network_console_url({"c2": str(index)}, "cs", connection)
                request = urllib.request.Request(url, headers={"Referer": referer})
                with urllib.request.urlopen(request, timeout=5) as response:
                    body = response.read().decode("utf-8", errors="replace")
                fields = body.split("}1")
                if len(fields) >= 3:
                    try:
                        index = int(fields[0])
                    except ValueError:
                        pass
                    if reconnecting:
                        self.console_queue.put((stop, "data", "\n--- Verbindung wiederhergestellt ---\n"))
                    reconnecting = False
                    retry_delay = 1
                    lines = "\n".join(part for part in fields[2:] if part.strip())
                    if lines:
                        self.console_queue.put((stop, "data", lines + "\n"))
                elif body.strip():
                    self.console_queue.put((stop, "error", f"Unerwartete Antwort vom Gerät: {body[:300]}"))
                    break
            except urllib.error.HTTPError as exc:
                if not stop.is_set():
                    self.console_queue.put((stop, "error", str(exc)))
                break
            except (urllib.error.URLError, OSError) as exc:
                if stop.is_set():
                    break
                self.console_queue.put((stop, "data",
                                        f"\nVerbindung unterbrochen: {exc}. Neuer Versuch in {retry_delay} s.\n"))
                reconnecting = True
                if stop.wait(retry_delay):
                    break
                retry_delay = min(retry_delay * 2, 15)
                continue
            except Exception as exc:
                if not stop.is_set():
                    self.console_queue.put((stop, "error", str(exc)))
                break
            stop.wait(1.5)
        self.console_queue.put((stop, "closed", None))

    def _send_tcp_console_command(self, command, stop, connection):
        try:
            url, referer = self._network_console_url({"cmnd": command}, "cm", connection)
            request = urllib.request.Request(url, headers={"Referer": referer})
            with urllib.request.urlopen(request, timeout=8) as response:
                body = response.read().decode("utf-8", errors="replace")
            self.console_queue.put((stop, "data", f"HTTP-Antwort: {body.strip()}\n"))
        except Exception as exc:
            self.console_queue.put((stop, "data", f"\nBefehl fehlgeschlagen: {exc}\n"))

    def _read_console(self, stop, serial_port):
        while not stop.is_set():
            try:
                chunk = serial_port.read(256)
                if chunk:
                    self.console_queue.put((stop, "data", chunk.decode("utf-8", errors="replace")))
            except Exception as exc:
                if not stop.is_set():
                    self.console_queue.put((stop, "error", str(exc)))
                break
        self.console_queue.put((stop, "closed", None))

    def send_console_command(self, _event=None):
        if self.history_search_active:
            self.history_search_active = False
            self.history_status.config(text="Treffer übernommen. Erneut Enter drücken, um den Befehl zu senden.")
            return "break"
        if self.console_tcp_connected:
            command = self.console_command.get().strip()
            if not command:
                return "break"
            self._remember_command(command)
            self.history_nav_index = len(self.command_history)
            self.history_draft = ""
            self._append_console(f"\n> {command}\n")
            self.console_command.set("")
            threading.Thread(target=self._send_tcp_console_command,
                             args=(command, self.console_stop, self.console_connection), daemon=True).start()
            return "break"
        if not self.console_serial or not self.console_serial.is_open:
            return "break"
        command = self.console_command.get().strip()
        if not command:
            return "break"
        try:
            self.console_serial.write((command + "\r\n").encode("utf-8"))
            self.console_serial.flush()
            self._remember_command(command)
            self.history_nav_index = len(self.command_history)
            self.history_draft = ""
            self._append_console(f"\n> {command}\n")
            self.console_command.set("")
        except Exception as exc:
            self._append_console(f"\nSenden fehlgeschlagen: {exc}\n")
        return "break"

    def _load_command_history(self):
        try:
            with open(self.history_path, "r", encoding="utf-8") as handle:
                return [line.rstrip("\r\n") for line in handle if line.rstrip("\r\n")]
        except FileNotFoundError:
            return []
        except OSError:
            logging.exception("Befehlsverlauf konnte nicht geladen werden: %s", self.history_path)
            return []

    def _remember_command(self, command):
        if self.command_history and self.command_history[-1] == command:
            return
        self.command_history.append(command)
        # Keep the history file bounded while retaining the latest 5000 commands.
        self.command_history = self.command_history[-5000:]
        try:
            with open(self.history_path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write("\n".join(self.command_history) + "\n")
            self.history_status.config(text=f"Verlauf gespeichert: {len(self.command_history)} Befehle — Strg+R sucht rückwärts")
        except OSError:
            logging.exception("Befehlsverlauf konnte nicht gespeichert werden: %s", self.history_path)
            self.history_status.config(text="Verlauf konnte nicht in command.hist gespeichert werden.")

    def _history_up(self, _event=None):
        if self.history_search_active or not self.command_history:
            return "break"
        if self.history_nav_index >= len(self.command_history):
            self.history_draft = self.console_command.get()
            self.history_nav_index = len(self.command_history)
        if self.history_nav_index > 0:
            self.history_nav_index -= 1
            self._set_history_command(self.command_history[self.history_nav_index])
        return "break"

    def _history_down(self, _event=None):
        if self.history_search_active or not self.command_history:
            return "break"
        if self.history_nav_index < len(self.command_history) - 1:
            self.history_nav_index += 1
            self._set_history_command(self.command_history[self.history_nav_index])
        elif self.history_nav_index == len(self.command_history) - 1:
            self.history_nav_index = len(self.command_history)
            self._set_history_command(self.history_draft)
        return "break"

    def _set_history_command(self, command):
        self.console_command.set(command)
        self.console_command_entry.icursor("end")
        self.history_status.config(text="Pfeil hoch/runter: Befehlsverlauf")

    def _copy_selection_after_release(self, _event=None):
        widget = _event.widget if _event is not None else self.focus_get()
        self.after_idle(lambda: self._copy_selection_from_widget(widget))
        return None

    def _copy_selection(self, event=None):
        widget = event.widget if event is not None else self.focus_get()
        return self._copy_selection_from_widget(widget)

    def _copy_selection_from_widget(self, widget):
        if widget is None:
            return "break"
        try:
            if isinstance(widget, tk.Text):
                selected = widget.get("sel.first", "sel.last")
            else:
                selected = widget.selection_get()
            if selected:
                self.clipboard_clear()
                self.clipboard_append(selected)
                self.update_idletasks()
        except tk.TclError:
            pass
        return "break"

    def _history_reverse_search(self, _event=None):
        if not self.history_search_active:
            self.history_search_active = True
            self.history_original_command = self.console_command.get()
            self.history_query = self.history_original_command
            self.history_search_index = len(self.command_history)
            self._find_history_match(older=False)
        else:
            self._find_history_match(older=True)
        return "break"

    def _history_search_key(self, event):
        if not self.history_search_active:
            return None
        if event.keysym in ("Return", "Escape"):
            if event.keysym == "Escape":
                self.console_command.set(self.history_original_command)
            self.history_search_active = False
            self.history_status.config(text="Befehlsverlauf: Strg+R zum Rückwärtssuchen")
            return "break"
        if event.keysym == "BackSpace":
            self.history_query = self.history_query[:-1]
            self.history_search_index = len(self.command_history)
            self._find_history_match(older=False)
            return "break"
        if event.char and event.char.isprintable() and not (event.state & 0x4):
            self.history_query += event.char
            self.history_search_index = len(self.command_history)
            self._find_history_match(older=False)
            return "break"
        return "break"

    def _find_history_match(self, older=False):
        query = self.history_query.casefold()
        start = self.history_search_index - 1 if older else len(self.command_history) - 1
        for index in range(start, -1, -1):
            command = self.command_history[index]
            if query in command.casefold():
                self.history_search_index = index
                self.console_command.set(command)
                self.console_command_entry.icursor("end")
                self.history_status.config(text=f"Rückwärtssuche «{self.history_query}» — Enter übernimmt, Strg+R älter, Esc abbruch")
                return
        self.history_status.config(text=f"Kein Verlaufstreffer für «{self.history_query}»")

    def disconnect_console(self):
        if self.console_stop:
            self.console_stop.set()
        self.console_stop = None
        if self.console_serial:
            try:
                self.console_serial.close()
            except Exception:
                pass
        self.console_serial = None
        self.console_tcp_connected = False
        self.console_connection = None
        self.console_connect_button.configure(state="normal")
        self.console_tcp_connect_button.configure(state="normal")
        self.console_disconnect_button.configure(state="disabled")
        self.console_send_button.configure(state="disabled")

    def _append_console(self, text):
        self.console_log_view.append(text)

    def _drain_console_queue(self):
        try:
            while True:
                session, kind, payload = self.console_queue.get_nowait()
                if session is not self.console_stop:
                    continue
                if kind == "data":
                    self._append_console(payload)
                elif kind == "error":
                    self._append_console(f"\nVerbindungsfehler: {payload}\n")
                    self.disconnect_console()
                elif kind == "closed":
                    self.disconnect_console()
        except queue.Empty:
            pass
        self.after(100, self._drain_console_queue)

    def start_mcp_server(self):
        if self.mcp_process and self.mcp_process.poll() is None:
            self.mcp_status.set(f"läuft auf {MCP_SERVER_URL}")
            return
        env = os.environ.copy()
        env.update({
            "TASMOTA_MCP_CONFIG": str(self.device_store.path),
            "TASMOTA_MCP_LOG": str(MCP_CALL_LOG_PATH),
        })
        venv_python = PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"
        python_exe = str(venv_python if venv_python.is_file() else Path(sys.executable))
        command = [python_exe, "-m", "tasmota_management_tool.tasmota_mcp", "--transport", "streamable-http",
                   "--host", "127.0.0.1", "--port", "8765"]
        try:
            MCP_SERVER_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            with MCP_SERVER_LOG_PATH.open("a", encoding="utf-8") as output:
                self.mcp_process = subprocess.Popen(
                    command, cwd=str(PROJECT_ROOT), env=env,
                    stdout=output, stderr=output,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            self.mcp_status.set("starte…")
            logging.info("Tasmota Multi-Device MCP gestartet, PID=%s, Konfiguration=%s",
                         self.mcp_process.pid, self.device_store.path)
            self.after(500, self._refresh_mcp_server_state)
        except OSError as exc:
            self.mcp_process = None
            logging.exception("Tasmota Berry MCP konnte nicht gestartet werden")
            messagebox.showerror("MCP-Serverstart fehlgeschlagen", str(exc), parent=self)

    def stop_mcp_server(self, silent=False):
        process = self.mcp_process
        if process and process.poll() is None:
            try:
                process.terminate()
                logging.info("Tasmota Berry MCP beendet, PID=%s", process.pid)
                self.mcp_status.set("stoppt…")
            except OSError as exc:
                logging.exception("Tasmota Berry MCP konnte nicht beendet werden")
                if not silent:
                    messagebox.showerror("MCP-Serverstopp fehlgeschlagen", str(exc), parent=self)
        elif not silent:
            self.mcp_status.set("gestoppt")

    def _refresh_mcp_server_state(self):
        if not self.winfo_exists():
            return
        process = self.mcp_process
        if process and process.poll() is None:
            self.mcp_status.set(f"läuft auf {MCP_SERVER_URL}")
            self.mcp_start_button.configure(state="disabled")
            self.mcp_stop_button.configure(state="normal")
        else:
            if process:
                self.mcp_status.set(f"beendet (Code {process.returncode})")
                if process.returncode and self._mcp_failure_reported_pid != process.pid:
                    self._mcp_failure_reported_pid = process.pid
                    try:
                        with MCP_SERVER_LOG_PATH.open("r", encoding="utf-8", errors="replace") as log_file:
                            details = "".join(log_file.readlines()[-18:]).strip()
                    except OSError as exc:
                        details = f"Server-Log konnte nicht gelesen werden: {exc}"
                    install_command = f'"{sys.executable}" -m pip install -e "[mcp]"'
                    messagebox.showerror(
                        "MCP-Server wurde beendet",
                        f"Der MCP-Server ist mit Code {process.returncode} beendet worden.\n\n"
                        f"Log: {MCP_SERVER_LOG_PATH}\n\n"
                        f"Falls das MCP-Paket fehlt, installiere es im Projektordner mit:\n{install_command}\n\n"
                        f"Letzte Logzeilen:\n{details or '(keine Logausgabe)'}",
                        parent=self,
                    )
            else:
                self.mcp_status.set("gestoppt")
            self.mcp_start_button.configure(state="normal")
            self.mcp_stop_button.configure(state="disabled")
        self.after(1000, self._refresh_mcp_server_state)

    def open_mcp_call_log(self):
        if self.mcp_log_window and self.mcp_log_window.winfo_exists():
            self.mcp_log_window.lift()
            return
        self.mcp_log_window = MCPCallLogWindow(self)

    def on_close(self):
        self.stop_mcp_server(silent=True)
        self.disconnect_console()
        self.destroy()

    def _find_esptool(self):
        configured = os.environ.get("ESPTOOL")
        candidates = [configured, shutil.which("esptool"), shutil.which("esptool.exe"), shutil.which("esptool.py")]
        for folder in glob.glob(os.path.join(os.environ.get("APPDATA", ""), "Python", "Python*", "Scripts")):
            candidates.extend(os.path.join(folder, name) for name in ("esptool.exe", "esptool.py"))
        for candidate in candidates:
            if candidate and os.path.isfile(candidate):
                if candidate.lower().endswith(".py"):
                    return [sys.executable, candidate]
                return [candidate]
        if importlib.util.find_spec("esptool") is not None:
            return [sys.executable, "-m", "esptool"]
        # This environment commonly has decode-config installed for Python 3.13
        # while the GUI may be launched by another Python version.
        launcher = shutil.which("py")
        if launcher:
            for version in sorted(glob.glob(os.path.join(os.environ.get("APPDATA", ""), "Python", "Python*")), reverse=True):
                match = re.fullmatch(r"Python(\d)(\d+)", os.path.basename(version))
                if match:
                    prefix = [launcher, f"-{match.group(1)}.{match.group(2)}", "-m", "esptool"]
                    try:
                        result = subprocess.run(prefix + ["version"], capture_output=True, text=True,
                                                timeout=8, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                        if result.returncode == 0:
                            return prefix
                    except (OSError, subprocess.TimeoutExpired):
                        pass
        return None

    def _decoder_base(self):
        configured = os.environ.get("DECODE_CONFIG")
        candidates = []
        if configured:
            candidates.append((configured, [sys.executable] if configured.lower().endswith(".py") else []))
        for found in (shutil.which("decode-config"), shutil.which("decode-config.py")):
            if found:
                candidates.append((found, [sys.executable] if found.lower().endswith(".py") else []))
        roaming_python = os.path.join(os.environ.get("APPDATA", ""), "Python")
        locations = [(sysconfig.get_path("scripts", "nt_user"), [sys.executable]),
                     (os.path.join(site.getuserbase(), "Scripts"), [sys.executable])]
        for folder in glob.glob(os.path.join(roaming_python, "Python*", "Scripts")):
            match = re.fullmatch(r"Python(\d)(\d+)", os.path.basename(os.path.dirname(folder)))
            prefix = ["py", f"-{match.group(1)}.{match.group(2)}"] if match else [sys.executable]
            locations.append((folder, prefix))
        for folder, prefix in locations:
            if folder:
                for name in ("decode-config.exe", "decode-config", "decode-config.py"):
                    item = os.path.join(folder, name)
                    candidates.append((item, prefix if name.endswith(".py") else []))
        selected = next(((path, prefix) for path, prefix in candidates if path and os.path.isfile(path)), None)
        if not selected:
            return None
        path, prefix = selected
        return prefix + [path] if path.lower().endswith(".py") else [path]

    def start_flash(self):
        firmware = self.firmware_path.get().strip()
        port = self.port_var.get().strip()
        try:
            baud = int(self.baud_var.get().strip())
        except ValueError:
            messagebox.showerror("Ungültige Baudrate", "Bitte eine Zahl für die Baudrate eingeben.")
            return
        if not firmware or not os.path.isfile(firmware):
            messagebox.showerror("Firmware fehlt", "Bitte ein vorhandenes Factory-Image (.bin) auswählen.")
            return
        if not port:
            messagebox.showerror("COM-Port fehlt", "Bitte den seriellen COM-Port auswählen oder eingeben.")
            return
        if self.operation_busy:
            return
        if self.console_serial and self.console_serial.is_open:
            messagebox.showerror("Serielle Konsole ist verbunden", "Bitte zuerst die serielle Konsole trennen.")
            return
        erase = self.erase_before_flash.get()
        warning = (f"Das Image wird über {port} ab Adresse 0x0 geschrieben:\n\n{firmware}\n\n"
                   "Während des Flashens darf die Stromversorgung nicht getrennt werden.")
        if erase:
            warning += "\n\nDer gesamte Flash wird vorher gelöscht; vorhandene Konfigurationen und Dateien gehen verloren."
        if not messagebox.askyesno("Firmware flashen?", warning):
            return
        base = self._find_esptool()
        if not base:
            messagebox.showerror("esptool fehlt",
                                 "Installiere esptool in Python 3.13 mit:\n\npy -3.13 -m pip install esptool\n\n"
                                 "Danach das Programm neu starten.")
            return
        command = base + ["--port", port, "--baud", str(baud)]
        if erase:
            self._start_operation([command + ["erase-flash"], command + ["write-flash", "0x0", firmware]],
                                  "Firmware flashen")
            return
        command += ["write-flash", "0x0", firmware]
        self._start_operation(command, "Firmware flashen")

    def start_restore(self):
        backup = self.restore_path.get().strip()
        host = self.restore_host.get().strip()
        if not backup or not os.path.isfile(backup):
            messagebox.showerror("Backup fehlt", "Bitte ein vorhandenes .dmp- oder .json-Backup auswählen.")
            return
        if not host:
            messagebox.showerror("Gerät fehlt", "Bitte IP-Adresse oder Hostname des Tasmota-Geräts eingeben.")
            return
        if self.operation_busy:
            return
        if not messagebox.askyesno("Konfiguration wiederherstellen?",
                                  f"Das Backup wird über HTTP an {host} übertragen.\n"
                                  "Die Geräteeinstellungen werden dadurch ersetzt."):
            return
        base = self._decoder_base()
        if not base:
            messagebox.showerror("decode-config fehlt",
                                 "Für die Wiederherstellung über HTTP wird decode-config benötigt.\n"
                                 "Installiere es mit: py -3.13 -m pip install decode-config")
            return
        source = host if "://" in host else "http://" + host
        command = base + ["--source", source]
        password = self.restore_password.get()
        if password:
            command += ["--password", password]
        command += ["--restore-file", backup]
        self._start_operation(command, "Tasmota-Konfiguration wiederherstellen", redact_command=True)

    def _start_operation(self, command, description, redact_command=False):
        if self.operation_busy:
            return
        self.operation_busy = True
        self.operation_description = description
        self.flash_button.configure(state="disabled")
        self.restore_button.configure(state="disabled")
        self.progress.configure(mode="indeterminate", maximum=100, value=0)
        self.progress.start(12)
        self.progress_label.config(text=description + " läuft…")
        self._append_operation_log("\n=== " + description + " — " + time.strftime("%H:%M:%S") + " ===\n")
        self.notebook.select(self.usb_frame)
        commands = command if command and isinstance(command[0], list) else [command]
        for item in commands:
            if redact_command:
                safe_command = []
                hide_next = False
                for part in item:
                    if hide_next:
                        safe_command.append("********")
                        hide_next = False
                    elif part == "--password":
                        safe_command.append(part)
                        hide_next = True
                    else:
                        safe_command.append(part)
                self._append_operation_log("Befehl: " + subprocess.list2cmdline(safe_command) + "\n")
            else:
                self._append_operation_log("Befehl: " + subprocess.list2cmdline(item) + "\n")

        def worker():
            code = 0
            for item in commands:
                try:
                    process = subprocess.Popen(item, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                               text=True, encoding="utf-8", errors="replace", bufsize=1,
                                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    pending = ""
                    while True:
                        char = process.stdout.read(1)
                        if not char:
                            break
                        if char in ("\r", "\n"):
                            if pending:
                                self.operation_queue.put(("line", pending))
                                pending = ""
                        else:
                            pending += char
                    if pending:
                        self.operation_queue.put(("line", pending))
                    code = process.wait()
                except OSError as exc:
                    self.operation_queue.put(("line", f"Prozessstart fehlgeschlagen: {exc}"))
                    code = 127
                if code:
                    break
            self.operation_queue.put(("done", code, description))

        threading.Thread(target=worker, daemon=True).start()

    def _append_operation_log(self, text):
        self.operation_log.configure(state="normal")
        self.operation_log.insert("end", text)
        self.operation_log.see("end")
        self.operation_log.configure(state="disabled")

    def _drain_operation_queue(self):
        try:
            while True:
                event = self.operation_queue.get_nowait()
                if event[0] == "line":
                    line = event[1]
                    self._append_operation_log(line + "\n")
                    match = re.search(r"(\d{1,3}(?:[.,]\d+)?)\s*%", line)
                    if match:
                        percent = min(100.0, float(match.group(1).replace(",", ".")))
                        self.progress.stop()
                        self.progress.configure(mode="determinate", value=percent)
                        self.progress_label.config(text=f"{self.operation_description}: {percent:.1f}%")
                    logging.info("Flash/Restore: %s", line)
                elif event[0] == "done":
                    _, code, description = event
                    self.progress.stop()
                    self.operation_busy = False
                    self.flash_button.configure(state="normal")
                    self.restore_button.configure(state="normal")
                    if code == 0:
                        self.progress.configure(mode="determinate", value=100)
                        self.progress_label.config(text=description + " erfolgreich abgeschlossen.")
                        self._append_operation_log("=== Erfolgreich abgeschlossen ===\n")
                    else:
                        self.progress.configure(mode="determinate", value=0)
                        self.progress_label.config(text=f"{description} fehlgeschlagen (Code {code}); Details im Live-Log.")
                        self._append_operation_log(f"=== Fehlgeschlagen (Exit-Code {code}) ===\n")
        except queue.Empty:
            pass
        self.after(100, self._drain_operation_queue)

    def open_file(self):
        path = filedialog.askopenfilename(
            title="Tasmota-Backup auswählen",
            filetypes=[("Tasmota-Backups", "*.dmp *.json *.bin"), ("Alle Dateien", "*.*")],
        )
        if not path:
            return
        try:
            logging.info("Öffne Backup: %s", path)
            if path.lower().endswith(".json"):
                with open(path, "r", encoding="utf-8-sig") as handle:
                    data = json.load(handle)
            else:
                data = self.decode_binary(path)
            if not isinstance(data, (dict, list)):
                raise ValueError("Die Datei enthält kein JSON-Objekt bzw. keine JSON-Liste.")
            self.path = path
            if path.lower().endswith((".dmp", ".json")):
                self.restore_path.set(path)
            self.rows = flatten(data)
            device_text, self.pin_rows = device_details(data)
            self.device_label.config(text=device_text)
            self._show_scripts(data)
            self.query.set("")
            self.refresh()
            self.status.config(text=f"{os.path.basename(path)} — {len(self.rows)} Einträge")
            logging.info("Backup erfolgreich gelesen: %s Einträge", len(self.rows))
        except Exception as exc:
            logging.exception("Backup konnte nicht gelesen werden: %s", path)
            messagebox.showerror("Backup konnte nicht gelesen werden", str(exc))

    def decode_binary(self, path):
        # decode-config supports offline .dmp/.bin files and emits JSON to stdout.
        configured = os.environ.get("DECODE_CONFIG")
        candidates = []
        if configured:
            candidates.append((configured, [sys.executable] if configured.lower().endswith(".py") else []))
        for found in (shutil.which("decode-config"), shutil.which("decode-config.py")):
            if found:
                candidates.append((found, [sys.executable] if found.lower().endswith(".py") else []))
        # `pip install --user decode-config` installs the command in the user
        # Scripts directory, which is not always included in PATH on Windows.
        user_scripts = sysconfig.get_path("scripts", "nt_user")
        user_scripts_legacy = os.path.join(site.getuserbase(), "Scripts")
        script_locations = [(user_scripts, [sys.executable]), (user_scripts_legacy, [sys.executable])]
        # pip --user may have installed decode-config for another Python version
        # (for example Python 3.13) while the .py file was launched with 3.8.
        roaming_python = os.path.join(os.environ.get("APPDATA", ""), "Python")
        for scripts_dir in glob.glob(os.path.join(roaming_python, "Python*", "Scripts")):
            folder = os.path.basename(os.path.dirname(scripts_dir))
            match = re.fullmatch(r"Python(\d)(\d+)", folder)
            prefix = ["py", f"-{match.group(1)}.{match.group(2)}"] if match else [sys.executable]
            script_locations.append((scripts_dir, prefix))

        for scripts_dir, python_prefix in script_locations:
            if scripts_dir:
                for name in ("decode-config.exe", "decode-config", "decode-config.py"):
                    item = os.path.join(scripts_dir, name)
                    candidates.append((item, python_prefix if name.endswith(".py") else []))
        selected = next(((item, prefix) for item, prefix in candidates if item and os.path.isfile(item)), None)
        logging.info("decode-config Suche: Python=%s, user_scripts=%s, roaming_python=%s, Kandidaten=%r, gefunden=%r",
                     sys.executable, user_scripts, roaming_python, candidates, selected)
        if not selected:
            raise RuntimeError(
                "Für .dmp/.bin wird das kostenlose Tool decode-config benötigt.\n\n"
                "Das installierte Skript wurde nicht gefunden. Erwarteter pip-Pfad:\n"
                f"{os.path.join(roaming_python, 'Python313', 'Scripts', 'decode-config.py')}\n\n"
                f"Programmordner: {PROJECT_ROOT}\n"
                f"Python: {sys.executable}\n\n"
                "Schließe das Programm und starte es mit «py -m tasmota_management_tool» erneut."
            )
        decoder, python_prefix = selected
        if decoder.lower().endswith(".py"):
            command = python_prefix + [decoder]
        else:
            command = [decoder]
        command += ["--source", path, "--output-format", "json"]
        logging.info("Starte Decoder: %r", command)
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
        logging.info("Decoder beendet: code=%s; stdout=%s Zeichen; stderr=%s Zeichen",
                     result.returncode, len(result.stdout), len(result.stderr))
        if result.returncode:
            logging.error("Decoder-Fehlerausgabe: %s", result.stderr or result.stdout)
            raise RuntimeError((result.stderr or result.stdout or "decode-config ist fehlgeschlagen.").strip())
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise RuntimeError("decode-config hat keine lesbare JSON-Ausgabe geliefert.\n" + result.stdout[:1200]) from exc

    def refresh(self):
        self.tree.delete(*self.tree.get_children())
        self.pin_tree.delete(*self.pin_tree.get_children())
        needle = self.query.get().casefold().strip()
        shown = 0
        for key, value in self.rows:
            if needle and needle not in key.casefold() and needle not in value.casefold():
                continue
            self.tree.insert("", "end", values=(key, value))
            shown += 1
        for pin, function, code in self.pin_rows:
            if needle and all(needle not in str(value).casefold() for value in (pin, function, code)):
                continue
            self.pin_tree.insert("", "end", values=(pin, function, code))
        if self.path:
            self.status.config(text=f"{os.path.basename(self.path)} — {shown} von {len(self.rows)} Einträgen")


if __name__ == "__main__":
    log_path = configure_logging()
    logging.info("Logdatei: %s", log_path)
    ManagementToolApp().mainloop()
