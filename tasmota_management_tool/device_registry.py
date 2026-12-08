"""Live resolution and permission enforcement for Tasmota device profiles."""

from __future__ import annotations

import threading

from .device_config import ConfigError, DeviceConfigStore, DeviceProfile
from .tasmota_client import TasmotaClient


class DeviceSession:
    def __init__(self, profile: DeviceProfile, client: TasmotaClient):
        self.profile = profile
        self.client = client


class DeviceRegistry:
    def __init__(self, store: DeviceConfigStore, project_root):
        self.store = store
        self.project_root = project_root
        self._lock = threading.RLock()
        self._sessions: dict[str, DeviceSession] = {}

    def list_profiles(self):
        return self.store.load()

    def _profile(self, device_id):
        return self.store.get(device_id)

    def get_session(self, device_id: str, *, access: str | None = None) -> DeviceSession:
        profile = self._profile(device_id)
        if not profile.active:
            raise ConfigError(f"Gerät «{profile.name}» ist inaktiv. Aktiviere es zuerst in der Geräteliste.")
        if not profile.enabled:
            raise ConfigError(f"Gerät «{profile.name}» ist gestoppt. Starte es zuerst.")
        if access == "read" and not profile.allow_read_tools:
            raise PermissionError(f"Read-Tools sind für Gerät «{profile.name}» gesperrt.")
        if access == "write" and not profile.allow_write_tools:
            raise PermissionError(f"Write-Tools sind für Gerät «{profile.name}» gesperrt.")
        fingerprint = (profile.host, profile.port, profile.username, profile.credential_ref, profile.berry_dir)
        with self._lock:
            current = self._sessions.get(device_id)
            if current is None or getattr(current, "fingerprint", None) != fingerprint:
                client = TasmotaClient(profile, self.project_root)
                current = DeviceSession(profile, client)
                current.fingerprint = fingerprint
                self._sessions[device_id] = current
            else:
                current.profile = profile
                current.client.profile = profile
                current.client.name = profile.name
            return current

    def start(self, device_id: str):
        profile = self._profile(device_id)
        if not profile.active:
            raise ConfigError(f"Gerät «{profile.name}» ist inaktiv. Aktiviere es zuerst in der Geräteliste.")
        self.store.update(device_id, enabled=True)
        session = self.get_session(device_id)
        try:
            session.client.probe()
            return {"device_id": device_id, "name": profile.name, "status": "online"}
        except Exception as exc:
            return {"device_id": device_id, "name": profile.name, "status": "unreachable", "error": str(exc)[:300]}

    def stop(self, device_id: str):
        profile = self._profile(device_id)
        self.store.update(device_id, enabled=False)
        with self._lock:
            self._sessions.pop(device_id, None)
        return {"device_id": device_id, "name": profile.name, "status": "stopped"}

    def set_active(self, device_id: str, active: bool):
        profile = self._profile(device_id)
        updated = self.store.update(device_id, active=bool(active), **({"enabled": False} if not active else {}))
        if not updated.active:
            with self._lock:
                self._sessions.pop(device_id, None)
        return {"device_id": device_id, "name": updated.name,
                "status": "active" if updated.active else "inactive",
                "enabled": updated.enabled}

    def set_permissions(self, device_id: str, *, allow_read_tools=None, allow_write_tools=None):
        if allow_read_tools is None and allow_write_tools is None:
            raise ValueError("Mindestens eine Read- oder Write-Berechtigung muss angegeben werden.")
        profile = self._profile(device_id)
        changes = {}
        if allow_read_tools is not None:
            changes["allow_read_tools"] = bool(allow_read_tools)
        if allow_write_tools is not None:
            changes["allow_write_tools"] = bool(allow_write_tools)
        self.store.update(device_id, **changes)
        return {"device_id": device_id, "name": profile.name,
                "allow_read_tools": profile.allow_read_tools if allow_read_tools is None else bool(allow_read_tools),
                "allow_write_tools": profile.allow_write_tools if allow_write_tools is None else bool(allow_write_tools)}

    def add(self, *, name, host, port=80, username="admin", berry_dir="lan-monitor-berry", password=None):
        import uuid
        profile = DeviceProfile(device_id=str(uuid.uuid4()), name=name.strip(), host=host.strip().strip("[]"),
                                port=int(port), username=username.strip() or "admin", berry_dir=berry_dir.strip(),
                                enabled=False, allow_read_tools=False, allow_write_tools=False, active=True)
        profile.validate()
        self.store.upsert(profile, password=password)
        return {"device_id": profile.device_id, "name": profile.name, "host": profile.host,
                "port": profile.port, "status": "stopped",
                "note": "Profil angelegt. Zugangsdaten können im Viewer sicher hinterlegt werden."}

    def remove(self, device_id):
        profile = self._profile(device_id)
        self.store.remove(device_id)
        with self._lock:
            self._sessions.pop(device_id, None)
        return {"device_id": device_id, "name": profile.name, "removed": True}
