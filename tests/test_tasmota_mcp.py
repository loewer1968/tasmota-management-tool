import asyncio
import base64
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from mcp.server.mcpserver.exceptions import UnexpectedToolError

from tasmota_management_tool import mcp_call_log, network_scan, tasmota_mcp
from tasmota_management_tool.device_config import ConfigError, DeviceConfigStore, DeviceProfile
from tasmota_management_tool.device_registry import DeviceRegistry
from tasmota_management_tool.file_upload_mcp import create_file_upload_mcp
from tasmota_management_tool.tasmota_client import TasmotaClient


class TasmotaMCPTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.store = DeviceConfigStore(self.root / "devices.conf")
        self.profile = DeviceProfile(
            device_id="device-a", name="A", host="192.0.2.1",
            berry_dir=str(self.root), enabled=True, active=True,
            allow_read_tools=True, allow_write_tools=True,
        )
        self.store.upsert(self.profile)
        self.registry = DeviceRegistry(self.store, self.root)
        for name, value in (("CONFIG_STORE", self.store), ("REGISTRY", self.registry)):
            patcher = patch.object(tasmota_mcp, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(tasmota_mcp, "write_event")
        self.events = patcher.start()
        self.addCleanup(patcher.stop)

    def test_device_id_is_required_and_permissions_are_per_device(self):
        with self.assertRaises(TypeError):
            tasmota_mcp.device_status()
        self.store.upsert(DeviceProfile(
            device_id="device-b", name="B", host="192.0.2.2",
            enabled=True, active=True, allow_read_tools=False,
        ))
        with self.assertRaises(PermissionError):
            tasmota_mcp.device_status("device-b")
        with patch.object(TasmotaClient, "command", return_value={"Status": "A"}) as command:
            self.assertEqual(tasmota_mcp.device_status("device-a"), {"Status": "A"})
            command.assert_called_once_with("Status 0")

    def test_confirmation_and_active_state_enforced(self):
        with self.assertRaises(ValueError):
            tasmota_mcp.tasmota_device_set_permissions("device-a", allow_write_tools=True)
        with self.assertRaises(ValueError):
            tasmota_mcp.tasmota_device_set_active("device-a", active=True)
        tasmota_mcp.tasmota_device_set_active("device-a", active=False)
        with self.assertRaises(ConfigError):
            tasmota_mcp.device_status("device-a")

    def test_binary_read_and_ufs_list(self):
        content = b"\x00\xffABC"
        with patch.object(TasmotaClient, "read_device_file", return_value=content):
            result = tasmota_mcp.ufs_read_base64("device-a", "test.tapp")
        self.assertEqual(base64.b64decode(result["base64"]), content)
        self.assertEqual(result["bytes"], len(content))
        self.assertEqual(TasmotaClient.find_ufs_listing({"UfsList": "Done"}), [])
        self.assertIsNone(TasmotaClient.find_ufs_listing({"unexpected": "Done"}))
        with patch.object(TasmotaClient, "command", return_value={"UfsList": []}) as command:
            self.assertEqual(tasmota_mcp.ufs_list("device-a", include_hidden=True), [])
            command.assert_called_once_with("UfsList2")

    def test_delete_requires_confirmation_and_verifies_removal(self):
        with patch.object(TasmotaClient, "_request") as request:
            with self.assertRaises(ValueError):
                tasmota_mcp.ufs_delete("device-a", "test.be")
            request.assert_not_called()
            with patch.object(TasmotaClient, "command", side_effect=[
                {"UfsList": [["/test.be", "", 4]]}, {"UfsList": []}
            ]):
                self.assertTrue(tasmota_mcp.ufs_delete("device-a", "test.be", confirm=True)["deleted"])
                request.assert_called_once_with("/ufsd?delete=%2Ftest.be")
            with patch.object(TasmotaClient, "command", return_value={"UfsList": [["/test.be", "", 4]]}):
                with self.assertRaises(RuntimeError):
                    tasmota_mcp.ufs_delete("device-a", "test.be", confirm=True)

    def test_upload_verifies_exact_bytes_and_blocks_unauthorized_writes(self):
        (self.root / "test.be").write_bytes(b"print(1)")
        with patch.object(TasmotaClient, "_request", side_effect=[(200, b""), (200, b"OK")]), \
             patch.object(TasmotaClient, "read_device_file", return_value=b"print(1)"):
            result = tasmota_mcp.ufs_upload("device-a", "test.be", confirm_overwrite=True)
        self.assertTrue(result["verified"])
        self.store.update("device-a", allow_write_tools=False)
        with self.assertRaises(PermissionError):
            tasmota_mcp.ufs_upload("device-a", "test.be", confirm_overwrite=True)
        with self.assertRaises(ValueError):
            TasmotaClient.validate_filename("../test.be")

    def test_tool_logging_records_results_and_errors(self):
        with patch.object(TasmotaClient, "command", return_value={"Status": "ok"}):
            tasmota_mcp.device_status("device-a")
        phases = [call.args[1] for call in self.events.call_args_list]
        self.assertEqual(phases, ["start", "send", "receive", "done"])
        self.events.reset_mock()
        with patch.object(TasmotaClient, "command", side_effect=RuntimeError("offline")):
            with self.assertRaisesRegex(RuntimeError, "offline"):
                tasmota_mcp.device_status("device-a")
        self.assertEqual(self.events.call_args_list[-1].args[1], "error")

    def test_raw_log_is_opt_in_and_password_is_redacted(self):
        with patch.object(mcp_call_log, "_STORE", self.store), \
             patch.object(mcp_call_log, "CALL_LOG_PATH", self.root / "calls.jsonl"), \
             patch.object(mcp_call_log, "get_credential", return_value="secret-value"):
            mcp_call_log.write_event("1", "send", tool="test", device_id="device-a",
                                     payload={"password": "other", "value": "secret-value"})
            self.store.set_capture_raw_data(True)
            mcp_call_log.write_event("2", "send", tool="test", device_id="device-a",
                                     payload={"password": "other", "value": "secret-value",
                                              "json": '{"passwd":"embedded-secret"}'})
        first, second = [json.loads(line) for line in (self.root / "calls.jsonl").read_text(
            encoding="utf-8").splitlines()]
        self.assertNotIn("raw", first)
        self.assertIn("raw", second)
        self.assertNotIn("secret-value", str(second))
        self.assertNotIn("other", str(second))
        self.assertNotIn("embedded-secret", str(second))

    def test_password_change_rollback_preserves_old_credential(self):
        credentials = {}
        def set_password(ref, password):
            credentials[ref] = password
        def delete_password(ref):
            credentials.pop(ref, None)
        with patch("tasmota_management_tool.device_config.set_credential", side_effect=set_password), \
             patch("tasmota_management_tool.device_config.delete_credential", side_effect=delete_password):
            saved = self.store.upsert(self.profile, password="original")
            old_ref = saved.credential_ref
            with patch.object(self.store, "_write_unlocked", side_effect=ConfigError("write failed")):
                with self.assertRaises(ConfigError):
                    self.store.upsert(saved, password="replacement")
            self.assertEqual(credentials, {old_ref: "original"})
            self.assertEqual(self.store.get("device-a").credential_ref, old_ref)

    def test_experimental_restore_preserves_local_file_and_uses_device_permissions(self):
        (self.root / ".ufs_backup").mkdir()
        (self.root / ".ufs_backup" / "test.be").write_bytes(b"backup")
        (self.root / "test.be").write_bytes(b"local original")
        client = TasmotaClient(self.profile, self.root)
        server, _ = create_file_upload_mcp(client)
        upload = Mock(return_value={"bytes": 6})
        with patch.object(tasmota_mcp, "_write_client", return_value=SimpleNamespace(upload_content=upload)) as access:
            result = asyncio.run(server.call_tool(
                "file_restore_from_backup", {"filename": "test.be", "confirm": True}
            ))
        self.assertFalse(result.is_error, result)
        access.assert_called_once_with("device-a")
        upload.assert_called_once_with("test.be", b"backup")
        self.assertEqual((self.root / "test.be").read_bytes(), b"local original")

    def test_experimental_delete_stops_if_backup_fails(self):
        client = TasmotaClient(self.profile, self.root)
        server, _ = create_file_upload_mcp(client)
        with patch.object(tasmota_mcp, "ufs_read_base64", side_effect=RuntimeError("backup failed")), \
             patch.object(tasmota_mcp, "ufs_delete") as delete:
            with self.assertRaises(UnexpectedToolError) as error:
                asyncio.run(server.call_tool(
                    "file_delete_safe", {"filename": "test.be", "confirm": True}
                ))
        self.assertEqual(str(error.exception.__cause__), "backup failed")
        delete.assert_not_called()

    def test_scan_adds_new_devices_inactive_and_preserves_existing_flags(self):
        def scan(host, port, timeout, root):
            if host.endswith(".1") or host.endswith(".2"):
                return {"host": host, "port": port, "name": "Found", "hardware_type": "ESP32",
                        "firmware_version": "1", "setup_summary": "GPIO"}
            return None
        self.store.update("device-a", host="192.168.168.1", comment="keep")
        with patch.object(network_scan, "NETWORK_END", 3), patch.object(network_scan, "_scan_host", side_effect=scan):
            result = network_scan.scan_tasmota_network(self.store, self.root)
        self.assertEqual((result["scanned"], result["found"], result["added"]), (3, 2, 1))
        profiles, errors = self.store.load()
        self.assertEqual(errors, [])
        known = next(p for p in profiles if p.device_id == "device-a")
        new = next(p for p in profiles if p.device_id != "device-a")
        self.assertEqual(known.comment, "keep")
        self.assertTrue(known.allow_write_tools)
        self.assertFalse(new.active)
        self.assertFalse(new.enabled)
        self.assertFalse(new.allow_write_tools)


if __name__ == "__main__":
    unittest.main()
