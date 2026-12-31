"""Control-plane tests with simulated attachments and loopback-only listeners."""
import asyncio
import socket
import unittest
from contextlib import suppress
from dataclasses import replace
from unittest.mock import AsyncMock, Mock, patch

from labusb.control import Control, lan_address, route_to
from labusb.model import Device
from labusb.server import bus_id


HOST = "127.0.0.1"
PC = "192.168.7.25"
OTHER_PC = "192.168.7.26"
A = Device("port-a", "Sensor", 0x1234, 0xABCD, 0x0100, 3, 0, 0, 0, 1, 1, ((255, 1, 2),))
B = replace(A, key="port-b")  # Same model, different physical attachment.


class AddressTests(unittest.TestCase):
    def test_private_and_link_local_ipv4_only(self):
        for value in ("10.1.2.3", "172.16.0.1", "172.31.255.254", PC, "169.254.5.6"):
            self.assertEqual(lan_address(f" {value} "), value)
        for bad in (None, "", "localhost", "0.0.0.0", HOST, "8.8.8.8", "172.15.255.1",
                    "172.32.0.1", "224.0.0.1", "::1", "192.168.1.256", PC + "/24"):
            with self.subTest(value=bad), self.assertRaises(ValueError):
                lan_address(bad)

    def test_route_rejects_mac_address_as_target(self):
        with patch("labusb.control.socket.socket") as factory:
            sock = factory.return_value.__enter__.return_value
            sock.getsockname.return_value = (PC, 40000)
            with self.assertRaises(ValueError):
                route_to(PC)
            self.assertEqual(route_to(OTHER_PC), PC)
            sock.send.assert_not_called()
            sock.sendto.assert_not_called()


class ControlTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        route = patch("labusb.control.route_to", return_value=HOST)
        self.route = route.start()
        self.addCleanup(route.stop)
        self.hw = Mock(capture=False, open=AsyncMock())
        self.control = Control(self.hw, port=0)
        self.addAsyncCleanup(self.control.stop)
        self.initial = await self.scan(A)
        self.token = self.initial["devices"][0]["token"]

    async def scan(self, *devices):
        self.hw.scan.return_value = list(devices)
        return await self.control.handle({"action": "scan"})

    async def apply(self, state, selected, peer=PC):
        return await self.control.handle(dict(action="apply", version=state["version"],
                                              selected=selected, peer=peer))

    async def test_identical_replacement_cannot_inherit_share_or_token(self):
        shared = await self.apply(self.initial, [self.token])
        self.assertEqual(shared["devices"][0]["bus"], "1-1")
        self.assertEqual(await self.scan(A), shared)
        # A complete unplug/replug between scans: all fields, even the port, match.
        current = await self.scan(replace(A))
        replacement = current["devices"][0]
        self.assertNotEqual(replacement["token"], self.token)
        self.assertGreater(current["version"], shared["version"])
        self.assertEqual(replacement["bus"], "")
        self.assertFalse(self.control.export.slots)
        with self.assertRaises(ValueError):
            await self.apply(current, [self.token])
        updated = await self.apply(current, [replacement["token"]])
        self.assertEqual(updated["devices"][0]["bus"], "1-2")

    async def test_new_device_waits_for_selection_and_preserves_existing_bus(self):
        await self.apply(self.initial, [self.token])
        listener = self.control.listener
        current = await self.scan(B, A)
        rows = {row["location"]: row for row in current["devices"]}
        self.assertEqual(rows[A.key]["token"], self.token)
        self.assertEqual(rows[A.key]["bus"], "1-1")
        self.assertEqual(rows[B.key]["bus"], "")
        self.assertEqual(await self.scan(A, B), current)
        updated = await self.apply(current, [rows[B.key]["token"], self.token])
        self.assertIs(self.control.listener, listener)
        self.assertEqual({d["location"]: d["bus"] for d in updated["devices"]},
                         {A.key: "1-1", B.key: "1-2"})
        self.hw.open.assert_not_awaited()

    async def test_stale_apply_and_stop_cannot_change_running_share(self):
        running = await self.apply(self.initial, [self.token])
        fresh = await self.scan(A, B)
        with self.assertRaises(ValueError):
            await self.apply(running, [fresh["devices"][1]["token"]])
        with self.assertRaises(ValueError):
            await self.control.handle(dict(action="stop", version=running["version"]))
        self.assertEqual(await self.control.handle({"action": "state"}), fresh)

    async def test_cannot_switch_peer_before_stopping(self):
        running = await self.apply(self.initial, [self.token])
        with self.assertRaises(ValueError):
            await self.apply(running, [self.token], OTHER_PC)
        self.assertEqual(self.control.state(), running)
        self.route.assert_called_once_with(PC)
        stopped = await self.control.handle(dict(action="stop", version=running["version"]))
        self.assertEqual((stopped["address"], stopped["peer"]), ("", ""))
        restarted = await self.apply(stopped, [self.token], OTHER_PC)
        self.assertEqual(restarted["peer"], OTHER_PC)

    async def test_peer_filter_uses_windows_address_not_local_bind_address(self):
        state = await self.apply(self.initial, [self.token])
        self.assertEqual((state["address"], state["peer"]), (HOST, PC))
        address = self.control.listener.sockets[0].getsockname()
        with self.assertLogs("labusb", "WARNING"):
            reader, writer = await asyncio.open_connection(*address)
            try:
                with suppress(ConnectionError):
                    self.assertEqual(await asyncio.wait_for(reader.read(1), 3), b"")
            finally:
                writer.close()
                with suppress(ConnectionError):
                    await writer.wait_closed()
        self.hw.open.assert_not_awaited()

    async def test_invalid_selection_or_peer_does_not_start_listener(self):
        for selected in ([], None, self.token, [None], ["missing"], [self.token, self.token]):
            with self.subTest(selected=selected), self.assertRaises(ValueError):
                await self.apply(self.initial, selected)
        with self.assertRaises(ValueError):
            await self.apply(self.initial, [self.token], "8.8.8.8")
        self.assertIsNone(self.control.listener)
        self.assertIsNone(self.control.export)
        self.assertEqual(self.control.state(), self.initial)

    async def test_bind_failure_allows_retry_and_stop_releases_port(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied:
            occupied.bind((HOST, 0))
            occupied.listen()
            self.control.port = occupied.getsockname()[1]
            with self.assertRaises(OSError):
                await self.apply(self.initial, [self.token])
            self.assertIsNone(self.control.listener)
            self.assertIsNone(self.control.export)
            self.assertEqual(self.control.state(), self.initial)
        started = await self.apply(self.initial, [self.token])
        self.assertEqual(started["address"], HOST)
        await self.control.stop()
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as check:
            check.bind((HOST, self.control.port))
            check.listen()

    async def test_device_open_error_is_visible_and_does_not_reserve_slot(self):
        with patch("labusb.control.lan_address", return_value=HOST):
            await self.apply(self.initial, [self.token])
        address = self.control.listener.sockets[0].getsockname()
        self.hw.open.side_effect = PermissionError("USB busy")
        with self.assertLogs("labusb", "ERROR"):
            reader, writer = await asyncio.open_connection(*address)
            try:
                bus = bus_id(1, self.control.export.share_id).encode()
                writer.write(bytes.fromhex("0111 8003 00000000") + bus.ljust(32, b"\0"))
                self.assertEqual(await asyncio.wait_for(reader.readexactly(8), 3),
                                 bytes.fromhex("0111 0003 00000003"))
            finally:
                writer.close()
                await writer.wait_closed()
        row = self.control.state()["devices"][0]
        self.assertFalse(row["connected"])
        self.assertEqual(row["error"], "USB busy")
        replacement = (await self.scan(replace(A)))["devices"][0]
        self.assertEqual((replacement["bus"], replacement["error"]), ("", ""))


if __name__ == "__main__":
    unittest.main()
