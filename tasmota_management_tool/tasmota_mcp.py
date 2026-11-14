"""Local MCP bridge for inspecting and testing Berry files on one Tasmota device."""

import base64
import argparse
import http.client
import json
import mimetypes
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from threading import Lock

from mcp.server import MCPServer


MAX_FILENAME = 31
MAX_UPLOAD_BYTES = 256 * 1024
SAFE_FILENAME = re.compile(r"^[A-Za-z0-9_.-]{1,31}$")
CALL_LOG_PATH = Path(os.environ.get(
    "TASMOTA_MCP_LOG",
    str(Path(__file__).resolve().parent.parent / "logs" / "tasmota_mcp_calls.jsonl"),
))
CALL_LOG_LOCK = Lock()


def _write_call_event(event):
    """Append one MCP activity event for the manager GUI."""
    CALL_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
    with CALL_LOG_LOCK:
        if CALL_LOG_PATH.exists() and CALL_LOG_PATH.stat().st_size > 2 * 1024 * 1024:
            rotated = CALL_LOG_PATH.with_suffix(CALL_LOG_PATH.suffix + ".1")
            if rotated.exists():
                rotated.unlink()
            CALL_LOG_PATH.replace(rotated)
        with CALL_LOG_PATH.open("a", encoding="utf-8", newline="\n") as log_file:
            log_file.write(line)


def _redact_log_value(value):
    if isinstance(value, dict):
        return {
            key: "[redacted]" if any(part in key.lower() for part in ("password", "passwd", "secret", "token"))
            else _redact_log_value(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact_log_value(item) for item in value]
    if isinstance(value, str):
        if client.password:
            value = value.replace(client.password, "[redacted]")
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, TypeError):
            return value
        if isinstance(parsed, (dict, list)):
            return json.dumps(_redact_log_value(parsed), ensure_ascii=False)
    return value


async def _log_mcp_request(ctx, call_next):
    call_id = str(time.time_ns())
    started = time.monotonic()
    request = {"method": ctx.method, "params": dict(ctx.params or {})}
    if ctx.request_id is not None:
        request["id"] = ctx.request_id
    _write_call_event({"time": datetime.now().astimezone().isoformat(timespec="milliseconds"),
                       "call_id": call_id, "phase": "request",
                       "request": _redact_log_value(request)})
    try:
        result = await call_next(ctx)
    except Exception as exc:
        _write_call_event({"time": datetime.now().astimezone().isoformat(timespec="milliseconds"),
                           "call_id": call_id, "phase": "error",
                           "duration_ms": round((time.monotonic() - started) * 1000),
                           "error": _redact_log_value(str(exc))})
        raise
    response = result.model_dump(mode="json", by_alias=True, exclude_none=True) if hasattr(result, "model_dump") else result
    _write_call_event({"time": datetime.now().astimezone().isoformat(timespec="milliseconds"),
                       "call_id": call_id, "phase": "response",
                       "duration_ms": round((time.monotonic() - started) * 1000),
                       "response": _redact_log_value(response)})
    return result


class TasmotaClient:
    """Small HTTP client pinned to the Tasmota host provided in environment."""

    def __init__(self):
        self.host = os.environ.get("TASMOTA_HOST", "").strip().strip("[]")
        if not self.host or any(char in self.host for char in "/?#@"):
            raise RuntimeError("Setze TASMOTA_HOST auf die LAN-IP oder den Hostnamen des Geräts.")
        self.port = int(os.environ.get("TASMOTA_PORT", "80"))
        if not 1 <= self.port <= 65535:
            raise RuntimeError("TASMOTA_PORT muss zwischen 1 und 65535 liegen.")
        self.username = os.environ.get("TASMOTA_USERNAME", "admin")
        self.password = os.environ.get("TASMOTA_PASSWORD", "")
        default_dir = Path(__file__).resolve().parent.parent / "lan-monitor-berry"
        self.berry_dir = Path(os.environ.get("TASMOTA_BERRY_DIR", str(default_dir))).expanduser().resolve()
        if not self.berry_dir.is_dir():
            raise RuntimeError(f"TASMOTA_BERRY_DIR ist kein vorhandener Ordner: {self.berry_dir}")
        self.console_index = 0
        self.console_lock = Lock()
        host_for_url = f"[{self.host}]" if ":" in self.host else self.host
        self.base_url = f"http://{host_for_url}:{self.port}"
        self.headers = {
            "User-Agent": "Tasmota-Berry-MCP/0.1",
            "Referer": f"http://{host_for_url}/",
        }
        if self.password:
            token = base64.b64encode(f"{self.username}:{self.password}".encode("utf-8")).decode("ascii")
            self.headers["Authorization"] = "Basic " + token

    def _request(self, path, *, data=None, headers=None, timeout=15):
        url = self.base_url + path
        if path.startswith(("/cm?", "/cs?")) and self.password:
            separator = "&" if "?" in path else "?"
            url += separator + urllib.parse.urlencode({"user": self.username, "password": self.password})
        request_headers = dict(self.headers)
        if headers:
            request_headers.update(headers)
        request = urllib.request.Request(url, data=data, headers=request_headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(f"Tasmota HTTP {exc.code}: {body}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Tasmota unter {self.host}:{self.port} nicht erreichbar: {exc.reason}") from exc
        except (http.client.RemoteDisconnected, ConnectionError) as exc:
            raise RuntimeError(f"Tasmota unter {self.host}:{self.port} hat die HTTP-Verbindung geschlossen. Prüfe Geräte-IP, Webserver-Port und Passwort.") from exc

    def command(self, command):
        path = "/cm?" + urllib.parse.urlencode({"cmnd": command})
        _, body = self._request(path)
        try:
            return json.loads(body.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            return {"response": body.decode("utf-8", errors="replace")}

    @staticmethod
    def _find_ufs_listing(payload):
        if isinstance(payload, dict) and isinstance(payload.get("UfsList"), list):
            result = []
            for item in payload["UfsList"]:
                if isinstance(item, list) and item and isinstance(item[0], str):
                    name = item[0].rsplit("/", 1)[-1]
                    if name:
                        result.append({"name": name, "size": item[2] if len(item) > 2 else None})
            return result
        if isinstance(payload, dict) and "UfsList" in payload:
            listing = payload["UfsList"]
            if listing is None or listing == "" or listing == 0 or listing == {} or listing == "Done":
                return []
        if isinstance(payload, dict):
            for value in payload.values():
                listing = TasmotaClient._find_ufs_listing(value)
                if listing is not None:
                    return listing
        return None

    @staticmethod
    def _validate_filename(filename):
        if not isinstance(filename, str) or not SAFE_FILENAME.fullmatch(filename) or filename in (".", ".."):
            raise ValueError("Der Dateiname darf nur Buchstaben, Ziffern, Punkt, Bindestrich und Unterstrich enthalten.")
        return filename

    def read_device_file(self, filename):
        filename = self._validate_filename(filename)
        path = "/ufsd?" + urllib.parse.urlencode({"download": "/" + filename})
        _, body = self._request(path, timeout=20)
        return body


client = TasmotaClient()
mcp = MCPServer("Tasmota Berry", middleware=[_log_mcp_request])


def main():
    parser = argparse.ArgumentParser(description="Lokaler MCP-Server für Tasmota Berry")
    parser.add_argument("--transport", choices=("stdio", "streamable-http"), default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if args.transport == "stdio":
        mcp.run()
    else:
        mcp.run(transport=args.transport, host=args.host, port=args.port,
                stateless_http=True, json_response=True)


@mcp.tool()
def device_status() -> dict:
    """Read the Tasmota device status (Status 0) from the configured device."""
    return client.command("Status 0")


@mcp.tool()
def ufs_list(include_hidden: bool = False) -> list[dict]:
    """List UFS files; set include_hidden to include dot-prefixed system files."""
    listing = client._find_ufs_listing(client.command("UfsList2" if include_hidden else "UfsList"))
    if listing is None:
        raise RuntimeError("Tasmota lieferte keine UfsList-Antwort. Prüfe Firmware, Webserver-Zugang und UFS.")
    return listing


@mcp.tool()
def ufs_read(filename: str) -> str:
    """Read a UTF-8 file from the configured Tasmota UFS."""
    content = client.read_device_file(filename)
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{filename} ist keine UTF-8-Textdatei.") from exc


@mcp.tool()
def ufs_read_base64(filename: str) -> dict:
    """Read any UFS file as base64, including binary files."""
    content = client.read_device_file(filename)
    return {"filename": filename, "bytes": len(content),
            "base64": base64.b64encode(content).decode("ascii")}


@mcp.tool()
def ufs_delete(filename: str, confirm: bool = False) -> dict:
    """Delete one named UFS file and verify its removal. Requires confirm=true."""
    filename = client._validate_filename(filename)
    if not confirm:
        raise ValueError("Datei nicht gelöscht. Bestätige das Löschen mit confirm=true.")
    before = ufs_list(include_hidden=True)
    if not any(item["name"] == filename for item in before):
        raise ValueError(f"Datei nicht im UFS gefunden: {filename}")
    path = "/ufsd?" + urllib.parse.urlencode({"delete": "/" + filename})
    client._request(path)
    if any(item["name"] == filename for item in ufs_list(include_hidden=True)):
        raise RuntimeError(f"Datei nach dem Löschen noch im UFS vorhanden: {filename}")
    return {"filename": filename, "deleted": True}


@mcp.tool()
def local_berry_files() -> list[dict]:
    """List uploadable files in the configured local Berry directory."""
    files = []
    for path in sorted(client.berry_dir.iterdir(), key=lambda item: item.name.casefold()):
        if path.is_file() and SAFE_FILENAME.fullmatch(path.name):
            files.append({"name": path.name, "size": path.stat().st_size})
    return files


@mcp.tool()
def ufs_upload(local_filename: str, confirm_overwrite: bool = False) -> dict:
    """Upload one local file to UFS and read it back to verify. Requires confirm_overwrite=true."""
    filename = client._validate_filename(local_filename)
    if not confirm_overwrite:
        raise ValueError("Upload nicht ausgeführt. Bestätige den gezielten Upload mit confirm_overwrite=true.")
    path = (client.berry_dir / filename).resolve(strict=True)
    if path.parent != client.berry_dir or not path.is_file():
        raise ValueError("Die Datei muss direkt im konfigurierten TASMOTA_BERRY_DIR liegen.")
    if path.stat().st_size > MAX_UPLOAD_BYTES:
        raise ValueError(f"Datei überschreitet das Upload-Limit von {MAX_UPLOAD_BYTES} Bytes.")
    content = path.read_bytes()
    client._request("/ufsd", timeout=15)
    boundary = "----TasmotaBerryMCP" + str(int(time.time() * 1000))
    mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"ufsu\"; filename=\"{filename}\"\r\n"
            f"Content-Type: {mime}\r\n\r\n").encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("ascii")
    query = urllib.parse.urlencode({"fsz": str(len(content))})
    _, response = client._request(f"/ufsu?{query}", data=body,
                                  headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}, timeout=30)
    downloaded = client.read_device_file(filename)
    if downloaded != content:
        raise RuntimeError(f"Upload von {filename} fehlgeschlagen: Rückleseinhalt stimmt nicht überein.")
    return {"filename": filename, "bytes": len(content), "verified": True,
            "device_response": response.decode("utf-8", errors="replace")[:300]}


@mcp.tool()
def berry_run(code: str, confirm_execution: bool = False) -> dict:
    """Execute Berry code on the configured device using Tasmota's Br command. Requires confirm_execution=true."""
    if not confirm_execution:
        raise ValueError("Berry-Code nicht ausgeführt. Bestätige die Ausführung mit confirm_execution=true.")
    if not code or len(code) > 4000 or "\x00" in code:
        raise ValueError("Berry-Code muss 1 bis 4000 Zeichen lang sein und darf kein NUL enthalten.")
    return client.command("Br " + code)


@mcp.tool()
def berry_load(filename: str, confirm_execution: bool = False) -> dict:
    """Load and run a Berry .be file already stored on UFS. Requires confirm_execution=true."""
    filename = client._validate_filename(filename)
    if not filename.endswith((".be", ".bec")):
        raise ValueError("Nur .be- oder .bec-Dateien können mit diesem Tool geladen werden.")
    if not confirm_execution:
        raise ValueError("Berry-Datei nicht geladen. Bestätige die Ausführung mit confirm_execution=true.")
    return client.command("Br load(" + json.dumps(filename) + ")")


@mcp.tool()
def console_read() -> str:
    """Read new lines from the Tasmota HTTP console since the previous call."""
    with client.console_lock:
        path = "/cs?" + urllib.parse.urlencode({"c2": str(client.console_index)})
        _, body = client._request(path, timeout=10)
        fields = body.decode("utf-8", errors="replace").split("}1")
        if len(fields) < 3:
            return body.decode("utf-8", errors="replace")[:4000]
        try:
            client.console_index = int(fields[0])
        except ValueError:
            pass
        return "\n".join(part for part in fields[2:] if part.strip())[-12000:]


@mcp.tool()
def berry_restart(confirm: bool = False) -> dict:
    """Restart only the Berry VM; autoexec.be runs again. Requires confirm=true."""
    if not confirm:
        raise ValueError("Berry-Neustart nicht ausgelöst. Bestätige mit confirm=true.")
    return client.command("BrRestart")


@mcp.tool()
def device_restart(confirm: bool = False) -> dict:
    """Restart the complete Tasmota device. Requires confirm=true."""
    if not confirm:
        raise ValueError("Geräte-Neustart nicht ausgelöst. Bestätige mit confirm=true.")
    return client.command("Restart 1")


if __name__ == "__main__":
    main()
