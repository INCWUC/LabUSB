"""USB/IP 1.1.1 over real loopback TCP, with no USB libraries or hardware."""
import asyncio
import struct
import unittest
from contextlib import suppress

from labusb.model import Device, Reply, Request
from labusb.server import Exporter


DEVICES = [
    Device("A", "Alpha", 0x1234, 0x5678, 0x0102, 3, 0, 0, 0, 1, 1, ((255, 1, 2),)),
    Device("B", "Beta", 0x4321, 0x8765, 0x0201, 2, 0, 0, 0, 1, 1, ((2, 2, 1), (10, 0, 0))),
]
TIMEOUT = 3


class EchoHandle:
    """Bulk IN stays pending until an OUT on this same handle supplies data."""

    def __init__(self):
        self.calls = []
        self.data = asyncio.Queue()
        self.reading = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.closed = asyncio.Event()
        self.late_reply = False
        self.iso_reply = None

    async def submit(self, req):
        self.calls.append(req)
        if req.iso:
            return self.iso_reply
        if req.endpoint == 0:
            data = bytes.fromhex("04 03 41 00") if req.incoming else req.payload
            return Reply(0, len(data), data if req.incoming else b"")
        if not req.incoming:
            self.data.put_nowait(req.payload)
            return Reply(0, len(req.payload))
        self.reading.set()
        try:
            data = await self.data.get()
        except asyncio.CancelledError:
            self.cancelled.set()
            if self.late_reply:  # A native completion raced with cancellation.
                return Reply(0, 4, b"late")
            raise
        return Reply(0, len(data), data)

    async def close(self):
        self.closed.set()


class Backend:
    def __init__(self):
        self.handles = {}

    async def open(self, device):
        handle = self.handles[device.key] = EchoHandle()
        return handle


# Encode the client independently of the server's format strings. Windows
# includes direction in the sequence's low bit and uses -1 for non-ISO URBs.
def submit(slot, seq, direction, length, *, ep=1, flags=0, frame=0, packets=-1, setup=b""):
    return (struct.pack("!5I", 1, seq, 0x10000 + slot, direction, ep)
            + struct.pack("!I4i", flags, length, frame, packets, 0)
            + setup.ljust(8, b"\0"))


def unlink(seq, target):
    return struct.pack("!6I24x", 2, seq, 0x10001, 0, 0, target)


async def read(reader, size):
    return await asyncio.wait_for(reader.readexactly(size), TIMEOUT)


async def close(writer):
    writer.close()
    with suppress(ConnectionError):
        await writer.wait_closed()


class ServerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.backend = Backend()
        self.exporter = Exporter(self.backend, DEVICES, "127.0.0.1")
        self.server = await asyncio.start_server(self.exporter.accept, "127.0.0.1", 0)
        self.address = self.server.sockets[0].getsockname()

    async def asyncTearDown(self):
        self.server.close()
        await self.exporter.shutdown()
        await self.server.wait_closed()

    async def connect(self):
        reader, writer = await asyncio.open_connection(*self.address)
        self.addAsyncCleanup(close, writer)
        return reader, writer

    async def expect_eof(self, reader):
        try:
            self.assertEqual(await asyncio.wait_for(reader.read(1), TIMEOUT), b"")
        except ConnectionError:  # Windows may reset a rejected connection.
            pass

    async def descriptor(self, reader, slot, dev=None):
        dev = dev or DEVICES[slot - 1]
        raw = await read(reader, 312)
        path = raw[:256].rstrip(b"\0")
        self.assertRegex(path, rb"^/labusb/v2/[a-f0-9]{16}/")
        self.assertEqual(path.split(b"/", 4)[4], dev.name.encode())
        # Independently derive the expected wire ID from the exposed path.
        suffix = bytes.fromhex(path.split(b"/", 4)[3].decode())[:6]
        expected = f"1-{slot}" + "".join(f".{n:03d}" for n in suffix)
        self.assertEqual(raw[256:288], expected.encode().ljust(32, b"\0"))
        self.assertEqual(struct.unpack("!3I3H6B", raw[288:]),
                         (1, slot, dev.speed, dev.vid, dev.pid, dev.bcd,
                          0, 0, 0, 1, 1, len(dev.interfaces)))

    async def attach(self, slot, status=0, *, dev=None):
        reader, writer = await self.connect()
        suffix = bytes.fromhex(self.exporter.share_id)[:6]
        bus = f"1-{slot}" + "".join(f".{n:03d}" for n in suffix)
        writer.write(bytes.fromhex("0111 8003 00000000") + bus.encode().ljust(32, b"\0"))
        self.assertEqual(await read(reader, 8), struct.pack("!HHI", 0x111, 3, status))
        if status:
            await self.expect_eof(reader)
            return
        await self.descriptor(reader, slot, dev)  # No interface records on IMPORT.
        return reader, writer

    async def completion(self, reader, seq, length, payload=b""):
        raw = await read(reader, 48)
        self.assertEqual(raw[:32], struct.pack("!8I", 3, seq, 0, 0, 0, 0, length, 0))
        self.assertEqual(raw[32:], b"\xff" * 4 + bytes(12))
        if payload:
            self.assertEqual(await read(reader, length), payload)

    async def test_list_and_unknown_busid(self):
        reader, writer = await self.connect()
        writer.write(bytes.fromhex("0111 8005 00000000"))
        self.assertEqual(await read(reader, 12), bytes.fromhex("0111 0005 00000000 00000002"))
        for slot, interfaces in enumerate(("ff010200", "02020100 0a000000"), 1):
            await self.descriptor(reader, slot)
            expected = bytes.fromhex(interfaces)
            self.assertEqual(await read(reader, len(expected)), expected)
        await self.expect_eof(reader)
        await self.attach(99, status=4)
        self.assertFalse(self.backend.handles)

    async def test_overlapping_reads_and_writes_on_two_devices(self):
        a, b = await self.attach(1), await self.attach(2)
        a[1].write(submit(1, 3, 1, 64))
        b[1].write(submit(2, 3, 1, 4, flags=1))  # URB_SHORT_NOT_OK
        for handle in self.backend.handles.values():
            await asyncio.wait_for(handle.reading.wait(), TIMEOUT)
        self.assertEqual(self.backend.handles["B"].calls[0].flags, 1)
        # Same seqnums across sockets. Complete device B before device A.
        for slot, (reader, writer), data in ((2, b, b"beta"), (1, a, b"alpha\0")):
            writer.write(submit(slot, 4, 0, len(data), packets=0) + data)
            await self.completion(reader, 4, len(data))
            await self.completion(reader, 3, len(data), data)
            handle = self.backend.handles[DEVICES[slot - 1].key]
            self.assertEqual(handle.calls[-1].payload, data)

    async def test_exclusive_until_disconnect_then_reopen(self):
        _, writer = await self.attach(1)
        first = self.backend.handles["A"]
        writer.write(submit(1, 3, 1, 64))
        await asyncio.wait_for(first.reading.wait(), TIMEOUT)
        await self.attach(1, status=2)
        self.assertIs(self.backend.handles["A"], first)
        await close(writer)
        await asyncio.wait_for(first.closed.wait(), TIMEOUT)
        self.assertTrue(first.cancelled.is_set())
        await self.attach(1)
        self.assertIsNot(first, self.backend.handles["A"])

    async def test_reconfigure_preserves_other_device_and_pending_read(self):
        removed, _ = await self.attach(1)
        reader, writer = await self.attach(2)
        kept = self.backend.handles["B"]
        writer.write(submit(2, 3, 1, 64))
        await asyncio.wait_for(kept.reading.wait(), TIMEOUT)
        with self.assertRaises(ValueError):
            self.exporter.configure([DEVICES[1]])  # Cannot unshare a busy device.
        self.exporter.configure([DEVICES[1]], unplugged=True)
        await self.expect_eof(removed)
        await self.attach(1, status=4)
        self.exporter.configure(DEVICES)
        await self.attach(3, dev=DEVICES[0])  # Replug gets a new busid.
        writer.write(submit(2, 4, 0, 5) + b"still")
        await self.completion(reader, 4, 5)
        await self.completion(reader, 3, 5, b"still")
        self.assertFalse(kept.closed.is_set())

    async def test_unlink_suppresses_late_completion(self):
        reader, writer = await self.attach(1)
        handle = self.backend.handles["A"]
        handle.late_reply = True
        writer.write(submit(1, 3, 1, 64))
        await asyncio.wait_for(handle.reading.wait(), TIMEOUT)
        writer.write(unlink(4, 3))
        self.assertEqual(await read(reader, 48), struct.pack("!II12xi24x", 4, 4, -104))
        await asyncio.wait_for(handle.cancelled.wait(), TIMEOUT)
        # The next frame must be for seq 6, with no late RET_SUBMIT for seq 3.
        writer.write(submit(1, 6, 0, 2) + b"ok")
        await self.completion(reader, 6, 2)
        writer.write(unlink(8, 6))
        self.assertEqual(await read(reader, 48), struct.pack("!II40x", 4, 8))

    async def test_ep0_usb_setup_is_little_endian(self):
        reader, writer = await self.attach(2)
        get_string = bytes.fromhex("80 06 0103 0904 4000")
        set_report = bytes.fromhex("21 09 0002 0100 0200")
        writer.write(submit(2, 3, 1, 64, ep=0, setup=get_string))
        await self.completion(reader, 3, 4, bytes.fromhex("04 03 41 00"))
        writer.write(submit(2, 4, 0, 2, ep=0, setup=set_report) + b"xy")
        await self.completion(reader, 4, 2)
        self.assertEqual(self.backend.handles["B"].calls, [
            Request(3, 0, True, 0, 64, get_string, b""),
            Request(4, 0, False, 0, 2, set_report, b"xy"),
        ])

    async def test_iso_in_compact_data_original_offsets_and_packet_error(self):
        reader, writer = await self.attach(1)
        handle = self.backend.handles["A"]
        handle.iso_reply = Reply(0, 5, b"abcde", ((2, 0), (0, -75), (3, 0)))
        writer.write(submit(1, 3, 1, 18, ep=2, flags=2, frame=123, packets=3)
                     + struct.pack("!12I", 0, 6, 0, 0, 8, 4, 0, 0, 12, 6, 0, 0))
        self.assertEqual(await read(reader, 48),
                         struct.pack("!10I8x", 3, 3, 0, 0, 0, 0, 5, 123, 3, 1))
        self.assertEqual(await read(reader, 5), b"abcde")
        self.assertEqual(struct.unpack("!12i", await read(reader, 48)),
                         (0, 6, 2, 0, 8, 4, 0, -75, 12, 6, 3, 0))
        self.assertEqual(handle.calls, [Request(3, 2, True, 2, 18, bytes(8), b"", (6, 4, 6))])

    async def test_iso_out_strips_padding_and_returns_only_packet_table(self):
        reader, writer = await self.attach(2)
        handle = self.backend.handles["B"]
        handle.iso_reply = Reply(0, 3, iso=((3, 0), (0, -32)))
        writer.write(submit(2, 4, 0, 12, ep=3, packets=2) + b"abc--defg..."
                     + struct.pack("!8I", 0, 3, 0, 0, 5, 4, 0, 0))
        self.assertEqual(await read(reader, 48),
                         struct.pack("!10I8x", 3, 4, 0, 0, 0, 0, 3, 0, 2, 1))
        self.assertEqual(struct.unpack("!8i", await read(reader, 32)), (0, 3, 3, 0, 5, 4, 0, -32))
        self.assertEqual(handle.calls, [Request(4, 3, False, 0, 12, bytes(8), b"abcdefg", (3, 4))])

    async def test_invalid_frames_only_close_the_offending_connection(self):
        good, writer = await self.attach(2)
        for frame in (submit(2, 3, 1, 8), submit(1, 3, 1, -1), submit(1, 3, 1, 8, ep=16),
                      submit(1, 3, 1, 8, ep=0, setup=bytes.fromhex("80 06 0103 0904 4000"))):
            with self.subTest(frame=frame.hex()), self.assertLogs("labusb", level="WARNING"):
                reader, bad = await self.attach(1)
                bad.write(frame)
                await self.expect_eof(reader)
                self.assertFalse(self.backend.handles["A"].calls)
        writer.write(submit(2, 4, 0, 2) + b"ok")
        await self.completion(good, 4, 2)

    async def test_unapproved_source_gets_no_session(self):
        self.exporter.peer = "192.0.2.1"
        with self.assertLogs("labusb", level="WARNING"):
            reader, _ = await self.connect()
            await self.expect_eof(reader)
        self.assertFalse(self.backend.handles)


if __name__ == "__main__":
    unittest.main()
