import base64
import asyncio
import importlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch


class TasmotaMCPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        with patch.dict("os.environ", {"TASMOTA_HOST": "127.0.0.1",
                                      "TASMOTA_BERRY_DIR": cls.directory.name}):
            cls.mcp = importlib.import_module("tasmota_management_tool.tasmota_mcp")

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_binary_read(self):
        content = b"\x00\xffABC"
        with patch.object(self.mcp, "_write_call_event"), \
             patch.object(self.mcp.client, "read_device_file", return_value=content):
            result = self.mcp.ufs_read_base64("test.tapp")
        self.assertEqual(base64.b64decode(result["base64"]), content)
        self.assertEqual(result["bytes"], len(content))

    def test_empty_and_hidden_listings(self):
        self.assertEqual(self.mcp.client._find_ufs_listing({"UfsList": "Done"}), [])
        self.assertIsNone(self.mcp.client._find_ufs_listing({"unexpected": "Done"}))
        with patch.object(self.mcp, "_write_call_event"), \
             patch.object(self.mcp.client, "command", return_value={"UfsList": []}) as command:
            self.assertEqual(self.mcp.ufs_list(include_hidden=True), [])
            command.assert_called_once_with("UfsList2")

    def test_delete_requires_confirmation_and_verifies_removal(self):
        with patch.object(self.mcp, "_write_call_event"), \
             patch.object(self.mcp.client, "_request") as request:
            with self.assertRaises(ValueError):
                self.mcp.ufs_delete("test.be")
            request.assert_not_called()
            with patch.object(self.mcp, "ufs_list", side_effect=[[{"name": "test.be"}], []]):
                self.assertTrue(self.mcp.ufs_delete("test.be", confirm=True)["deleted"])
                request.assert_called_once_with("/ufsd?delete=%2Ftest.be")
            with patch.object(self.mcp, "ufs_list",
                              side_effect=[[{"name": "test.be"}], [{"name": "test.be"}]]):
                with self.assertRaises(RuntimeError):
                    self.mcp.ufs_delete("test.be", confirm=True)

    def test_middleware_logs_request_response_and_redacts_passwords(self):
        from mcp.types import CallToolResult, TextContent

        ctx = SimpleNamespace(method="tools/call", request_id=7,
                              params={"name": "berry_run", "arguments": {"code": "print(1)"}})
        result = CallToolResult(content=[TextContent(type="text", text='{"Password":"hidden","value":42}')])

        async def call_next(context):
            self.assertIs(context, ctx)
            return result

        with patch.object(self.mcp.client, "password", "hidden"), \
             patch.object(self.mcp, "_write_call_event") as log:
            self.assertIs(asyncio.run(self.mcp._log_mcp_request(ctx, call_next)), result)
        request, response = [call.args[0] for call in log.call_args_list]
        self.assertEqual(request["request"]["params"]["arguments"]["code"], "print(1)")
        self.assertEqual(response["call_id"], request["call_id"])
        self.assertIn("42", response["response"]["content"][0]["text"])
        self.assertNotIn("hidden", str(response))

    def test_middleware_logs_errors(self):
        ctx = SimpleNamespace(method="tools/call", request_id=8, params={})

        async def call_next(_context):
            raise ValueError("request failed")

        with patch.object(self.mcp, "_write_call_event") as log:
            with self.assertRaisesRegex(ValueError, "request failed"):
                asyncio.run(self.mcp._log_mcp_request(ctx, call_next))
        self.assertEqual(log.call_args_list[-1].args[0]["error"], "request failed")


if __name__ == "__main__":
    unittest.main()
