"""HTTP client bound to a single Tasmota device profile."""

from __future__ import annotations

import base64
import http.client
import json
import mimetypes
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from threading import Lock, RLock

from .device_config import DeviceProfile, get_credential


MAX_FILENAME = 31
MAX_UFS_PATH = 48
MAX_UPLOAD_BYTES = 256 * 1024


class TasmotaClient:
    def __init__(self, profile: DeviceProfile, project_root: str | Path, password_override=None,
                 direct_connection=False):
        self.profile = profile
        self.device_id = profile.device_id
        self.name = profile.name
        self.host = profile.host
        self.port = profile.port
        self.username = profile.username
        self.password = password_override if password_override is not None else get_credential(profile.credential_ref)
        berry_path = Path(profile.berry_dir).expanduser()
        if not berry_path.is_absolute():
            berry_path = Path(project_root) / berry_path
        self.berry_dir = berry_path.resolve()
        self.console_index = 0
        self.console_lock = Lock()
        self.ufs_lock = RLock()
        host_for_url = f"[{self.host}]" if ":" in self.host else self.host
        self.base_url = f"http://{host_for_url}:{self.port}"
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) if direct_connection else None
        self.headers = {
            "User-Agent": "Tasmota-Management-Tool-MCP/0.2",
            "Referer": f"http://{host_for_url}/",
        }
        if self.password:
            token = base64.b64encode(f"{self.username}:{self.password}".encode("utf-8")).decode("ascii")
            self.headers["Authorization"] = "Basic " + token

    def _request(self, path, *, data=None, headers=None, timeout=15):
        with self.ufs_lock:
            return self._request_locked(path, data=data, headers=headers, timeout=timeout)

    def _request_locked(self, path, *, data=None, headers=None, timeout=15):
        url = self.base_url + path
        if path.startswith(("/cm?", "/cs?")) and self.password:
            separator = "&" if "?" in path else "?"
            url += separator + urllib.parse.urlencode({"user": self.username, "password": self.password})
        request_headers = dict(self.headers)
        if headers:
            request_headers.update(headers)
        request = urllib.request.Request(url, data=data, headers=request_headers)
        try:
            open_request = self.opener.open if self.opener else urllib.request.urlopen
            with open_request(request, timeout=timeout) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:500]
            if self.password:
                body = body.replace(self.password, "[redacted]")
            raise RuntimeError(f"Tasmota HTTP {exc.code}: {body}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Tasmota {self.name} ({self.host}:{self.port}) nicht erreichbar: {exc.reason}") from exc
        except (http.client.RemoteDisconnected, ConnectionError) as exc:
            raise RuntimeError(
                f"Tasmota {self.name} ({self.host}:{self.port}) hat die HTTP-Verbindung geschlossen. "
                "Prüfe Geräte-IP, Webserver-Port und Passwort."
            ) from exc

    def command(self, command, *, timeout=15):
        path = "/cm?" + urllib.parse.urlencode({"cmnd": command})
        _, body = self._request(path, timeout=timeout)
        try:
            return json.loads(body.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            return {"response": body.decode("utf-8", errors="replace")}

    def probe(self):
        return self.command("Status 0")

    @staticmethod
    def find_ufs_listing(payload):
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
                listing = TasmotaClient.find_ufs_listing(value)
                if listing is not None:
                    return listing
        return None

    @staticmethod
    def validate_filename(filename):
        if not isinstance(filename, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,31}", filename) or filename in (".", ".."):
            raise ValueError("Der Dateiname darf nur Buchstaben, Ziffern, Punkt, Bindestrich und Unterstrich enthalten.")
        return filename

    @classmethod
    def validate_ufs_path(cls, path, *, allow_root=False):
        if not isinstance(path, str) or "\\" in path:
            raise ValueError("UFS-Pfad muss ein Pfad mit Schrägstrichen sein.")
        if path in ("", "/"):
            if allow_root:
                return "/"
            raise ValueError("Ein Dateiname oder Verzeichnis ist erforderlich.")
        relative = path[1:] if path.startswith("/") else path
        parts = relative.split("/")
        if not parts or any(not part for part in parts):
            raise ValueError("UFS-Pfad enthält ein leeres Pfadsegment.")
        for part in parts:
            cls.validate_filename(part)
        result = "/" + "/".join(parts)
        if len(result.encode("utf-8")) > MAX_UFS_PATH:
            raise ValueError(f"UFS-Pfad darf höchstens {MAX_UFS_PATH} Bytes lang sein.")
        return result

    def list_directory(self, directory="/", *, include_hidden=False):
        directory = self.validate_ufs_path(directory, allow_root=True)
        command = "UfsList2" if include_hidden else "UfsList"
        if directory != "/":
            command += " " + directory
        with self.ufs_lock:
            if directory != "/":
                self._open_ufs_directory(directory)
            listing = self.find_ufs_listing(self.command(command))
        if listing is None:
            raise RuntimeError("Tasmota lieferte keine UfsList-Antwort. Prüfe Firmware, Webserver-Zugang und UFS.")
        return listing

    def _open_ufs_directory(self, directory):
        manager_url = "/ufsd"
        if directory != "/":
            manager_url += "?" + urllib.parse.urlencode({"download": directory})
        _, page = self._request(manager_url, timeout=15)
        if directory != "/" and f": {directory}</p>".encode("utf-8") not in page:
            raise RuntimeError(f"UFS-Verzeichnis {directory} ist nicht erreichbar; zuerst mit ufs_mkdir anlegen.")

    def _berry_path_bool(self, operation, path):
        response = self.command(f"Br import path; return str(path.{operation}({json.dumps(path)}))")
        value = response.get("Br")
        if isinstance(value, str) and value.lower() in ("true", "false", "nil"):
            return value.lower() == "true"
        raise RuntimeError(f"Verzeichnisprüfung fehlgeschlagen: {response}")

    def create_directory(self, directory):
        directory = self.validate_ufs_path(directory)
        current = ""
        created = []
        with self.ufs_lock:
            for part in directory.lstrip("/").split("/"):
                current += "/" + part
                if self._berry_path_bool("isdir", current):
                    continue
                if self._berry_path_bool("exists", current):
                    raise ValueError(f"UFS-Pfad ist kein Verzeichnis: {current}")
                if not self._berry_path_bool("mkdir", current):
                    raise RuntimeError(f"UFS-Verzeichnis konnte nicht erstellt werden: {current}")
                if not self._berry_path_bool("isdir", current):
                    raise RuntimeError(f"UFS-Verzeichnis konnte nicht überprüft werden: {current}")
                created.append(current)
        return {"directory": directory, "created": created}

    def read_device_file(self, filename):
        filename = self.validate_ufs_path(filename)
        path = "/ufsd?" + urllib.parse.urlencode({"download": filename})
        _, body = self._request(path, timeout=20)
        return body

    def local_berry_files(self, directory=""):
        relative = self.validate_ufs_path(directory, allow_root=True).lstrip("/")
        root = (self.berry_dir / relative).resolve(strict=True)
        if not root.is_relative_to(self.berry_dir) or not root.is_dir():
            raise ValueError("Verzeichnis muss innerhalb des konfigurierten Berry-Verzeichnisses liegen.")
        files = []
        for path in sorted(root.iterdir(), key=lambda item: item.name.casefold()):
            if path.is_file():
                try:
                    self.validate_filename(path.name)
                    if path.resolve(strict=True).is_relative_to(self.berry_dir):
                        files.append({"name": path.name, "size": path.stat().st_size})
                except ValueError:
                    continue
        return files

    def upload_local_file(self, filename, remote_path=None):
        local_path = self.validate_ufs_path(filename).lstrip("/")
        path = (self.berry_dir / local_path).resolve(strict=True)
        if not path.is_relative_to(self.berry_dir) or not path.is_file():
            raise ValueError("Die Datei muss innerhalb des konfigurierten Berry-Verzeichnisses liegen.")
        if path.stat().st_size > MAX_UPLOAD_BYTES:
            raise ValueError(f"Datei überschreitet das Upload-Limit von {MAX_UPLOAD_BYTES} Bytes.")
        return self.upload_content(remote_path if remote_path is not None else filename, path.read_bytes())

    def upload_content(self, filename, content):
        target = self.validate_ufs_path(filename)
        directory, _, basename = target.rpartition("/")
        directory = directory or "/"
        if len(content) > MAX_UPLOAD_BYTES:
            raise ValueError(f"Datei überschreitet das Upload-Limit von {MAX_UPLOAD_BYTES} Bytes.")
        with self.ufs_lock:
            self._open_ufs_directory(directory)
            boundary = "----TasmotaManagementTool" + str(__import__("time").time_ns())
            mime = mimetypes.guess_type(basename)[0] or "application/octet-stream"
            body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"ufsu\"; filename=\"{basename}\"\r\n"
                    f"Content-Type: {mime}\r\n\r\n").encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("ascii")
            query = urllib.parse.urlencode({"fsz": str(len(content))})
            _, response = self._request(f"/ufsu?{query}", data=body,
                                        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}, timeout=30)
            if self.read_device_file(target) != content:
                raise RuntimeError(f"Upload von {target} fehlgeschlagen: Rückleseinhalt stimmt nicht überein.")
        return {"filename": filename, "bytes": len(content), "verified": True,
                "device_response": response.decode("utf-8", errors="replace")[:300]}
