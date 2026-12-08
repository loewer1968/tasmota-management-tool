"""Find Tasmota devices on the configured local /24 network."""

from __future__ import annotations

import concurrent.futures
import re
import uuid

from .device_config import ConfigError, DeviceConfigStore, DeviceProfile
from .tasmota_client import TasmotaClient


NETWORK_PREFIX = "192.168.168."
NETWORK_START = 1
NETWORK_END = 255
DEFAULT_PORT = 80
DEFAULT_TIMEOUT = 1.2
MAX_WORKERS = 48


def _status_sections(payload):
    if not isinstance(payload, dict):
        return None, None, None
    status = payload.get("Status")
    firmware = payload.get("StatusFWR")
    network = payload.get("StatusNET")
    if isinstance(status, dict) and isinstance(firmware, dict):
        return status, firmware, network if isinstance(network, dict) else {}
    for value in payload.values():
        found = _status_sections(value)
        if found[1] is not None:
            return found
    return None, None, None


def _device_name(status, network, host):
    status = status if isinstance(status, dict) else {}
    network = network if isinstance(network, dict) else {}
    candidates = [status.get("DeviceName"), network.get("Hostname")]
    for value in candidates:
        if isinstance(value, str) and value.strip() and value.strip().casefold() != "tasmota":
            return value.strip()[:100]
    return f"Tasmota {host.rsplit('.', 1)[-1]}"


def _find_named(payload, name):
    if isinstance(payload, dict):
        for key, value in payload.items():
            if str(key).casefold() == name.casefold():
                return value
        for value in payload.values():
            found = _find_named(value, name)
            if found is not None:
                return found
    elif isinstance(payload, list):
        for value in payload:
            found = _find_named(value, name)
            if found is not None:
                return found
    return None


def _gpio_assignments(payload):
    assignments = {}

    def add(pin_label, value):
        match = re.search(r"(\d+)$", str(pin_label))
        if not match:
            return
        if isinstance(value, dict):
            value = (value.get("Name") or value.get("name") or value.get("Function")
                     or value.get("function") or value.get("Value") or value.get("value"))
        if isinstance(value, (int, float)):
            value = f"Code {int(value)}" if value else "None"
        if value is None:
            return
        label = str(value).strip()
        if label and label.casefold() not in {"none", "0", "unused", "null"}:
            assignments[int(match.group(1))] = label

    def walk(value):
        if isinstance(value, dict):
            gpio_map = next((v for k, v in value.items()
                             if str(k).casefold() == "gpio" and isinstance(v, (dict, list))), None)
            if isinstance(gpio_map, dict):
                for pin, function in gpio_map.items():
                    add(pin, function)
            elif isinstance(gpio_map, list):
                for index, function in enumerate(gpio_map):
                    add(str(index), function)
            for key, item in value.items():
                if re.fullmatch(r"GPIO\d+", str(key), flags=re.IGNORECASE):
                    add(key, item)
                elif item is not gpio_map:
                    walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(payload)
    return [(pin, assignments[pin]) for pin in sorted(assignments)]


def _setup_summary(status, module_payload, template_payload, gpio_payload):
    status = status if isinstance(status, dict) else {}
    module_id = status.get("Module")
    module_value = _find_named(module_payload, "Module")
    module_name = ""
    if isinstance(module_value, dict) and module_value:
        key, value = next(iter(module_value.items()))
        module_name = f"{value} ({key})"
    elif isinstance(module_value, str):
        module_name = module_value
    elif isinstance(module_value, (int, float)):
        module_name = str(int(module_value))
    if module_name and module_id is not None and str(module_id) not in module_name:
        module_name += f" ({module_id})"

    template_value = _find_named(template_payload, "Template")
    template_name = ""
    if isinstance(template_value, dict):
        template_name = str(template_value.get("NAME") or template_value.get("Name") or "").strip()
    parts = []
    if module_name:
        parts.append("Modul: " + module_name)
    elif module_id is not None:
        parts.append("Modul-ID: " + str(module_id))
    if template_name:
        parts.append("Template: " + template_name)
    pins = _gpio_assignments(gpio_payload)
    if pins:
        shown = [f"GPIO{pin}={function}" for pin, function in pins[:10]]
        if len(pins) > 10:
            shown.append(f"+{len(pins) - 10} weitere")
        parts.append("Pins: " + ", ".join(shown))
    else:
        parts.append("Pins: keine Belegung erkannt")
    return "; ".join(parts)[:600]


def _scan_host(host, port, timeout, project_root):
    profile = DeviceProfile(
        device_id=f"scan-{host}", name=f"Tasmota {host.rsplit('.', 1)[-1]}",
        host=host, port=port, active=False,
    )
    try:
        client = TasmotaClient(profile, project_root, direct_connection=True)
        payload = client.command("Status 0", timeout=timeout)
    except Exception:
        return None
    status, firmware, network = _status_sections(payload)
    if firmware is None or not (firmware.get("Hardware") or firmware.get("Version")):
        return None
    try:
        module_payload = client.command("Module", timeout=timeout)
    except Exception:
        module_payload = {}
    try:
        template_payload = client.command("Template", timeout=timeout)
    except Exception:
        template_payload = {}
    try:
        gpio_payload = client.command("GPIO 255", timeout=timeout)
    except Exception:
        gpio_payload = {}
    return {
        "host": host,
        "port": port,
        "name": _device_name(status, network, host),
        "hardware_type": str(firmware.get("Hardware") or "Unbekannt")[:100],
        "firmware_version": str(firmware.get("Version") or "Unbekannt")[:120],
        "setup_summary": _setup_summary(status, module_payload, template_payload, gpio_payload),
    }


def scan_tasmota_network(
    store: DeviceConfigStore,
    project_root,
    *,
    port: int = DEFAULT_PORT,
    timeout: float = DEFAULT_TIMEOUT,
    progress=None,
) -> dict:
    """Probe 192.168.168.1 through .255 and persist discovered Tasmota profiles inactive."""
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("HTTP-Port muss zwischen 1 und 65535 liegen.")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0.2 <= timeout <= 5:
        raise ValueError("Timeout muss zwischen 0,2 und 5 Sekunden liegen.")

    hosts = [f"{NETWORK_PREFIX}{last_octet}" for last_octet in range(NETWORK_START, NETWORK_END + 1)]
    found = []
    scanned = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = [executor.submit(_scan_host, host, port, timeout, project_root) for host in hosts]
        for future in concurrent.futures.as_completed(futures):
            scanned += 1
            device = future.result()
            if device:
                found.append(device)
            if progress:
                progress(scanned, len(hosts))

    profiles, _errors = store.load()
    by_address = {(profile.host.casefold(), profile.port): profile for profile in profiles}
    added = 0
    result_devices = []
    for device in sorted(found, key=lambda item: int(item["host"].rsplit(".", 1)[-1])):
        existing = by_address.get((device["host"].casefold(), device["port"]))
        is_new = existing is None
        if existing:
            updated = store.update(
                existing.device_id,
                hardware_type=device["hardware_type"],
                firmware_version=device["firmware_version"],
                setup_summary=device["setup_summary"],
            )
            profile = updated
            state = "active" if profile.active else "inactive"
        else:
            profile = DeviceProfile(
                device_id=str(uuid.uuid4()), name=device["name"], host=device["host"],
                port=device["port"], active=False, enabled=False,
                allow_read_tools=False, allow_write_tools=False,
                hardware_type=device["hardware_type"], firmware_version=device["firmware_version"],
                setup_summary=device["setup_summary"],
            )
            try:
                store.upsert(profile)
            except ConfigError:
                # Another process may have added the address during the scan.
                current, _ = store.load()
                collision = next((item for item in current
                                  if item.host.casefold() == device["host"].casefold()
                                  and item.port == device["port"]), None)
                if collision is None:
                    raise
                profile = store.update(
                    collision.device_id,
                    hardware_type=device["hardware_type"],
                    firmware_version=device["firmware_version"],
                    setup_summary=device["setup_summary"],
                )
                is_new = False
                state = "active" if profile.active else "inactive"
            else:
                added += 1
                state = "inactive"
            by_address[(profile.host.casefold(), profile.port)] = profile
        result_devices.append({
            "device_id": profile.device_id,
            "name": profile.name,
            "host": profile.host,
            "port": profile.port,
            "status": state,
            "hardware_type": profile.hardware_type,
            "firmware_version": profile.firmware_version,
            "setup_summary": profile.setup_summary,
            "new": is_new,
        })

    return {
        "range": f"{NETWORK_PREFIX}{NETWORK_START}–{NETWORK_PREFIX}{NETWORK_END}",
        "port": port,
        "scanned": scanned,
        "found": len(found),
        "added": added,
        "devices": result_devices,
    }
