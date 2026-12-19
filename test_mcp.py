import json
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).parent


class McpServerTests(unittest.TestCase):
    """Pruebas de integridad del protocolo MCP (stdio + JSON-RPC)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.proc = subprocess.Popen(
            [sys.executable, str(REPO / "mcp_server.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=str(REPO),
        )

    @classmethod
    def tearDownClass(cls) -> None:
        if cls.proc.poll() is None:
            cls.proc.stdin.close()
            cls.proc.wait(timeout=5)

    def _rpc(self, payload: dict) -> dict:
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        return json.loads(line)

    def test_01_initialize_handshake(self) -> None:
        resp = self._rpc(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "0"},
                },
            }
        )
        self.assertEqual(resp["id"], 1)
        self.assertEqual(resp["result"]["serverInfo"]["name"], "opportunity-brain")
        self.assertIn("tools", resp["result"]["capabilities"])
        # notification: sin respuesta
        self.proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"
        )
        self.proc.stdin.flush()

    def test_02_tools_list(self) -> None:
        resp = self._rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = {t["name"] for t in resp["result"]["tools"]}
        self.assertEqual(
            names,
            {"brain_status", "top_signals", "search_signals", "latest_report", "run_cycle"},
        )
        for tool in resp["result"]["tools"]:
            self.assertIn("inputSchema", tool)
            self.assertTrue(tool["description"])

    def test_03_top_signals_tool(self) -> None:
        resp = self._rpc(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "top_signals", "arguments": {"limit": 3}},
            }
        )
        self.assertFalse(resp["result"]["isError"])
        payload = json.loads(resp["result"]["content"][0]["text"])
        self.assertLessEqual(payload["count"], 3)
        if payload["signals"]:
            self.assertGreaterEqual(payload["signals"][0]["score"], payload["signals"][-1]["score"])

    def test_04_search_signals_tool(self) -> None:
        resp = self._rpc(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "search_signals", "arguments": {"query": "agent", "limit": 5}},
            }
        )
        self.assertFalse(resp["result"]["isError"])
        payload = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(payload["query"], "agent")

    def test_05_unknown_method_error(self) -> None:
        resp = self._rpc({"jsonrpc": "2.0", "id": 99, "method": "no/existe"})
        self.assertEqual(resp["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()
