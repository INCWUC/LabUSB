"""HTTP API is private to the local browser session."""
import asyncio
import http.client
import json
import unittest
from unittest.mock import Mock

from labusb.control import Control
from labusb.panel import Panel


class PanelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hw = Mock(capture=False)
        self.hw.scan.return_value = []
        self.panel = Panel(Control(self.hw, port=0))
        self.panel.start()
        self.addAsyncCleanup(self.panel.close)

    def post(self, secret, origin):
        connection = http.client.HTTPConnection(self.panel.host, timeout=5)
        try:
            connection.request("POST", "/control", '{"action":"scan"}',
                               {"X-LabUSB": secret, "Origin": origin, "Content-Type": "application/json"})
            result = connection.getresponse()
            return result.status, json.loads(result.read())
        finally:
            connection.close()

    async def test_console_only_serves_local_authorized_requests(self):
        local = "http://" + self.panel.host
        self.assertEqual(self.panel.server_address[0], "127.0.0.1")
        for secret, origin in (("", local), (self.panel.secret, "https://example.org")):
            code, _ = await asyncio.to_thread(self.post, secret, origin)
            self.assertEqual(code, 403)
        self.hw.scan.assert_not_called()
        code, result = await asyncio.to_thread(self.post, self.panel.secret, local)
        self.assertEqual(code, 200)
        self.assertEqual(result["devices"], [])
        self.hw.scan.assert_called_once()
