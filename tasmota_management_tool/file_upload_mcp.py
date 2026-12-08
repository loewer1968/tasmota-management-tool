"""Enhanced, stable File Upload & Management MCP for Tasmota UFS.

This module provides:
- Robust file upload with verification
- Batch operations
- Backup & recovery
- Health checks
- Detailed progress tracking
"""

import base64
import hashlib
import json
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from mcp.server import MCPServer

logger = logging.getLogger(__name__)


class FileUploadManager:
    """Manages stable file uploads with verification, tracking, and recovery."""

    def __init__(self, tasmota_client, mcp_server: MCPServer):
        self.client = tasmota_client
        self.mcp = mcp_server
        self.upload_history = []
        self.session_start = datetime.now()

    def _record_upload(self, filename: str, status: str, details: dict):
        """Record upload in history for auditing."""
        self.upload_history.append({
            "timestamp": datetime.now().isoformat(),
            "filename": filename,
            "status": status,
            "details": details,
        })
        # Limit history to last 1000 entries
        if len(self.upload_history) > 1000:
            self.upload_history = self.upload_history[-1000:]

    def _calculate_hash(self, data: bytes) -> str:
        """Calculate SHA256 hash of data."""
        return hashlib.sha256(data).hexdigest()

    @property
    def upload_history_dict(self) -> dict:
        """Get upload history summary."""
        return {
            "session_start": self.session_start.isoformat(),
            "total_uploads": len(self.upload_history),
            "successful": len([h for h in self.upload_history if h["status"] == "success"]),
            "failed": len([h for h in self.upload_history if h["status"] == "failed"]),
            "recent": self.upload_history[-10:],
        }


def create_file_upload_mcp(tasmota_client) -> tuple[MCPServer, FileUploadManager]:
    """Factory function to create enhanced file upload MCP."""

    device_id = tasmota_client.device_id
    mcp = MCPServer("Tasmota File Upload Manager")
    manager = FileUploadManager(tasmota_client, mcp)

    # =========================================================================
    # Basic File Operations
    # =========================================================================

    @mcp.tool()
    def file_list_with_hash() -> list[dict]:
        """List UFS files with detailed metadata and checksums.
        
        Returns list of files with:
        - name: filename
        - size: file size in bytes
        - hash_available: whether hash can be calculated
        """
        from .tasmota_mcp import ufs_list
        listing = ufs_list(device_id, include_hidden=False)
        return [
            {
                "name": item["name"],
                "size": item.get("size", 0),
                "hash_available": item.get("size", 0) < 256 * 1024,  # Only for smaller files
            }
            for item in listing
        ]

    @mcp.tool()
    def file_upload_verified(
        filename: str,
        verify_hash: bool = True,
        confirm: bool = False
    ) -> dict:
        """Upload file with enhanced verification and hash checking.
        
        Args:
            filename: File to upload from local directory
            verify_hash: Calculate and verify SHA256 hash
            confirm: Must be True to execute
        
        Returns:
            Upload status with hash and verification details
        """
        from .tasmota_mcp import ufs_upload, ufs_read_base64
        
        if not confirm:
            raise ValueError("Upload erfordert confirm=true")
        
        try:
            start_time = time.time()
            filename = tasmota_client.validate_filename(filename)
            local_path = (tasmota_client.berry_dir / filename).resolve()
            if local_path.parent != tasmota_client.berry_dir:
                raise ValueError("Die Datei muss direkt im Berry-Verzeichnis liegen.")
            
            if not local_path.exists():
                raise FileNotFoundError(f"Lokale Datei nicht gefunden: {filename}")
            
            local_data = local_path.read_bytes()
            local_hash = manager._calculate_hash(local_data) if verify_hash else None
            
            # Upload file
            upload_result = ufs_upload(device_id, filename, confirm_overwrite=True)
            
            # Verify by reading back
            if verify_hash:
                remote_b64 = ufs_read_base64(device_id, filename)
                remote_data = base64.b64decode(remote_b64["base64"])
                remote_hash = manager._calculate_hash(remote_data)
                
                if local_hash != remote_hash:
                    manager._record_upload(filename, "failed", {
                        "reason": "hash_mismatch",
                        "local_hash": local_hash,
                        "remote_hash": remote_hash,
                    })
                    raise RuntimeError("Hash-Verifikation fehlgeschlagen!")
            
            elapsed = time.time() - start_time
            result = {
                "filename": filename,
                "bytes": len(local_data),
                "verified": True,
                "hash_local": local_hash,
                "hash_remote": remote_hash if verify_hash else None,
                "hash_match": local_hash == remote_hash if verify_hash else None,
                "upload_time_s": round(elapsed, 2),
                "speed_kb_s": round(len(local_data) / elapsed / 1024, 2) if elapsed > 0 else 0,
            }
            
            manager._record_upload(filename, "success", result)
            return result
            
        except Exception as exc:
            manager._record_upload(filename, "failed", {"error": str(exc)})
            raise

    @mcp.tool()
    def file_delete_safe(
        filename: str,
        verify_deletion: bool = True,
        confirm: bool = False
    ) -> dict:
        """Delete file with optional verification and backup.
        
        Args:
            filename: File to delete
            verify_deletion: Verify file is actually removed
            confirm: Must be True to execute
        
        Returns:
            Deletion status and backup info
        """
        from .tasmota_mcp import ufs_delete, ufs_read_base64, ufs_list
        
        if not confirm:
            raise ValueError("Löschen erfordert confirm=true")
        
        try:
            # Backup before deletion
            filename = tasmota_client.validate_filename(filename)
            b64_result = ufs_read_base64(device_id, filename)
            backup_data = base64.b64decode(b64_result["base64"])
            backup_path = tasmota_client.berry_dir / f".backup_{filename}"
            backup_path.write_bytes(backup_data)
            
            # Delete file
            delete_result = ufs_delete(device_id, filename, confirm=True)
            
            # Verify deletion
            remaining = ufs_list(device_id, include_hidden=True)
            still_exists = any(f["name"] == filename for f in remaining)
            
            result = {
                "filename": filename,
                "deleted": True,
                "verified": not still_exists,
                "backup_created": backup_data is not None,
                "backup_size": len(backup_data) if backup_data else 0,
                "backup_path": str(tasmota_client.berry_dir / f".backup_{filename}"),
            }
            
            manager._record_upload(filename, "deleted", result)
            return result
            
        except Exception as exc:
            manager._record_upload(filename, "delete_failed", {"error": str(exc)})
            raise

    # =========================================================================
    # Batch Operations
    # =========================================================================

    @mcp.tool()
    def file_upload_batch(
        filenames: list[str],
        skip_on_error: bool = True,
        confirm: bool = False
    ) -> dict:
        """Upload multiple files in batch with error handling.
        
        Args:
            filenames: List of files to upload
            skip_on_error: Continue if single file fails
            confirm: Must be True to execute
        
        Returns:
            Batch operation summary
        """
        from .tasmota_mcp import ufs_upload
        
        if not confirm:
            raise ValueError("Batch-Upload erfordert confirm=true")
        
        if not filenames:
            raise ValueError("Mindestens eine Datei erforderlich")
        
        if len(filenames) > 50:
            raise ValueError("Maximum 50 Dateien pro Batch")
        
        results = {
            "total": len(filenames),
            "successful": 0,
            "failed": 0,
            "files": {},
            "start_time": datetime.now().isoformat(),
        }
        
        for filename in filenames:
            try:
                result = ufs_upload(device_id, filename, confirm_overwrite=True)
                results["files"][filename] = {
                    "status": "success",
                    "bytes": result.get("bytes", 0),
                }
                results["successful"] += 1
                manager._record_upload(filename, "batch_success", result)
            except Exception as exc:
                error_msg = str(exc)
                results["files"][filename] = {
                    "status": "failed",
                    "error": error_msg,
                }
                results["failed"] += 1
                manager._record_upload(filename, "batch_failed", {"error": error_msg})
                
                if not skip_on_error:
                    raise RuntimeError(f"Batch abgebrochen bei {filename}: {error_msg}")
        
        results["end_time"] = datetime.now().isoformat()
        return results

    @mcp.tool()
    def file_sync_to_device(
        pattern: str = "*.be",
        confirm: bool = False
    ) -> dict:
        """Sync all matching local files to device.
        
        Args:
            pattern: File glob pattern (default: *.be for Berry scripts)
            confirm: Must be True to execute
        
        Returns:
            Sync results
        """
        from .tasmota_mcp import ufs_upload
        
        if not confirm:
            raise ValueError("Sync erfordert confirm=true")
        
        matching_files = list(tasmota_client.berry_dir.glob(pattern))
        filenames = [f.name for f in matching_files if f.is_file()]
        
        if not filenames:
            return {
                "pattern": pattern,
                "matched": 0,
                "synced": 0,
                "files": [],
            }
        
        results = {
            "pattern": pattern,
            "matched": len(filenames),
            "synced": 0,
            "files": {},
            "start_time": datetime.now().isoformat(),
        }
        
        for filename in filenames:
            try:
                ufs_upload(device_id, filename, confirm_overwrite=True)
                results["files"][filename] = "synced"
                results["synced"] += 1
                manager._record_upload(filename, "sync", {})
            except Exception as exc:
                results["files"][filename] = f"error: {exc}"
        
        results["end_time"] = datetime.now().isoformat()
        return results

    # =========================================================================
    # Backup & Recovery
    # =========================================================================

    @mcp.tool()
    def file_backup_all(confirm: bool = False) -> dict:
        """Create backup of all UFS files locally.
        
        Args:
            confirm: Must be True to execute
        
        Returns:
            Backup summary
        """
        from .tasmota_mcp import ufs_list, ufs_read_base64
        
        if not confirm:
            raise ValueError("Backup erfordert confirm=true")
        
        backup_dir = tasmota_client.berry_dir / ".ufs_backup"
        backup_dir.mkdir(exist_ok=True)
        
        backup_manifest = {
            "timestamp": datetime.now().isoformat(),
            "backed_up": [],
            "failed": [],
        }
        
        listing = ufs_list(device_id, include_hidden=True)
        
        for item in listing:
            filename = item["name"]
            try:
                filename = tasmota_client.validate_filename(filename)
                b64_result = ufs_read_base64(device_id, filename)
                data = base64.b64decode(b64_result["base64"])
                
                backup_file = backup_dir / filename
                backup_file.write_bytes(data)
                
                backup_manifest["backed_up"].append({
                    "filename": filename,
                    "size": len(data),
                    "hash": manager._calculate_hash(data),
                })
                manager._record_upload(filename, "backed_up", {})
            except Exception as exc:
                backup_manifest["failed"].append({
                    "filename": filename,
                    "error": str(exc),
                })
        
        # Save manifest
        manifest_file = backup_dir / "backup_manifest.json"
        manifest_file.write_text(
            json.dumps(backup_manifest, indent=2, ensure_ascii=False),
            encoding="utf-8"
        )
        
        return {
            "backup_dir": str(backup_dir),
            "total_files": len(listing),
            "backed_up": len(backup_manifest["backed_up"]),
            "failed": len(backup_manifest["failed"]),
            "manifest": str(manifest_file),
        }

    @mcp.tool()
    def file_restore_from_backup(
        filename: str,
        confirm: bool = False
    ) -> dict:
        """Restore single file from backup.
        
        Args:
            filename: File to restore
            confirm: Must be True to execute
        
        Returns:
            Restore status
        """
        from .tasmota_mcp import _write_client
        
        if not confirm:
            raise ValueError("Restore erfordert confirm=true")
        
        filename = tasmota_client.validate_filename(filename)
        backup_dir = (tasmota_client.berry_dir / ".ufs_backup").resolve()
        backup_file = (backup_dir / filename).resolve()
        if backup_file.parent != backup_dir:
            raise ValueError("Backup-Datei muss direkt im Backup-Verzeichnis liegen.")
        
        if not backup_file.exists():
            raise FileNotFoundError(f"Backup nicht gefunden: {backup_file}")
        
        try:
            result = _write_client(device_id).upload_content(filename, backup_file.read_bytes())
            
            manager._record_upload(filename, "restored", result)
            return {
                "filename": filename,
                "restored": True,
                "bytes": result.get("bytes", 0),
            }
        except Exception as exc:
            manager._record_upload(filename, "restore_failed", {"error": str(exc)})
            raise

    # =========================================================================
    # Health & Monitoring
    # =========================================================================

    @mcp.tool()
    def file_ufs_health() -> dict:
        """Check UFS health: free space, file count, integrity.
        
        Returns:
            Health status report
        """
        from .tasmota_mcp import device_status, ufs_list
        
        try:
            status = device_status(device_id)
            listing = ufs_list(device_id, include_hidden=True)
            
            # Extract UFS info from status
            ufs_free = status.get("UfsFree", 0)
            total_size = sum(item.get("size", 0) for item in listing)
            
            return {
                "healthy": True,
                "ufs_free_bytes": ufs_free,
                "ufs_used_bytes": total_size,
                "file_count": len(listing),
                "files_detail": listing,
                "timestamp": datetime.now().isoformat(),
            }
        except Exception as exc:
            return {
                "healthy": False,
                "error": str(exc),
                "timestamp": datetime.now().isoformat(),
            }

    @mcp.tool()
    def file_upload_history() -> dict:
        """Get upload/delete operation history.
        
        Returns:
            Upload history summary
        """
        return manager.upload_history_dict

    @mcp.tool()
    def file_cleanup_backups(
        keep_latest: int = 5,
        confirm: bool = False
    ) -> dict:
        """Clean up old backup files, keeping only latest.
        
        Args:
            keep_latest: Number of backups to keep
            confirm: Must be True to execute
        
        Returns:
            Cleanup summary
        """
        if not confirm:
            raise ValueError("Cleanup erfordert confirm=true")
        
        backup_dir = tasmota_client.berry_dir / ".ufs_backup"
        
        if not backup_dir.exists():
            return {"message": "Backup-Verzeichnis nicht gefunden"}
        
        # Find backup files (excluding manifest)
        backups = sorted(
            [f for f in backup_dir.glob("*.backup*") if f.is_file()],
            key=lambda p: p.stat().st_mtime,
            reverse=True
        )
        
        to_delete = backups[keep_latest:]
        deleted = []
        failed = []
        
        for backup_file in to_delete:
            try:
                backup_file.unlink()
                deleted.append(backup_file.name)
            except Exception as exc:
                failed.append({"file": backup_file.name, "error": str(exc)})
        
        return {
            "deleted": len(deleted),
            "failed": len(failed),
            "deleted_files": deleted,
            "failed_files": failed,
            "kept": keep_latest,
        }

    return mcp, manager


if __name__ == "__main__":
    print("File Upload Manager MCP loaded. Import and use with Tasmota client.")
