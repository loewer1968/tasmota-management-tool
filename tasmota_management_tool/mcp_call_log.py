"""Structured, bounded and redacted MCP call logging."""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path

from .device_config import CONFIG_PATH, DeviceConfigStore, get_credential


CALL_LOG_PATH = Path(os.environ.get(
    "TASMOTA_MCP_LOG", str(Path(__file__).resolve().parent.parent / "logs" / "tasmota_mcp_calls.jsonl")
))
MAX_LOG_BYTES = 5 * 1024 * 1024
MAX_RAW_CHARS = 32 * 1024
_LOCK = threading.Lock()
_STORE = DeviceConfigStore(os.environ.get("TASMOTA_MCP_CONFIG", CONFIG_PATH))


def configure_config_store(path):
    global _STORE
    _STORE = DeviceConfigStore(path)


def _sanitize(value, parent_key=""):
    key = parent_key.casefold()
    if any(part in key for part in ("password", "passwd", "authorization", "token", "secret", "credential")):
        return "[redacted]"
    if isinstance(value, dict):
        return {str(k): _sanitize(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize(item) for item in value[:500]]
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, ValueError):
            parsed = None
        if isinstance(parsed, (dict, list)):
            return json.dumps(_sanitize(parsed), ensure_ascii=False)[:MAX_RAW_CHARS]
        return value[:MAX_RAW_CHARS]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return f"<{type(value).__name__}>"


def _summary(value):
    if isinstance(value, dict):
        if "filename" in value:
            return f"{value['filename']} ({value.get('bytes', 0)} Bytes)"
        return json.dumps(_sanitize(value), ensure_ascii=False)[:500]
    if isinstance(value, list):
        return f"{len(value)} Einträge"
    if isinstance(value, str):
        return f"{len(value)} Zeichen"
    return str(value)[:300]


def _raw_enabled():
    try:
        return _STORE.get_settings()["capture_raw_data"]
    except Exception:
        return False


def write_event(call_id, phase, *, tool, device_id=None, device_name=None, payload=None,
                duration_ms=None, summary=None, error=None):
    event = {
        "time": datetime.now().astimezone().isoformat(timespec="milliseconds"),
        "call_id": call_id,
        "phase": phase,
        "tool": tool,
        "device_id": device_id,
        "device_name": device_name,
    }
    if payload is not None:
        safe_payload = _sanitize(payload)
        event["summary"] = _summary(safe_payload)
        event["raw_available"] = _raw_enabled()
        if event["raw_available"]:
            raw = json.dumps(safe_payload, ensure_ascii=False, indent=2)
            event["raw"] = raw[:MAX_RAW_CHARS]
            event["raw_truncated"] = len(raw) > MAX_RAW_CHARS
    if duration_ms is not None:
        event["duration_ms"] = duration_ms
    if summary is not None:
        event["summary"] = str(summary)[:500]
    if error is not None:
        event["error"] = str(_sanitize(error))[:500]
    if device_id:
        try:
            profile = _STORE.get(device_id)
            secret = get_credential(profile.credential_ref)
        except Exception:
            secret = ""
        if secret:
            event = _replace_secret(event, secret)
    try:
        CALL_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
        with _LOCK, _STORE._file_lock():
            if CALL_LOG_PATH.exists() and CALL_LOG_PATH.stat().st_size > MAX_LOG_BYTES:
                rotated = CALL_LOG_PATH.with_suffix(CALL_LOG_PATH.suffix + ".1")
                rotated.unlink(missing_ok=True)
                CALL_LOG_PATH.replace(rotated)
            with CALL_LOG_PATH.open("a", encoding="utf-8", newline="\n") as log_file:
                log_file.write(line)
    except OSError:
        # A logging failure must never block an MCP request.
        return False
    return True


def _replace_secret(value, secret):
    if isinstance(value, dict):
        return {key: _replace_secret(item, secret) for key, item in value.items()}
    if isinstance(value, list):
        return [_replace_secret(item, secret) for item in value]
    if isinstance(value, str):
        return value.replace(secret, "[redacted]")
    return value
