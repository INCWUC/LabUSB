"""Loopback USB/IP stress test. Increase LABUSB_ENDURANCE_ROUNDS for a longer run."""
import asyncio
import os
import random
import struct
import unittest
from contextlib import suppress
from dataclasses import dataclass, replace

from labusb.model import Device, Reply
from labusb.server import Exporter, bus_id


SIZES = (0, 1, 63, 512, 4097, 65536, 131101)
HOST = "127.0.0.1"


class Handle:
    """Each endpoint echoes independently. Endpoint 15 never receives a write."""

    def __init__(self):
        self.pipes = {ep: asyncio.Queue() for ep in (*range(1, len(SIZES) + 1), 15)}
        self.ready = asyncio.Event()
        self.closed = asyncio.Event()
        self.pending = set()
        self.cancels = self.closes = 0
        self.busy_at_close = False

    async def submit(self, req):
        pipe = self.pipes[req.endpoint]
        if not req.incoming:
            pipe.put_nowait(req.payload)
            return Reply(0, len(req.payload))
        self.pending.add(req.seq)
        if len(self.pending) == len(self.pipes):
            self.ready.set()
        try:
            data = await pipe.get()
            return Reply(0, len(data), data)
        except asyncio.CancelledError:
            self.cancels += 1
            raise
        finally:
            self.pending.remove(req.seq)

    async def close(self):
        self.closes += 1
        self.busy_at_close |= bool(self.pending)
        self.closed.set()


class Backend:
    def __init__(self):
        self.current = {}
        self.opened = []

    async def open(self, device):
        handle = self.current[device.key] = Handle()
        self.opened.append(handle)
        return handle


@dataclass
class Client:
    slot: int
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    handle: Handle

    def submit(self, seq, ep, size):
        return struct.pack("!7Iii12x", 1, seq, 0x10000 + self.slot, seq & 1, ep, 0, size, 0, -1)

    async def queue_reads(self, base):
        self.handle.ready.clear()
        for ep, size in enumerate(SIZES, 1):
            self.writer.write(self.submit(base + 2 * ep + 1, ep, size))
        self.writer.write(self.submit(base + 31, 15, 64))
        await self.handle.ready.wait()  # All INs really reached the simulated hardware.


class EnduranceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.devices = [Device(str(n), "Echo", 0x1234, 0x5678, 0x100, 3, 0, 0, 0, 1, 1,
                               ((255, 0, 0),)) for n in range(4)]
        self.backend = Backend()
        self.export = Exporter(self.backend, self.devices, HOST)
        self.server = await asyncio.start_server(self.export.accept, HOST, 0)
        self.address = self.server.sockets[0].getsockname()
        self.writers = set()

    async def asyncTearDown(self):
        self.server.close()
        for writer in self.writers:
            writer.close()
        await self.export.shutdown()
        await self.server.wait_closed()
        for writer in self.writers:
            with suppress(ConnectionError):
                await writer.wait_closed()

    async def attach(self, slot, device):
        reader, writer = await asyncio.open_connection(*self.address)
        self.writers.add(writer)
        bus = bus_id(slot, self.export.share_id).encode()
        writer.write(struct.pack("!HHI32s", 0x111, 0x8003, 0, bus))
        self.assertEqual(await reader.readexactly(8), bytes.fromhex("0111 0003 00000000"))
        raw = await reader.readexactly(312)
        self.assertEqual(raw[256:288], bus.ljust(32, b"\0"))
        self.assertEqual(struct.unpack_from("!II", raw, 288), (1, slot))
        return Client(slot, reader, writer, self.backend.current[device.key])

    async def complete_batch(self, client, base):
        # Reuse the same sequence numbers across all devices, but different data.
        # Issue OUTs in reverse endpoint order; the replies may arrive in any order.
        rng = random.Random((client.slot << 32) | base)
        cancelled = client.handle.cancels
        client.writer.write(struct.pack("!6I24x", 2, base + 32, 0x10000 + client.slot,
                                        0, 0, base + 31))
        expected = {base + 32: (4, -104, 0, b"")}
        for ep in range(len(SIZES), 0, -1):
            size = SIZES[ep - 1]
            data = rng.randbytes(size)
            out = base + 32 + 2 * ep
            client.writer.write(client.submit(out, ep, size) + data)
            expected[out] = (3, 0, size, b"")
            expected[base + 2 * ep + 1] = (3, 0, size, data)
        await client.writer.drain()
        while expected:
            raw = await client.reader.readexactly(48)
            seq = struct.unpack_from("!I", raw, 4)[0]
            self.assertIn(seq, expected, f"unexpected or duplicate reply on slot {client.slot}")
            cmd, status, size, data = expected.pop(seq)
            packets = -1 if cmd == 3 else 0
            self.assertEqual(raw, struct.pack("!II12xiiii12x", cmd, seq, status, size, 0, packets))
            actual = await client.reader.readexactly(len(data))
            self.assertTrue(actual == data, f"payload mismatch on slot {client.slot}, seq {seq}")
        self.assertEqual(client.handle.cancels, cancelled + 1)
        self.assertFalse(client.handle.pending)

    async def reconnect(self, index, client, base):
        slot = client.slot
        cancelled = client.handle.cancels
        if index == 0:  # Physical removal, then an identical replacement.
            self.export.configure(self.devices[1:], unplugged=True)
            self.assertEqual(await client.reader.read(1), b"")
            client.writer.close()
            self.devices[0] = replace(self.devices[0])
            self.export.configure(self.devices)
            slot = next(n for n, dev in self.export.slots.items() if dev is self.devices[0])
            self.assertNotEqual(slot, client.slot)
        else:  # Client disappears without an UNLINK, then retries the same busid.
            client.writer.transport.abort()
        with suppress(ConnectionError):
            await client.writer.wait_closed()
        self.writers.remove(client.writer)
        await client.handle.closed.wait()
        self.assertEqual(client.handle.cancels, cancelled + len(SIZES) + 1)
        new = await self.attach(slot, self.devices[index])
        self.assertIsNot(new.handle, client.handle)
        await new.queue_reads(base)
        return new

    async def exercise(self, rounds):
        baseline = asyncio.all_tasks()
        clients = await asyncio.gather(*(self.attach(i, d) for i, d in enumerate(self.devices, 1)))
        for cycle in range(rounds):
            base = cycle * 64
            await asyncio.gather(*(c.queue_reads(base) for c in clients))
            index = cycle % 2  # The other three keep their original reads in flight.
            clients[index] = await self.reconnect(index, clients[index], base)
            await asyncio.gather(*(self.complete_batch(c, base) for c in clients))
        # Stop with outstanding reads. No late completions or live workers may remain.
        await asyncio.gather(*(c.queue_reads(rounds * 64) for c in clients))
        self.server.close()  # Also retire the Windows event loop's pending accept task.
        await self.export.shutdown()
        await self.server.wait_closed()
        for client in clients:
            self.assertEqual(await client.reader.read(1), b"")
        self.assertEqual(len(self.backend.opened), len(clients) + rounds)
        for handle in self.backend.opened:
            self.assertEqual(handle.closes, 1)
            self.assertFalse(handle.busy_at_close or handle.pending)
            self.assertTrue(all(pipe.empty() for pipe in handle.pipes.values()))
        self.assertFalse(self.export.busy or self.export.streams or self.export.clients)
        self.assertFalse(asyncio.all_tasks() - baseline)

    async def test_concurrent_reconnect_and_unplug(self):
        rounds = max(2, int(os.environ.get("LABUSB_ENDURANCE_ROUNDS", "6")))
        await asyncio.wait_for(self.exercise(rounds), timeout=max(12, rounds * 2))


if __name__ == "__main__":
    unittest.main()
