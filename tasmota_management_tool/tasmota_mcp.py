"""Local MCP server managing multiple configured Tasmota devices."""

from __future__ import annotations

import argparse
import base64
import inspect
import json
import time
from datetime import datetime
from functools import wraps
from pathlib import Path
from threading import get_ident

# MCP SDK 2.x moved MCPServer out of the old ``mcp.server`` package root.
# Keep this import aligned with the ``mcp>=2.3,<3`` dependency in pyproject.toml.
from mcp.server.mcpserver import MCPServer

from .device_config import CONFIG_PATH, DeviceConfigStore
from .device_registry import DeviceRegistry
from .network_scan import scan_tasmota_network
from . import mcp_call_log
from .mcp_call_log import write_event


PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_STORE = DeviceConfigStore(CONFIG_PATH)
REGISTRY = DeviceRegistry(CONFIG_STORE, PROJECT_ROOT)
MAX_FILENAME = 31
MAX_UPLOAD_BYTES = 256 * 1024
mcp = MCPServer("Tasmota Management Tool")


def _tool_arguments(function, args, kwargs):
    bound = inspect.signature(function).bind_partial(*args, **kwargs)
    result = {}
    for key, value in bound.arguments.items():
        if key == "code":
            result["code_length"] = len(value) if isinstance(value, str) else None
        elif isinstance(value, (str, int, float, bool)) or value is None:
            result[key] = value
        else:
            result[key] = f"<{type(value).__name__}>"
    return result, bound.arguments


def _summary(value):
    if isinstance(value, list):
        return f"{len(value)} Einträge"
    if isinstance(value, str):
        return f"{len(value)} Zeichen"
    if isinstance(value, dict) and "filename" in value:
        return f"{value.get('filename')} ({value.get('bytes', 0)} Bytes, verifiziert={value.get('verified', False)})"
    if isinstance(value, dict):
        return "Antwort empfangen"
    return "abgeschlossen"


def _logged_tool(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        tool_name = function.__name__
        safe_arguments, bound_arguments = _tool_arguments(function, args, kwargs)
        device_id = bound_arguments.get("device_id")
        device_name = None
        if device_id:
            try:
                device_name = CONFIG_STORE.get(device_id).name
            except Exception:
                device_name = str(device_id)
        call_id = f"{time.time_ns()}-{get_ident()}"
        started = time.monotonic()
        write_event(call_id, "start", tool=tool_name, device_id=device_id,
                    device_name=device_name, summary="läuft")
        write_event(call_id, "send", tool=tool_name, device_id=device_id,
                    device_name=device_name, payload=bound_arguments,
                    summary=json.dumps(safe_arguments, ensure_ascii=False)[:500])
        try:
            result = function(*args, **kwargs)
        except Exception as exc:
            error = str(exc)[:500]
            write_event(call_id, "receive", tool=tool_name, device_id=device_id,
                        device_name=device_name, payload={"error": error}, summary=error)
            write_event(call_id, "error", tool=tool_name, device_id=device_id,
                        device_name=device_name, duration_ms=round((time.monotonic() - started) * 1000),
                        summary="Fehler", error=error)
            raise
        write_event(call_id, "receive", tool=tool_name, device_id=device_id,
                    device_name=device_name, payload=result, summary=_summary(result))
        write_event(call_id, "done", tool=tool_name, device_id=device_id,
                    device_name=device_name, duration_ms=round((time.monotonic() - started) * 1000),
                    summary=_summary(result))
        return result
    return wrapper


def _read_client(device_id):
    return REGISTRY.get_session(device_id, access="read").client


def _write_client(device_id):
    return REGISTRY.get_session(device_id, access="write").client


@mcp.tool()
@_logged_tool
def tasmota_device_add(name: str, host: str, port: int = 80, username: str = "admin",
                       berry_dir: str = "lan-monitor-berry") -> dict:
    """Add a stopped Tasmota profile. Set its password in the local viewer's credential manager."""
    return REGISTRY.add(name=name, host=host, port=port, username=username, berry_dir=berry_dir)


@mcp.tool()
@_logged_tool
def tasmota_device_list() -> list[dict]:
    """List configured devices, active state, hardware and firmware. Credentials are never included."""
    profiles, errors = REGISTRY.list_profiles()
    result = [{"device_id": p.device_id, "name": p.name, "host": p.host, "port": p.port,
               "status": "enabled" if p.enabled else "stopped",
               "active": p.active,
               "hardware_type": p.hardware_type or None,
               "firmware_version": p.firmware_version or None,
               "setup_summary": p.setup_summary or None,
               "comment": p.comment or None,
               "allow_read_tools": p.allow_read_tools, "allow_write_tools": p.allow_write_tools,
               "password_configured": bool(p.credential_ref)} for p in profiles]
    if errors:
        result.append({"configuration_warnings": errors})
    return result


@mcp.tool()
@_logged_tool
def tasmota_network_scan(port: int = 80, timeout: float = 1.2) -> dict:
    """Scan 192.168.168.1 through .255 for Tasmota devices and add new finds inactive."""
    return scan_tasmota_network(CONFIG_STORE, PROJECT_ROOT, port=port, timeout=timeout)


@mcp.tool()
@_logged_tool
def tasmota_device_set_active(device_id: str, active: bool,
                              confirm_activation: bool = False) -> dict:
    """Activate or deactivate a profile. Activating a scanned device requires explicit confirmation."""
    if active and not confirm_activation:
        raise ValueError("Gerät bleibt inaktiv. Bestätige die Aktivierung mit confirm_activation=true.")
    return REGISTRY.set_active(device_id, active)


@mcp.tool()
@_logged_tool
def tasmota_device_start(device_id: str) -> dict:
    """Enable one configured Tasmota profile for MCP calls and probe its HTTP endpoint."""
    return REGISTRY.start(device_id)


@mcp.tool()
@_logged_tool
def tasmota_device_stop(device_id: str) -> dict:
    """Disable one profile for future MCP calls without changing the physical device."""
    return REGISTRY.stop(device_id)


@mcp.tool()
@_logged_tool
def tasmota_device_set_permissions(device_id: str, allow_read_tools: bool | None = None,
                                   allow_write_tools: bool | None = None,
                                   confirm_write_access: bool = False) -> dict:
    """Change per-device MCP access. Enabling write tools requires confirm_write_access=true."""
    if allow_write_tools is True and not confirm_write_access:
        raise ValueError("Write-Tools nicht freigegeben. Bestätige ausdrücklich mit confirm_write_access=true.")
    return REGISTRY.set_permissions(device_id, allow_read_tools=allow_read_tools,
                                    allow_write_tools=allow_write_tools)


@mcp.tool()
@_logged_tool
def tasmota_device_remove(device_id: str, confirm: bool = False) -> dict:
    """Remove a profile and its stored credential. Requires confirm=true; does not alter the device."""
    if not confirm:
        raise ValueError("Profil nicht gelöscht. Bestätige den Vorgang mit confirm=true.")
    return REGISTRY.remove(device_id)


@mcp.tool()
@_logged_tool
def device_status(device_id: str) -> dict:
    """Read Tasmota Status 0. Requires the profile to be started and read tools allowed."""
    return _read_client(device_id).command("Status 0")


@mcp.tool()
@_logged_tool
def ufs_list(device_id: str, include_hidden: bool = False, directory: str = "/") -> list[dict]:
    """List one UFS directory; include_hidden includes dot-prefixed entries."""
    return _read_client(device_id).list_directory(directory, include_hidden=include_hidden)


@mcp.tool()
@_logged_tool
def ufs_read(device_id: str, filename: str) -> str:
    """Read a UTF-8 UFS file by path. Requires read tools allowed."""
    content = _read_client(device_id).read_device_file(filename)
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{filename} ist keine UTF-8-Textdatei.") from exc


@mcp.tool()
@_logged_tool
def ufs_read_base64(device_id: str, filename: str) -> dict:
    """Read a UFS file by path as base64, including binary files."""
    content = _read_client(device_id).read_device_file(filename)
    return {"filename": filename, "bytes": len(content),
            "base64": base64.b64encode(content).decode("ascii")}


@mcp.tool()
@_logged_tool
def ufs_delete(device_id: str, filename: str, confirm: bool = False) -> dict:
    """Delete one UFS file by path and verify removal. Requires write access and confirm=true."""
    client = _write_client(device_id)
    target = client.validate_ufs_path(filename)
    if not confirm:
        raise ValueError("Datei nicht gelöscht. Bestätige das Löschen mit confirm=true.")
    directory, _, basename = target.rpartition("/")
    directory = directory or "/"
    with client.ufs_lock:
        before = client.list_directory(directory, include_hidden=True)
        if not any(item.get("name") == basename for item in before):
            raise ValueError(f"Datei nicht im UFS gefunden: {filename}")
        import urllib.parse
        path = "/ufsd?" + urllib.parse.urlencode({"delete": target})
        client._request(path)
        after = client.list_directory(directory, include_hidden=True)
        if any(item.get("name") == basename for item in after):
            raise RuntimeError(f"Datei nach dem Löschen noch im UFS vorhanden: {filename}")
    return {"filename": filename, "deleted": True}


@mcp.tool()
@_logged_tool
def ufs_mkdir(device_id: str, directory: str, confirm: bool = False) -> dict:
    """Create missing UFS directories using Berry on ESP32. Requires write access and confirm=true."""
    if not confirm:
        raise ValueError("Verzeichnis nicht erstellt. Bestätige den Vorgang mit confirm=true.")
    return _write_client(device_id).create_directory(directory)


@mcp.tool()
@_logged_tool
def local_berry_files(device_id: str, directory: str = "") -> list[dict]:
    """List files in a relative directory under the configured local Berry directory."""
    return _read_client(device_id).local_berry_files(directory)


@mcp.tool()
@_logged_tool
def ufs_upload(device_id: str, local_filename: str, confirm_overwrite: bool = False,
               remote_path: str | None = None) -> dict:
    """Upload and verify a local file; remote_path selects the UFS destination."""
    if not confirm_overwrite:
        raise ValueError("Upload nicht ausgeführt. Bestätige den gezielten Upload mit confirm_overwrite=true.")
    return _write_client(device_id).upload_local_file(local_filename, remote_path=remote_path)


@mcp.tool()
@_logged_tool
def berry_run(device_id: str, code: str, confirm_execution: bool = False) -> dict:
    """Execute Berry code. Requires write permission and confirm_execution=true."""
    if not confirm_execution:
        raise ValueError("Berry-Code nicht ausgeführt. Bestätige die Ausführung mit confirm_execution=true.")
    if not code or len(code) > 4000 or "\x00" in code:
        raise ValueError("Berry-Code muss 1 bis 4000 Zeichen lang sein und darf kein NUL enthalten.")
    return _write_client(device_id).command("Br " + code)


@mcp.tool()
@_logged_tool
def berry_load(device_id: str, filename: str, confirm_execution: bool = False) -> dict:
    """Load and run a Berry .be file from UFS. Requires write permission and explicit confirmation."""
    filename = _write_client(device_id).validate_ufs_path(filename)
    if not filename.endswith((".be", ".bec")):
        raise ValueError("Nur .be- oder .bec-Dateien können mit diesem Tool geladen werden.")
    if not confirm_execution:
        raise ValueError("Berry-Datei nicht geladen. Bestätige die Ausführung mit confirm_execution=true.")
    return _write_client(device_id).command("Br load(" + json.dumps(filename) + ")")


@mcp.tool()
@_logged_tool
def console_read(device_id: str) -> str:
    """Read new lines from one Tasmota HTTP console since the previous call."""
    client = _read_client(device_id)
    with client.console_lock:
        import urllib.parse
        path = "/cs?" + urllib.parse.urlencode({"c2": str(client.console_index)})
        _, body = client._request(path, timeout=10)
        content = body.decode("utf-8", errors="replace")
        fields = content.split("}1")
        if len(fields) < 3:
            return content[:4000]
        try:
            client.console_index = int(fields[0])
        except ValueError:
            pass
        return "\n".join(part for part in fields[2:] if part.strip())[-12000:]


@mcp.tool()
@_logged_tool
def berry_restart(device_id: str, confirm: bool = False) -> dict:
    """Restart only the Berry VM. Requires write permission and confirm=true."""
    if not confirm:
        raise ValueError("Berry-Neustart nicht ausgelöst. Bestätige mit confirm=true.")
    return _write_client(device_id).command("BrRestart")


@mcp.tool()
@_logged_tool
def device_restart(device_id: str, confirm: bool = False) -> dict:
    """Restart the full device. Requires write permission and confirm=true."""
    if not confirm:
        raise ValueError("Geräte-Neustart nicht ausgelöst. Bestätige mit confirm=true.")
    return _write_client(device_id).command("Restart 1")


def main():
    parser = argparse.ArgumentParser(description="Lokaler MCP-Server für mehrere Tasmota-Geräte")
    parser.add_argument("--transport", choices=("stdio", "streamable-http"), default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    args = parser.parse_args()
    global CONFIG_STORE, REGISTRY
    CONFIG_STORE = DeviceConfigStore(args.config)
    REGISTRY = DeviceRegistry(CONFIG_STORE, PROJECT_ROOT)
    mcp_call_log.configure_config_store(args.config)
    CONFIG_STORE.load()
    if args.transport == "stdio":
        mcp.run()
    else:
        mcp.run(transport=args.transport, host=args.host, port=args.port,
                stateless_http=True, json_response=True)


if __name__ == "__main__":
    main()
