"""Exercise live recovery through Control and a loopback USB/IP client."""
import asyncio
import struct
import unittest
from contextlib import suppress
from dataclasses import replace
from unittest.mock import Mock, patch

from labusb.control import Control
from labusb.server import MAX_PENDING

if __package__:
    from .test_server import Backend, DEVICES, TIMEOUT, close, read, submit, unlink
else:  # unittest discover -s tests
    from test_server import Backend, DEVICES, TIMEOUT, close, read, submit, unlink


HOST = "127.0.0.1"


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hw = Backend()
        self.hw.capture = False
        self.hw.scan = Mock(return_value=DEVICES)
        self.control = Control(self.hw, port=0)
        self.addAsyncCleanup(self.control.stop)
        scanned = await self.control.handle({"action": "scan"})
        self.tokens = [row["token"] for row in scanned["devices"]]
        self.shared = await self.apply()

    async def change(self, action, **params):
        return await self.control.handle(dict(action=action, version=self.control.version, **params))

    async def apply(self):
        with patch("labusb.control.route_to", return_value=HOST), \
                patch("labusb.control.lan_address", return_value=HOST):
            return await self.change("apply", selected=self.tokens, peer=HOST)

    async def connect(self):
        address = self.control.listener.sockets[0].getsockname()
        self.assertEqual(address[0], HOST)
        reader, writer = await asyncio.open_connection(*address)
        self.addAsyncCleanup(close, writer)
        return reader, writer

    async def attach(self, slot, status=0):
        reader, writer = await self.connect()
        writer.write(struct.pack("!HHI32s", 0x111, 0x8003, 0, f"1-{slot}".encode()))
        self.assertEqual(await read(reader, 8), struct.pack("!HHI", 0x111, 3, status))
        if not status:
            return reader, writer, await read(reader, 312)

    async def check_generation(self):
        reader, writer = await self.connect()
        writer.write(bytes.fromhex("0111 8005 00000000"))
        self.assertEqual(await read(reader, 12), bytes.fromhex("0111 0005 00000000 00000002"))
        generations = set()
        for slot in (1, 2):
            listed = await read(reader, 312)
            await read(reader, listed[-1] * 4)
            _, _, imported = await self.attach(slot)
            self.assertEqual(imported, listed)
            path = listed[:256].rstrip(b"\0")
            self.assertRegex(path, rb"^/labusb/v2/[a-f0-9]{16}/")
            generations.add(path.split(b"/", 4)[3])
        self.assertEqual(len(generations), 1)
        return generations.pop()

    async def test_restart_rotates_generation_for_devlist_and_import(self):
        first = await self.check_generation()
        await self.change("stop")
        await self.apply()
        self.assertNotEqual(await self.check_generation(), first)

    async def completion(self, reader, seq, size, status=0):
        expected = struct.pack("!II12xiiii12x", 3, seq, status, size, 0, -1)
        self.assertEqual(await read(reader, 48), expected)

    async def test_revoke_cancels_only_one_session_and_retires_its_busid(self):
        a, b = self.tokens
        r1, w1, _ = await self.attach(1)
        r2, w2, _ = await self.attach(2)
        first, second = self.hw.handles["A"], self.hw.handles["B"]
        w1.write(submit(1, 2, 0, 2) + b"ab")
        await self.completion(r1, 2, 2)
        w1.write(submit(1, 3, 1, 2))
        await self.completion(r1, 3, 2)
        self.assertEqual(await read(r1, 2), b"ab")
        first.reading.clear()
        w1.write(submit(1, 5, 1, 64))
        w2.write(submit(2, 3, 1, 64))
        for handle in (first, second):
            await asyncio.wait_for(handle.reading.wait(), TIMEOUT)
        rows = self.control.state()["devices"]
        self.assertEqual(rows[0]["traffic"], dict(read=2, written=2, requests=2, errors=0, connections=1))
        self.assertEqual(rows[1]["traffic"], dict(read=0, written=0, requests=0, errors=0, connections=1))

        # Simulate slow native teardown. Withdrawing an export is immediate,
        # but re-import under a new busid must wait for the old physical claim.
        release = asyncio.Event()
        self.addCleanup(release.set)
        original_close = first.close

        async def slow_close():
            await release.wait()
            await original_close()

        first.close = slow_close
        withdrawn = await asyncio.wait_for(self.change("revoke", token=a), TIMEOUT)
        await asyncio.wait_for(first.cancelled.wait(), TIMEOUT)
        self.assertIsNone(withdrawn["devices"][0]["traffic"])
        self.assertFalse(second.cancelled.is_set() or second.closed.is_set())
        with self.assertRaises(ValueError):
            await self.control.handle(dict(action="revoke", token=b, version=self.shared["version"]))
        with self.assertRaises(ValueError):
            await self.change("revoke", token=a)
        renewed = await self.apply()
        self.assertEqual([d["bus"] for d in renewed["devices"]], ["1-3", "1-2"])
        self.assertTrue(renewed["devices"][0]["claimed"])
        await self.attach(1, status=4)  # The old Windows selection is no longer valid.
        await self.attach(3, status=2)  # Same hardware still held by the closing session.
        w2.write(submit(2, 4, 0, 5) + b"alive")
        await self.completion(r2, 4, 5)
        await self.completion(r2, 3, 5)
        self.assertEqual(await read(r2, 5), b"alive")
        release.set()
        await asyncio.wait_for(first.closed.wait(), TIMEOUT)
        await self.attach(3)
        rows = self.control.state()["devices"]
        self.assertEqual(rows[0]["traffic"], dict(read=0, written=0, requests=0, errors=0, connections=1))
        self.assertEqual(rows[1]["traffic"], dict(read=5, written=5, requests=2, errors=0, connections=1))

        listener = self.control.listener
        await self.change("revoke", token=a)
        stopped = await self.change("revoke", token=b)
        self.assertFalse(listener.is_serving())
        self.assertIsNone(self.control.listener)
        self.assertIsNone(self.control.export)
        self.assertEqual((stopped["address"], stopped["peer"]), ("", ""))
        self.assertTrue(second.closed.is_set())

    async def test_background_monitor_recovers_without_ui_or_manual_rescan(self):
        await self.attach(1)
        old = self.hw.handles["A"]
        self.hw.scan.side_effect = RuntimeError("temporary scan failure")

        async def wait_for_error():
            while not self.control.scan_error:
                await asyncio.sleep(0.005)

        monitor = asyncio.create_task(self.control.monitor(interval=0.01))
        try:
            with self.assertLogs(level="WARNING"):
                await asyncio.wait_for(wait_for_error(), TIMEOUT)
            self.assertEqual(self.control.state()["scanError"], "temporary scan failure")
            self.assertEqual(self.control.version, self.shared["version"])
            self.assertFalse(old.closed.is_set())
            self.hw.scan.return_value = [replace(DEVICES[0]), DEVICES[1]]
            self.hw.scan.side_effect = None
            await asyncio.wait_for(old.closed.wait(), TIMEOUT)
            state = self.control.state()
            self.assertEqual(state["scanError"], "")
            self.assertGreater(state["version"], self.shared["version"])
            self.assertEqual([d["bus"] for d in state["devices"]], ["", "1-2"])
            self.assertNotEqual(state["devices"][0]["token"], self.tokens[0])
            with self.assertRaises(ValueError):
                await self.change("revoke", token=self.tokens[0])
            with self.assertRaises(ValueError):
                await self.apply()
        finally:
            monitor.cancel()
            with suppress(asyncio.CancelledError):
                await monitor

    async def test_full_queue_rejects_one_write_then_accepts_unlink_and_control(self):
        reader, writer, _ = await self.attach(1)
        handle = self.hw.handles["A"]
        writer.write(b"".join(submit(1, 3 + 2 * i, 1, 64) for i in range(MAX_PENDING)))
        seq = 2 * MAX_PENDING + 4
        # The refused OUT payload must be consumed before parsing the UNLINK.
        writer.write(submit(1, seq, 0, 4) + b"drop" + unlink(seq + 2, 3))
        await self.completion(reader, seq, 0, status=-12)
        self.assertEqual(await read(reader, 48), struct.pack("!II12xi24x", 4, seq + 2, -104))
        await asyncio.wait_for(handle.cancelled.wait(), TIMEOUT)
        self.assertEqual(len(handle.calls), MAX_PENDING)
        setup = bytes.fromhex("80 06 0103 0904 0400")
        writer.write(submit(1, seq + 5, 1, 4, ep=0, setup=setup))
        await self.completion(reader, seq + 5, 4)
        self.assertEqual(await read(reader, 4), bytes.fromhex("04 03 41 00"))
        counters = self.control.state()["devices"][0]["traffic"]
        self.assertEqual(counters, dict(read=4, written=0, requests=2, errors=1, connections=1))


if __name__ == "__main__":
    unittest.main()
