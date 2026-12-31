"""USB/IP client -> real loopback server -> usb1 buffers -> mock USB devices."""
import asyncio
import ctypes
import struct
import unittest

from labusb.server import Exporter

if __package__:
    from . import test_hardware as hw, test_server as wire
else:  # unittest discover -s tests
    import test_hardware as hw
    import test_server as wire


class BridgeTest(unittest.IsolatedAsyncioTestCase):
    # Reuse the native boundary and independent wire client, without inheriting
    # either test suite or substituting a fake for the hardware adapter.
    asyncSetUp = hw.HardwareTests.asyncSetUp
    pump = hw.HardwareTests.pump
    submit_native = hw.HardwareTests.submit_native
    cancel_native = hw.HardwareTests.cancel_native
    complete = hw.HardwareTests.complete
    connect = wire.ServerTests.connect
    descriptor = wire.ServerTests.descriptor
    attach = wire.ServerTests.attach
    completion = wire.ServerTests.completion

    async def transfer(self, endpoint):
        native = await asyncio.wait_for(self.queue.get(), wire.TIMEOUT)
        self.assertEqual(native.contents.endpoint, endpoint)
        return native

    async def test_enumerate_configure_and_transfer_on_two_sockets(self):
        other = hw.physical_device()
        other.device_p = 456
        other.getDeviceAddress.return_value = 8
        other.getProductID.return_value = 0x6011
        self.ctx.getDeviceIterator.return_value = [self.raw, other]
        devices = self.hw.scan()
        self.exporter = export = Exporter(self.hw, devices, "127.0.0.1")
        server = await asyncio.start_server(export.accept, "127.0.0.1", 0)
        self.address = server.sockets[0].getsockname()
        self.addAsyncCleanup(server.wait_closed)
        self.addAsyncCleanup(export.shutdown)
        self.addCleanup(server.close)

        clients = []
        for slot, device in enumerate(devices, 1):
            reader, writer = await self.attach(slot, dev=device)
            setup = bytes.fromhex("80 06 00 01 00 00 12 00")  # GET_DESCRIPTOR(DEVICE)
            writer.write(wire.submit(slot, 1, 1, 18, ep=0, setup=setup))
            native = await self.transfer(0)
            self.assertEqual(ctypes.string_at(native.contents.buffer, 8), setup)
            desc = struct.pack("<BBH4B3H4B", 18, 1, 0x300, 0, 0, 0, 9,
                               device.vid, device.pid, device.bcd, 0, 0, 0, 1)
            await self.complete(self.completion(reader, 1, 18, desc), native, data=desc)
            writer.write(wire.submit(slot, 2, 0, 0, ep=0, setup=bytes.fromhex("00 09 01 00 00 00 00 00")))
            await self.completion(reader, 2, 0)
            clients.append((reader, writer))

        # Four uncompleted URBs, reusing sequence numbers on different sockets.
        pending = []
        for slot, (reader, writer) in enumerate(clients, 1):
            payload = b"\0sample" + bytes([slot])
            writer.write(wire.submit(slot, 4, 0, len(payload), ep=2) + payload
                         + wire.submit(slot, 5, 1, 64, ep=1))
            out, incoming = await self.transfer(2), await self.transfer(0x81)
            actual = ctypes.string_at(out.contents.buffer, out.contents.length)
            self.assertEqual(actual, payload)
            pending.append((reader, out, incoming, actual))
        self.assertEqual(self.usb.getTransfer.call_count, 3)
        self.assertEqual(other.open.return_value.getTransfer.call_count, 3)
        for reader, out, incoming, data in reversed(pending):
            await self.complete(self.completion(reader, 4, len(data)), out, transferred=len(data))
            await self.complete(self.completion(reader, 5, len(data), data), incoming, data=data)
