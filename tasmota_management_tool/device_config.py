"""Versioned, atomic configuration for managed Tasmota devices."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(os.environ.get("TASMOTA_MCP_CONFIG", PROJECT_ROOT / "mcptsmota.conf"))
_KEYRING_SERVICE = "Tasmota Management Tool"


class ConfigError(RuntimeError):
    """Raised when the shared device configuration cannot be used safely."""


@dataclass
class DeviceProfile:
    device_id: str
    name: str
    host: str
    port: int = 80
    username: str = "admin"
    credential_ref: str | None = None
    berry_dir: str = "lan-monitor-berry"
    enabled: bool = False
    allow_read_tools: bool = False
    allow_write_tools: bool = False
    active: bool = True
    hardware_type: str = ""
    firmware_version: str = ""
    setup_summary: str = ""
    comment: str = ""

    @classmethod
    def from_mapping(cls, value):
        if not isinstance(value, dict):
            raise ValueError("Geräteprofil muss ein Objekt sein.")
        for field_name in ("enabled", "allow_read_tools", "allow_write_tools", "active"):
            if field_name in value and not isinstance(value[field_name], bool):
                raise ValueError(f"{field_name} muss true oder false sein.")
        port_value = value.get("port", 80)
        if isinstance(port_value, bool) or not isinstance(port_value, int):
            raise ValueError("HTTP-Port muss eine Ganzzahl sein.")
        profile = cls(
            device_id=str(value.get("device_id", "")).strip(),
            name=str(value.get("name", "")).strip(),
            host=str(value.get("host", "")).strip().strip("[]"),
            port=port_value,
            username=str(value.get("username", "admin")).strip() or "admin",
            credential_ref=(str(value["credential_ref"]).strip() if value.get("credential_ref") else None),
            berry_dir=str(value.get("berry_dir", "lan-monitor-berry")).strip() or "lan-monitor-berry",
            enabled=bool(value.get("enabled", False)),
            allow_read_tools=bool(value.get("allow_read_tools", False)),
            allow_write_tools=bool(value.get("allow_write_tools", False)),
            active=bool(value.get("active", True)),
            hardware_type=str(value.get("hardware_type", ""))[:100],
            firmware_version=str(value.get("firmware_version", ""))[:120],
            setup_summary=str(value.get("setup_summary", ""))[:600],
            comment=str(value.get("comment", ""))[:500],
        )
        profile.validate()
        return profile

    def validate(self):
        if not self.device_id or len(self.device_id) > 80:
            raise ValueError("Geräte-ID fehlt oder ist ungültig.")
        if not self.name or len(self.name) > 100:
            raise ValueError("Anzeigename muss 1 bis 100 Zeichen lang sein.")
        if not self.host or len(self.host) > 253 or any(c in self.host for c in "/?#@\\"):
            raise ValueError("Hostname oder IP-Adresse ist ungültig.")
        if isinstance(self.port, bool) or not isinstance(self.port, int) or not 1 <= self.port <= 65535:
            raise ValueError("HTTP-Port muss zwischen 1 und 65535 liegen.")
        if not self.berry_dir:
            raise ValueError("Berry-Verzeichnis fehlt.")


def _keyring_module():
    try:
        import keyring
        return keyring
    except ImportError:
        return None


def set_credential(credential_ref: str, password: str):
    keyring = _keyring_module()
    if keyring is None:
        raise ConfigError("Für geschützte Passwörter fehlt keyring. Installiere mit: py -m pip install keyring")
    keyring.set_password(_KEYRING_SERVICE, credential_ref, password)


def get_credential(credential_ref: str | None) -> str:
    if not credential_ref:
        return ""
    keyring = _keyring_module()
    if keyring is None:
        raise ConfigError("Für geschützte Passwörter fehlt keyring. Installiere mit: py -m pip install keyring")
    try:
        password = keyring.get_password(_KEYRING_SERVICE, credential_ref)
    except Exception as exc:
        raise ConfigError("Passwort konnte nicht aus dem Credential-Store gelesen werden.") from exc
    if password is None:
        raise ConfigError("Gespeichertes Passwort wurde im Credential-Store nicht gefunden.")
    return password


def delete_credential(credential_ref: str | None):
    if not credential_ref:
        return
    keyring = _keyring_module()
    if keyring is None:
        return
    try:
        keyring.delete_password(_KEYRING_SERVICE, credential_ref)
    except Exception:
        logging.exception("Passwort konnte nicht aus dem Credential-Store entfernt werden.")


class DeviceConfigStore:
    """Cross-process locked store; password values never enter the config file."""

    def __init__(self, path: str | Path = CONFIG_PATH):
        self.path = Path(path).expanduser().resolve()
        self.lock_path = self.path.with_suffix(self.path.suffix + ".lock")
        self._thread_lock = threading.RLock()

    @contextmanager
    def _file_lock(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._thread_lock, self.lock_path.open("a+b") as lock_file:
            lock_file.seek(0, os.SEEK_END)
            if lock_file.tell() == 0:
                lock_file.write(b"\0")
                lock_file.flush()
            lock_file.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                lock_file.seek(0)
                if os.name == "nt":
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def _read_unlocked(self):
        if not self.path.exists():
            return {"version": 1, "capture_raw_data": False, "devices": []}
        try:
            with self.path.open("r", encoding="utf-8") as source:
                data = json.load(source)
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"Konfiguration {self.path} kann nicht gelesen werden: {exc}") from exc
        if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("devices"), list):
            raise ConfigError("Ungültige mcptsmota.conf: erwartet wird version=1 mit einer devices-Liste.")
        data.setdefault("capture_raw_data", False)
        return data

    def _write_unlocked(self, data):
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=self.path.parent,
                                             prefix=self.path.name + ".", suffix=".tmp", delete=False) as target:
                temp_path = Path(target.name)
                json.dump(data, target, ensure_ascii=False, indent=2)
                target.write("\n")
                target.flush()
                os.fsync(target.fileno())
            os.replace(temp_path, self.path)
        except OSError as exc:
            if temp_path:
                temp_path.unlink(missing_ok=True)
            raise ConfigError(f"Konfiguration konnte nicht atomar gespeichert werden: {exc}") from exc

    def _profiles_from_data(self, data):
        profiles, errors, seen = [], [], set()
        for index, item in enumerate(data["devices"]):
            try:
                profile = DeviceProfile.from_mapping(item)
                if profile.device_id in seen:
                    raise ValueError(f"Doppelte Geräte-ID {profile.device_id}.")
                seen.add(profile.device_id)
                profiles.append(profile)
            except (TypeError, ValueError) as exc:
                errors.append(f"Profil {index + 1}: {exc}")
        return profiles, errors

    def load(self, migrate_environment=True):
        with self._file_lock():
            data = self._read_unlocked()
            profiles, errors = self._profiles_from_data(data)
            if not self.path.exists() and migrate_environment and os.environ.get("TASMOTA_HOST", "").strip():
                new_credential = None
                try:
                    profile = DeviceProfile(
                        device_id=str(uuid.uuid4()), name="Tasmota (migriert)",
                        host=os.environ["TASMOTA_HOST"].strip().strip("[]"),
                        port=int(os.environ.get("TASMOTA_PORT", "80")),
                        username=os.environ.get("TASMOTA_USERNAME", "admin"),
                        berry_dir=os.environ.get("TASMOTA_BERRY_DIR", "lan-monitor-berry"),
                        enabled=False, allow_read_tools=False, allow_write_tools=False,
                    )
                    profile.validate()
                    password = os.environ.get("TASMOTA_PASSWORD", "")
                    if password:
                        profile.credential_ref = f"tmt/{profile.device_id}"
                        set_credential(profile.credential_ref, password)
                        new_credential = profile.credential_ref
                    data["devices"] = [asdict(profile)]
                    self._write_unlocked(data)
                    profiles.append(profile)
                except Exception as exc:
                    if new_credential:
                        delete_credential(new_credential)
                    errors.append(f"Alte Einzelgeräte-Konfiguration konnte nicht migriert werden: {exc}")
            return profiles, errors

    def get_settings(self):
        with self._file_lock():
            data = self._read_unlocked()
            return {"capture_raw_data": bool(data.get("capture_raw_data", False))}

    def set_capture_raw_data(self, enabled):
        with self._file_lock():
            data = self._read_unlocked()
            data["capture_raw_data"] = bool(enabled)
            self._write_unlocked(data)

    def upsert(self, profile: DeviceProfile, password: str | None = None):
        profile.validate()
        with self._file_lock():
            data = self._read_unlocked()
            profiles, errors = self._profiles_from_data(data)
            if errors:
                raise ConfigError("Ungültige Geräteprofile verhindern das Speichern: " + "; ".join(errors))
            if any(existing.device_id != profile.device_id and existing.host.casefold() == profile.host.casefold()
                   and existing.port == profile.port for existing in profiles):
                raise ConfigError("Für diesen Host und Port existiert bereits ein Geräteprofil.")
            existing = next((item for item in profiles if item.device_id == profile.device_id), None)
            previous_ref = existing.credential_ref if existing else profile.credential_ref
            new_ref = previous_ref
            if password is not None:
                new_ref = f"tmt/{profile.device_id}/{uuid.uuid4()}" if password else None
            updated = replace(profile, credential_ref=new_ref)
            credential_created = False
            try:
                if password:
                    set_credential(new_ref, password)
                    credential_created = True
                if existing is None:
                    data["devices"].append(asdict(updated))
                else:
                    data["devices"] = [asdict(updated) if item.get("device_id") == profile.device_id else item
                                       for item in data["devices"]]
                self._write_unlocked(data)
            except Exception:
                if credential_created:
                    delete_credential(new_ref)
                raise
        if previous_ref and previous_ref != new_ref:
            delete_credential(previous_ref)
        return updated

    def remove(self, device_id: str):
        with self._file_lock():
            data = self._read_unlocked()
            removed = next((item for item in data["devices"] if item.get("device_id") == device_id), None)
            if removed is None:
                raise ConfigError("Geräteprofil wurde nicht gefunden.")
            data["devices"] = [item for item in data["devices"] if item.get("device_id") != device_id]
            self._write_unlocked(data)
        delete_credential(removed.get("credential_ref"))

    def update(self, device_id: str, **changes):
        with self._file_lock():
            data = self._read_unlocked()
            raw_profile = next((item for item in data["devices"] if item.get("device_id") == device_id), None)
            if raw_profile is None:
                raise ConfigError("Geräteprofil wurde nicht gefunden.")
            profile = DeviceProfile.from_mapping(raw_profile)
            for key, value in changes.items():
                if key not in DeviceProfile.__dataclass_fields__ or key in ("device_id", "credential_ref"):
                    raise ValueError(f"Nicht änderbares Profilfeld: {key}")
                setattr(profile, key, value)
            profile.validate()
            data["devices"] = [asdict(profile) if item.get("device_id") == device_id else item
                               for item in data["devices"]]
            self._write_unlocked(data)
            return profile

    def get(self, device_id: str):
        profiles, errors = self.load()
        if errors:
            # Corrupt rows are isolated, while valid profiles remain usable.
            pass
        for profile in profiles:
            if profile.device_id == device_id:
                return profile
        raise ConfigError(f"Unbekannte Geräte-ID: {device_id}")
