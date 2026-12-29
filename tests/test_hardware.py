"""Exercise real python-libusb1 transfer buffers without touching attached devices."""
import asyncio
import ctypes
import gc
import queue
import struct
import threading
import unittest
import weakref
from unittest.mock import MagicMock, Mock, call, patch

from labusb.model import Reply, Request

try:
    import usb1
    from labusb.hardware import Hardware
    usb1.loadLibrary()
except (ImportError, OSError) as exc:
    raise unittest.SkipTest(f"Hardware tests require libusb1 and libusb: {exc}") from exc


def setting(number, alt, *endpoints):
    s = MagicMock(spec_set=usb1.USBInterfaceSetting)
    s.getNumber.return_value = number
    s.getAlternateSetting.return_value = alt
    s.getClass.return_value = 255
    s.getSubClass.return_value = number
    s.getProtocol.return_value = 1
    eps = []
    for address, kind in endpoints:
        ep = Mock(spec_set=usb1.USBEndpoint)
        ep.getAddress.return_value = address
        ep.getAttributes.return_value = kind
        eps.append(ep)
    s.__iter__.return_value = eps
    return s


def physical_device():
    raw = Mock(spec_set=[*dir(usb1.USBDevice), "device_p"], device_p=123)
    raw.getBusNumber.return_value = 1
    raw.getDeviceAddress.return_value = 7
    raw.getPortNumberList.return_value = [2, 3]
    raw.getVendorID.return_value, raw.getProductID.return_value = 0x0403, 0x6010
    raw.getbcdDevice.return_value = 0x700
    raw.getDeviceSpeed.return_value = usb1.SPEED_SUPER
    raw.getDeviceClass.return_value = 0
    raw.getDeviceSubClass.return_value = 0
    raw.getDeviceProtocol.return_value = 0
    raw.getNumConfigurations.return_value = 1
    config = MagicMock(spec_set=usb1.USBConfiguration)
    config.getConfigurationValue.return_value = 1
    config.getNumInterfaces.return_value = 2
    config.__iter__.return_value = [
        [setting(0, 0, (0x81, 2), (0x02, 2))],
        [setting(2, 0, (0x83, 3)), setting(2, 1, (0x84, 1), (0x04, 1))],
    ]
    raw.iterConfigurations.return_value = [config]
    handle = raw.open.return_value = Mock(spec_set=usb1.USBDeviceHandle)
    handle.getConfiguration.return_value = 1
    handle.getProduct.return_value = "Lab instrument"
    handle.kernelDriverActive.side_effect = lambda number: number == 2
    handle.getTransfer.side_effect = lambda **kwargs: usb1.USBTransfer(
        context=None, handle=None, before_submit=lambda _: None,
        after_completion=lambda _: None, getFinalizer=weakref.finalize,
        iso_packets=kwargs.get("iso_packets", 0),
        short_is_error=False, add_zero_packet=kwargs.get("add_zero_packet", False),
    )
    return raw


def control(kind, code, value=0, index=0, size=0, payload=b"", capacity=None):
    setup = struct.pack("<BBHHH", kind, code, value, index, size)
    return Request(1, 0, bool(kind & 0x80), 0, capacity or size, setup, payload)


class HardwareTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.queue = asyncio.Queue()
        self.events = queue.Queue()
        self.ctx = Mock(spec_set=usb1.USBContext)
        self.ctx.handleEventsTimeout.side_effect = self.pump
        self.raw = physical_device()
        self.usb = self.raw.open.return_value
        self.ctx.getDeviceIterator.return_value = [self.raw]
        self.cancelled = set()
        for obj, name, replacement in [
            (usb1, "USBContext", Mock(return_value=self.ctx)),
            (usb1.libusb1, "libusb_submit_transfer", self.submit_native),
            (usb1.libusb1, "libusb_cancel_transfer", self.cancel_native),
        ]:
            p = patch.object(obj, name, replacement)
            p.start()
            self.addCleanup(p.stop)
        self.hw = Hardware()
        self.addCleanup(self.hw.close)
        self.device, = self.hw.scan()
        self.usb.reset_mock()

    def pump(self, timeout):
        try:
            transfer = self.events.get(timeout=min(timeout, 0.02))
        except queue.Empty:
            return
        transfer.contents.callback(transfer)

    def submit_native(self, transfer):
        self.queue.put_nowait(transfer)
        return 0

    def cancel_native(self, transfer):
        key = ctypes.addressof(transfer.contents)
        if key in self.cancelled:
            return usb1.ERROR_NOT_FOUND
        self.cancelled.add(key)
        transfer.contents.status = usb1.TRANSFER_CANCELLED
        self.events.put(transfer)
        return 0

    async def connect(self):
        handle = await self.hw.open(self.device)
        self.addAsyncCleanup(handle.close)
        return handle

    async def start(self, handle, request):
        task = asyncio.create_task(handle.submit(request))
        native = await asyncio.wait_for(self.queue.get(), 1)
        return task, native

    async def complete(self, task, native, data=b"", transferred=None, status=0):
        packet = native.contents
        if data:
            skip = 8 if packet.type == usb1.TRANSFER_TYPE_CONTROL else 0
            self.assertLessEqual(len(data), packet.length - skip)
            ctypes.memmove(packet.buffer + skip, data, len(data))
        packet.status = status
        packet.actual_length = len(data) if transferred is None else transferred
        self.events.put(native)
        return await asyncio.wait_for(task, 1)

    async def test_rescan_and_unplug_do_not_reassign_a_device(self):
        self.assertEqual(self.device.key, "1-2.3@7")
        self.assertEqual(self.device.speed, 5)
        self.assertEqual(self.device.interfaces, ((255, 0, 1), (255, 2, 1)))
        handle = await self.connect()
        self.usb.claimInterface.assert_has_calls([call(0), call(2)])
        self.usb.detachKernelDriver.assert_not_called()
        again, = await asyncio.to_thread(self.hw.scan)
        self.assertIs(again, self.device)
        self.assertEqual(self.raw.open.call_count, 2)  # one scan and one claim
        replacement = physical_device()
        replacement.device_p = 456
        self.ctx.getDeviceIterator.return_value = [replacement]
        self.hw.scan()
        await handle.close()
        self.usb.releaseInterface.assert_has_calls([call(2), call(0)])
        with self.assertRaisesRegex(RuntimeError, "重新选择"):
            await self.hw.open(self.device)
        replacement.open.return_value.claimInterface.assert_not_called()

    async def test_claim_failure_releases_other_interfaces_and_restores_capture(self):
        self.hw.capture = True
        self.usb.claimInterface.side_effect = [None, usb1.USBErrorBusy()]
        with self.assertRaisesRegex(RuntimeError, "无法打开"):
            await self.hw.open(self.device)
        self.usb.detachKernelDriver.assert_called_once_with(2)
        self.usb.releaseInterface.assert_called_once_with(0)
        self.usb.attachKernelDriver.assert_called_once_with(2)
        self.usb.close.assert_called_once()

    async def test_replacement_during_claim_cannot_finish_import(self):
        entered, proceed = threading.Event(), threading.Event()

        def claim(number):
            if number == 0:
                entered.set()
                proceed.wait(3)

        self.usb.claimInterface.side_effect = claim
        opening = asyncio.create_task(self.hw.open(self.device))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            replacement = physical_device()
            replacement.device_p = 456
            self.ctx.getDeviceIterator.return_value = [replacement]
            await asyncio.to_thread(self.hw.scan)
        finally:
            proceed.set()
        with self.assertRaisesRegex(RuntimeError, "重新选择"):
            await opening
        self.usb.releaseInterface.assert_has_calls([call(2), call(0)])
        self.usb.close.assert_called_once()
        replacement.open.return_value.claimInterface.assert_not_called()

    async def test_virtual_requests_never_change_the_physical_address(self):
        handle = await self.connect()
        for request in [control(0, 5, 33), control(0x23, 3, 4, 3), control(0, 9, 0)]:
            self.assertEqual(await handle.submit(request), Reply())
        self.assertEqual(await handle.submit(control(0x80, 8, size=1)), Reply(0, 1, b"\0"))
        self.assertEqual(await handle.submit(Request(2, 1, True, 0, 8, b"", b"")), Reply(-32))
        self.assertEqual(await handle.submit(control(0, 9, 2)), Reply(-32))
        self.assertEqual(await handle.submit(control(0, 9, 1)), Reply())
        self.assertEqual(await handle.submit(control(2, 1, 0, 0x81)), Reply())
        self.usb.clearHalt.assert_called_once_with(0x81)
        self.usb.setConfiguration.assert_not_called()
        self.usb.getTransfer.assert_not_called()

    async def multi_config(self):
        config = MagicMock(spec_set=usb1.USBConfiguration)
        config.getConfigurationValue.return_value = 3
        config.getNumInterfaces.return_value = 1
        config.__iter__.return_value = [[setting(4, 0, (0x85, 3))]]
        self.raw.iterConfigurations.return_value.append(config)
        self.raw.getNumConfigurations.return_value = 2

        def set_config(value):
            self.usb.getConfiguration.return_value = value

        self.usb.setConfiguration.side_effect = set_config
        return await self.connect()

    async def test_configuration_switch_changes_endpoints_and_restores_on_close(self):
        handle = await self.multi_config()
        self.assertEqual(await handle.submit(control(0, 9, 3)), Reply())
        self.usb.claimInterface.assert_called_with(4)
        self.assertEqual(await handle.submit(control(0x80, 8, size=1)), Reply(0, 1, b"\x03"))
        self.assertEqual(await handle.submit(Request(2, 1, True, 0, 8, b"", b"")), Reply(-32))
        read, native = await self.start(handle, Request(2, 5, True, 0, 4, b"", b""))
        self.assertEqual(await handle.submit(control(0, 9, 1)), Reply(-16))
        self.assertEqual(await self.complete(read, native, b"data"), Reply(0, 4, b"data"))
        await handle.close()
        self.usb.releaseInterface.assert_called_with(4)
        self.usb.setConfiguration.assert_has_calls([call(3), call(1)])

    async def test_failed_configuration_switch_rolls_back(self):
        handle = await self.multi_config()
        self.assertEqual(await handle.submit(control(1, 11, 1, 2)), Reply())
        self.usb.claimInterface.side_effect = [usb1.USBErrorBusy(), None, None]
        self.assertEqual(await handle.submit(control(0, 9, 3)), Reply(-16))
        self.usb.setConfiguration.assert_has_calls([call(3), call(1)])
        self.usb.setInterfaceAltSetting.assert_called_with(2, 1)
        self.assertEqual(await handle.submit(control(0x80, 8, size=1)), Reply(0, 1, b"\x01"))

    async def test_repeated_cancellation_cannot_close_during_control_call(self):
        handle = await self.connect()
        entered, proceed = threading.Event(), threading.Event()

        def clear_halt(_):
            entered.set()
            proceed.wait(2)

        self.usb.clearHalt.side_effect = clear_halt
        task = asyncio.create_task(handle.submit(control(2, 1, 0, 0x81)))
        self.assertTrue(await asyncio.to_thread(entered.wait, 1))
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        closing = asyncio.create_task(handle.close())
        try:
            await asyncio.sleep(0.03)
            self.assertFalse(closing.done())
            self.usb.close.assert_not_called()
        finally:
            proceed.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(closing, 1)
        self.usb.close.assert_called_once()

    async def test_control_get_descriptor_and_vendor_write(self):
        handle = await self.connect()
        req = control(0x80, 6, 0x100, size=8, capacity=64)
        task, native = await self.start(handle, req)
        self.assertEqual(native.contents.length, 16)
        self.assertEqual(ctypes.string_at(native.contents.buffer, 8), req.setup)
        self.assertEqual(await self.complete(task, native, b"abc"), Reply(0, 3, b"abc"))
        req = control(0x40, 9, 0x1234, 2, 4, b"abcd")
        task, native = await self.start(handle, req)
        self.assertEqual(ctypes.string_at(native.contents.buffer, 12), req.setup + b"abcd")
        self.assertEqual(await self.complete(task, native, transferred=4), Reply(0, 4))

    async def test_interleaved_bulk_interrupt_and_short_read(self):
        handle = await self.connect()
        read, a = await self.start(handle, Request(1, 1, True, 1, 8, b"", b""))
        write, b = await self.start(handle, Request(2, 2, False, 64, 4, b"", b"test"))
        interrupt, c = await self.start(handle, Request(3, 3, True, 0, 4, b"", b""))
        self.assertEqual((a.contents.endpoint, b.contents.endpoint, c.contents.endpoint), (129, 2, 131))
        self.assertEqual((a.contents.type, b.contents.type, c.contents.type), (2, 2, 3))
        self.assertTrue(b.contents.flags & usb1.TRANSFER_ADD_ZERO_PACKET)
        self.assertEqual(await self.complete(write, b, transferred=4), Reply(0, 4))
        self.assertEqual(await self.complete(interrupt, c, b"ok"), Reply(0, 2, b"ok"))
        self.assertEqual(await self.complete(read, a, b"hi"), Reply(-121, 2, b"hi"))

    async def test_alternate_interface_iso_short_packets_and_gaps(self):
        handle = await self.connect()
        self.assertEqual(await handle.submit(control(1, 11, 1, 2)), Reply())
        self.usb.setInterfaceAltSetting.assert_called_once_with(2, 1)
        self.assertEqual(await handle.submit(Request(3, 3, True, 0, 4, b"", b"")), Reply(-32))
        request = Request(4, 4, True, 0, 12, b"", b"", (4, 2, 3))
        task, native = await self.start(handle, request)
        self.assertEqual(native.contents.length, 9)
        packets = usb1.libusb1.get_iso_packet_list(native)
        self.assertEqual([d.length for d in packets], [4, 2, 3])
        packets[0].actual_length, packets[2].actual_length = 2, 3
        packets[1].status = usb1.TRANSFER_STALL
        self.assertEqual(await self.complete(task, native, b"ab....xyz"),
                         Reply(0, 5, b"abxyz", ((2, 0), (0, -32), (3, 0))))
        request = Request(5, 4, False, 0, 12, b"", b"abcd", (1, 3))
        task, native = await self.start(handle, request)
        packets = usb1.libusb1.get_iso_packet_list(native)
        packets[0].actual_length, packets[1].actual_length = 1, 3
        self.assertEqual(await self.complete(task, native), Reply(0, 4, b"", ((1, 0), (3, 0))))
        self.assertEqual(await handle.submit(control(0, 9, 1)), Reply())
        self.usb.setInterfaceAltSetting.assert_called_with(2, 0)

    async def test_cancel_and_disconnect_drain_pending_native_transfers(self):
        handle = await self.connect()
        first, _ = await self.start(handle, Request(1, 1, True, 0, 8, b"", b""))
        second, _ = await self.start(handle, Request(2, 3, True, 0, 8, b"", b""))
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        await asyncio.wait_for(handle.close(), 1)
        self.assertEqual(await second, Reply(-104))
        self.assertEqual(len(self.cancelled), 2)
        self.usb.close.assert_called_once()
        self.assertEqual(await handle.submit(control(0, 5)), Reply(-19))

    async def test_cancel_waits_for_native_callback_and_never_cancels_twice(self):
        handle = await self.connect()
        task, native = await self.start(handle, Request(1, 1, True, 0, 131072, b"", b""))
        with patch.object(usb1.libusb1, "libusb_cancel_transfer", return_value=0) as cancel:
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            closing = asyncio.create_task(handle.close())
            try:
                await asyncio.sleep(0.02)
                self.assertFalse(task.done())
                self.assertFalse(closing.done())
                cancel.assert_called_once()
                self.usb.close.assert_not_called()
            finally:
                native.contents.status = usb1.TRANSFER_CANCELLED
                self.events.put(native)
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
            await asyncio.wait_for(closing, 2)
        self.usb.close.assert_called_once()

    async def test_large_buffers_live_until_callback_but_do_not_wait_for_cyclic_gc(self):
        handle = await self.connect()
        size = 256 * 1024
        data = b"\x00\x91\xff\x12" * (size // 4)
        enabled = gc.isenabled()
        gc.disable()
        try:
            for incoming in (True, False):
                req = Request(1, 1 if incoming else 2, incoming, 0, size, b"",
                              b"" if incoming else data)
                task, native = await self.start(handle, req)
                owner = weakref.ref(next(iter(handle._pending)).getUserData())
                self.assertEqual(ctypes.addressof(owner()), native.contents.buffer)
                if not incoming:
                    self.assertEqual(ctypes.string_at(native.contents.buffer, size), data)
                reply = await self.complete(task, native, data if incoming else b"", size)
                # The event thread may still be unwinding the callback.
                for _ in range(10):
                    if owner() is None:
                        break
                    await asyncio.sleep(0.01)
                self.assertIsNone(owner())
                self.assertEqual(reply, Reply(0, size, data if incoming else b""))
        finally:
            if enabled:
                gc.enable()

    async def test_native_error_codes_are_linux_errno(self):
        handle = await self.connect()
        for status, expected in [(usb1.TRANSFER_NO_DEVICE, -19), (usb1.TRANSFER_OVERFLOW, -75),
                                 (usb1.TRANSFER_STALL, -32), (usb1.TRANSFER_TIMED_OUT, -110)]:
            task, native = await self.start(handle, Request(1, 1, True, 0, 8, b"", b""))
            self.assertEqual(await self.complete(task, native, status=status), Reply(expected))
        with patch.object(usb1.libusb1, "libusb_submit_transfer", return_value=usb1.ERROR_BUSY):
            self.assertEqual(await handle.submit(control(0x40, 1)), Reply(-16))
