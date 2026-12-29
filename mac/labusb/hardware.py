"""libusb host adapter. Only the event thread pumps native USB completions."""
from __future__ import annotations

import asyncio
from contextlib import closing, suppress
import ctypes
import logging
import struct
import sys
import threading

import usb1

from .model import Device, Reply, Request

log = logging.getLogger(__name__)

# USB/IP uses Linux values, which can differ from Darwin's errno and USB speeds.
_STATUS = {
    usb1.TRANSFER_COMPLETED: 0,
    usb1.TRANSFER_ERROR: -5,
    usb1.TRANSFER_TIMED_OUT: -110,
    usb1.TRANSFER_CANCELLED: -104,
    usb1.TRANSFER_STALL: -32,
    usb1.TRANSFER_NO_DEVICE: -19,
    usb1.TRANSFER_OVERFLOW: -75,
}
_ERRORS = {
    usb1.ERROR_INVALID_PARAM: -22, usb1.ERROR_ACCESS: -13,
    usb1.ERROR_NO_DEVICE: -19, usb1.ERROR_BUSY: -16,
    usb1.ERROR_NOT_FOUND: -2, usb1.ERROR_TIMEOUT: -110,
    usb1.ERROR_OVERFLOW: -75, usb1.ERROR_PIPE: -32,
    usb1.ERROR_INTERRUPTED: -4, usb1.ERROR_NO_MEM: -12,
    usb1.ERROR_NOT_SUPPORTED: -95,
}
_SPEED = {
    usb1.SPEED_LOW: 1, usb1.SPEED_FULL: 2, usb1.SPEED_HIGH: 3,
    usb1.SPEED_SUPER: 5, usb1.SPEED_SUPER_PLUS: 6, usb1.SPEED_SUPER_PLUS_X2: 6,
}
_SHORT_NOT_OK = 0x01
_ZERO_PACKET = 0x40


def _data_buffer(length, incoming, payload):
    """Keep large USB buffers out of ctypes reference cycles."""
    if length < 64 * 1024:
        return (length if incoming else payload), None
    # python-libusb1 3.4 casts a ctypes array to void*, creating a self-cycle
    # that retains its exporter until cyclic GC runs. Let that cycle reference
    # only a non-owning view. The exact-sized, non-resizable allocation stays
    # pinned by transfer.user_data through completion (including async cancel).
    owner = (ctypes.create_string_buffer(length) if incoming
             else ctypes.create_string_buffer(payload, length))
    view = type(owner).from_address(ctypes.addressof(owner))
    return view, owner


def _configuration(raw, value):
    for config in raw.iterConfigurations():
        if value == config.getConfigurationValue() or not value:
            return config
    raise ValueError("找不到当前 USB 配置")


def _describe(raw) -> Device:
    bus, address = raw.getBusNumber(), raw.getDeviceAddress()
    try:
        ports = ".".join(map(str, raw.getPortNumberList()))
    except usb1.USBError:
        ports = ""
    key = f"{bus}-{ports or '0'}@{address}"
    vid, pid = raw.getVendorID(), raw.getProductID()
    name = None
    active = 0
    # Descriptor reads can fail on a busy device. Keep it visible for diagnostics.
    with suppress(usb1.USBError, UnicodeError):
        with closing(raw.open()) as handle:
            active = handle.getConfiguration()
            name = handle.getProduct()
    config = _configuration(raw, active)
    settings = [setting for interface in config for setting in interface
                if setting.getAlternateSetting() == 0]
    if not settings or len(settings) != config.getNumInterfaces():
        raise ValueError("USB 接口描述符不完整")
    return Device(
        key=key, name=" ".join((name or "").split()) or f"USB {vid:04x}:{pid:04x}",
        # usbip-win2 rejects UNKNOWN. Prefer full speed to an invented SuperSpeed.
        vid=vid, pid=pid, bcd=raw.getbcdDevice(), speed=_SPEED.get(raw.getDeviceSpeed(), 2),
        device_class=raw.getDeviceClass(), subclass=raw.getDeviceSubClass(),
        protocol=raw.getDeviceProtocol(), config=config.getConfigurationValue(),
        num_configs=raw.getNumConfigurations(),
        interfaces=tuple((s.getClass(), s.getSubClass(), s.getProtocol()) for s in settings),
    )


async def _finish(awaitable):
    """Do not let cancellation race a blocking configuration change or close."""
    task = asyncio.ensure_future(awaitable)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            # An UNLINK can be followed by disconnect while the worker runs.
            cancelled = True
        except Exception:
            break
    if cancelled:
        with suppress(Exception):
            task.result()
        raise asyncio.CancelledError
    return task.result()


class Hardware:
    def __init__(self, capture=False):
        self.capture = capture
        self._devices = {}
        self._scan_lock = threading.Lock()
        self._ctx = usb1.USBContext()
        try:
            self._ctx.open()
        except OSError:
            if sys.platform != "darwin":
                raise
            # usb1 already checks Apple Silicon's /opt/homebrew path.
            try:
                usb1.loadLibrary(ctypes.CDLL("/usr/local/opt/libusb/lib/libusb-1.0.dylib"))
            except OSError as exc:
                raise RuntimeError("未找到可用的 libusb，请安装 brew install libusb，检查 Python 架构。") from exc
            self._ctx.open()
        self._stop = threading.Event()
        self._events = threading.Thread(target=self._pump, name="LabUSB-events", daemon=True)
        self._events.start()

    def _pump(self):
        while not self._stop.is_set():
            try:
                self._ctx.handleEventsTimeout(0.25)
            except usb1.USBErrorInterrupted:
                continue
            except usb1.USBError as exc:
                log.warning("USB 事件处理异常 %s", exc)
                self._stop.wait(0.25)

    def scan(self) -> list[Device]:
        with self._scan_lock:
            if self._stop.is_set():
                raise RuntimeError("USB 服务已关闭")
            return self._scan()

    def _scan(self):
        # python-libusb1 3.4 retains a native reference in each USBDevice.
        # While retained, the pointer identifies this attachment even if an
        # identical device later appears at the same port and address.
        existing = {raw.device_p: (info, raw) for info, raw in self._devices.values()}
        found = {}
        for raw in self._ctx.getDeviceIterator(skip_on_error=True):
            if raw.getDeviceClass() == 9:  # Never offer hubs, including root hubs.
                continue
            if raw.device_p in existing:
                info, original = existing[raw.device_p]
                found[info.key] = (info, original)
                continue
            try:
                info = _describe(raw)
            except (usb1.USBError, ValueError) as exc:
                log.warning("忽略无法读取的 USB 设备 %04x:%04x (%s)",
                            raw.getVendorID(), raw.getProductID(), exc)
                continue
            found[info.key] = (info, raw)
        self._devices = found  # Atomically publish a new snapshot to open().
        return [info for info, _ in found.values()]

    async def open(self, device: Device) -> Handle:
        # Keep the original libusb_device reference. Never reopen by VID/PID:
        # even an identical replacement must first be selected by the user.
        entry = self._devices.get(device.key)
        if entry is None or entry[0] is not device:
            raise RuntimeError("设备列表已变化，请重新选择设备")
        handle = Handle(entry[1], device.config)
        try:
            await _finish(asyncio.to_thread(handle._claim, self.capture))
            # The claim can overlap a scan. Do not publish a stale handle if a
            # device was removed or replaced while the OS was claiming it.
            if self._devices.get(device.key, (None,))[0] is not device:
                raise RuntimeError("设备在连接期间已更换，请重新选择设备")
        except BaseException as exc:
            await handle.close()
            if isinstance(exc, usb1.USBErrorNoDevice):
                raise RuntimeError("设备已拔出或重新枚举，请重新选择设备") from exc
            if isinstance(exc, usb1.USBError):
                hint = ("macOS 可能未授权整机独占，或系统驱动不支持释放。"
                        if self.capture else "如需临时释放系统驱动，可尝试 --capture（会影响整台 USB 设备）。")
                raise RuntimeError(f"无法打开 {device.name} ({exc})。请关闭占用它的应用。{hint}") from exc
            raise
        return handle

    def close(self):
        with self._scan_lock:
            if self._stop.is_set():
                return
            self._stop.set()
            self._events.join()
            self._devices.clear()
            self._ctx.close()


class Handle:
    def __init__(self, raw, config):
        self._raw = raw
        self._original = config
        self._configs = {}
        for descriptor in raw.iterConfigurations():
            settings = {}
            for interface in descriptor:
                for setting in interface:
                    settings[setting.getNumber(), setting.getAlternateSetting()] = {
                        ep.getAddress(): ep.getAttributes() & usb1.TRANSFER_TYPE_MASK
                        for ep in setting
                    }
            if settings and all((n, 0) in settings for n, _ in settings):
                self._configs[descriptor.getConfigurationValue()] = settings
        if config not in self._configs:
            raise RuntimeError("USB 配置缺少默认接口设置")
        self._select(config)
        self._usb = None
        self._capture = False
        self._detached = None
        self._claimed = []
        self._lock = asyncio.Lock()
        self._pending = {}
        self._cancelling = set()
        self._loop = asyncio.get_running_loop()

    def _claim(self, capture):
        self._capture = capture
        self._usb = usb = self._raw.open()
        current = usb.getConfiguration()
        if not current:
            usb.setConfiguration(self._config)
        elif current != self._config:
            raise RuntimeError("USB 配置已变化，请重新扫描")
        self._claim_interfaces()

    def _select(self, config):
        self._config = self._active = config
        self._settings = self._configs[config]
        self._alt = {n: 0 for n, _ in self._settings}

    def _claim_interfaces(self):
        usb = self._usb
        # macOS captures the entire device. Detach once, before any claims,
        # and reattach only after every interface has been released.
        if self._capture and self._detached is None:
            for n in self._alt:
                if usb.kernelDriverActive(n):
                    usb.detachKernelDriver(n)
                    self._detached = n
                    break
        for n in self._alt:
            usb.claimInterface(n)
            self._claimed.append(n)

    def _release_interfaces(self):
        while self._claimed:
            self._usb.releaseInterface(self._claimed[-1])
            self._claimed.pop()

    def _change_config(self, config):
        self._release_interfaces()
        if self._usb.getConfiguration() != config:
            self._usb.setConfiguration(config)
        self._select(config)
        self._claim_interfaces()

    def _switch(self, config):
        previous, active, alts = self._config, self._active, self._alt.copy()
        try:
            self._change_config(config)
        except usb1.USBError as exc:
            try:
                self._change_config(previous)
                self._active = active
                for n, alt in alts.items():
                    if alt:
                        self._set_alt(n, alt)
            except usb1.USBError:
                log.warning("无法恢复 USB 配置，正在关闭设备")
                self._release()
                raise usb1.USBErrorNoDevice from exc
            raise

    def _release(self):
        while self._claimed:
            with suppress(usb1.USBError):
                self._usb.releaseInterface(self._claimed.pop())
        if self._config != self._original:
            try:
                self._usb.setConfiguration(self._original)
            except usb1.USBError as exc:
                log.warning("USB 配置恢复失败，请重新插拔设备 (%s)", exc)
        if self._detached is not None:
            try:
                self._usb.attachKernelDriver(self._detached)
            except usb1.USBError as exc:
                log.warning("系统驱动恢复失败，请重新插拔设备 (%s)", exc)
        self._usb.close()
        self._usb = None

    def _endpoint(self, address):
        if self._active:
            for pair in self._alt.items():
                endpoints = self._settings[pair]
                if address in endpoints:
                    return endpoints[address]
        return None

    async def _control(self, kind, code, value, index, length):
        # Virtual address and hub requests must never reach the physical bus.
        if (kind, code) == (0, 5):  # SET_ADDRESS
            return Reply(0 if value <= 127 and not (index or length) else -32)
        if (kind, code, value) == (0x23, 3, 4):  # SET_FEATURE(PORT_RESET) on virtual hub
            return Reply(-32 if length else 0)
        if (kind, code) == (0x80, 8):  # GET_CONFIGURATION
            return Reply(0, 1, bytes([self._active])) if length == 1 else Reply(-32)
        if (kind, code) == (0, 9):  # SET_CONFIGURATION
            if index or length or (value and value not in self._configs):
                return Reply(-32)
            if self._pending:
                return Reply(-16)
            if value and value != self._config:
                await _finish(asyncio.to_thread(self._switch, value))
                return Reply()
            # Logical configuration zero disables data endpoints while retaining
            # ownership of the device until the client disconnects.
            for n, alt in self._alt.items():
                if alt:
                    await _finish(asyncio.to_thread(self._set_alt, n, 0))
            self._active = value
            return Reply()
        if (kind, code) == (1, 11):  # SET_INTERFACE
            if not self._active or (index, value) not in self._settings or length:
                return Reply(-32)
            if self._alt[index] != value:
                if any(x.getEndpoint() in self._settings[index, self._alt[index]]
                       for x in self._pending):
                    return Reply(-16)
                await _finish(asyncio.to_thread(self._set_alt, index, value))
            return Reply()
        if (kind, code, value) == (2, 1, 0):  # CLEAR_FEATURE(ENDPOINT_HALT)
            if length or self._endpoint(index) is None:
                return Reply(-32)
            await _finish(asyncio.to_thread(self._usb.clearHalt, index))
            return Reply()
        return None

    def _set_alt(self, n, alt):
        self._usb.setInterfaceAltSetting(n, alt)
        self._alt[n] = alt

    @staticmethod
    def _reply(transfer, req):
        status = _STATUS.get(transfer.getStatus(), -5)
        if req.iso:
            # libusb_transfer.actual_length is undefined for ISO. Each packet
            # sits at its requested offset even when the previous one was short.
            packets = transfer.getISOSetupList()
            if len(packets) != len(req.iso):
                return Reply(-5)
            result, chunks = [], []
            offset = 0
            buf = memoryview(transfer.getBuffer())
            for length, packet in zip(req.iso, packets):
                count = packet["actual_length"]
                code = _STATUS.get(packet["status"], -5)
                if not 0 <= count <= length:
                    count, code = 0, -75
                if req.incoming:
                    chunks.append(buf[offset:offset + count])
                result.append((count, code or status))
                offset += length
            return Reply(status, sum(n for n, _ in result), b"".join(chunks), tuple(result))
        actual = transfer.getActualLength()
        expected = req.length if req.endpoint else int.from_bytes(req.setup[6:], "little")
        if not 0 <= actual <= expected:
            status, actual = -75, 0
        if not status and req.incoming and actual < expected and req.flags & _SHORT_NOT_OK:
            status = -121  # EREMOTEIO
        # Slice a view, not a bytearray: materialize a single independent copy
        # for the network writer before the transfer releases its storage.
        data = bytes(memoryview(transfer.getBuffer())[:actual]) if req.incoming and actual else b""
        return Reply(status, actual, data)

    def _complete(self, transfer, req):
        future = self._pending.pop(transfer)
        if transfer in self._cancelling:
            self._cancelling.remove(transfer)
            future.set_result(Reply(-104))
            return
        try:
            future.set_result(self._reply(transfer, req))
        except Exception:
            log.exception("读取 USB 传输结果失败")
            future.set_result(Reply(-5))

    def _cancel(self, transfer):
        if transfer not in self._cancelling:
            with suppress(usb1.USBError):
                transfer.cancel()
                self._cancelling.add(transfer)

    async def submit(self, req: Request) -> Reply:
        if not 0 <= req.endpoint <= 15 or req.length < 0:
            return Reply(-22)
        length = sum(req.iso) if req.iso else req.length
        if req.iso and (not req.endpoint or length > req.length or min(req.iso) <= 0):
            return Reply(-22)
        if len(req.payload) != (0 if req.incoming else length):
            return Reply(-22)
        address = req.endpoint | (0x80 if req.incoming else 0)

        def callback(transfer):
            self._loop.call_soon_threadsafe(self._complete, transfer, req)

        # Only guard setup and configuration. Many transfers can be in flight.
        try:
            async with self._lock:
                if self._usb is None:
                    return Reply(-19)
                if req.endpoint == 0:
                    if len(req.setup) != 8:
                        return Reply(-22)
                    setup = struct.unpack("<BBHHH", req.setup)
                    if setup[4] > length or (setup[4] and bool(setup[0] & 0x80) != req.incoming):
                        return Reply(-22)
                    reply = await self._control(*setup)
                    if reply is not None:
                        return reply
                    transfer = self._usb.getTransfer()
                    buffer = setup[4] if req.incoming else req.payload[:setup[4]]
                    transfer.setControl(*setup[:4], buffer, callback=callback, timeout=5000)
                else:
                    kind = self._endpoint(address)
                    if kind is None:
                        return Reply(-32)
                    if bool(req.iso) != (kind == usb1.TRANSFER_TYPE_ISOCHRONOUS):
                        return Reply(-22)
                    buffer, owner = _data_buffer(length, req.incoming, req.payload)
                    if kind == usb1.TRANSFER_TYPE_BULK:
                        zlp = not req.incoming and bool(req.flags & _ZERO_PACKET) and req.length > 0
                        transfer = self._usb.getTransfer(add_zero_packet=zlp)
                        transfer.setBulk(address, buffer, callback=callback, user_data=owner)
                    elif kind == usb1.TRANSFER_TYPE_INTERRUPT:
                        transfer = self._usb.getTransfer()
                        transfer.setInterrupt(address, buffer, callback=callback, user_data=owner)
                    elif kind == usb1.TRANSFER_TYPE_ISOCHRONOUS:
                        transfer = self._usb.getTransfer(iso_packets=len(req.iso))
                        transfer.setIsochronous(address, buffer, callback=callback, user_data=owner,
                                                iso_transfer_length_list=req.iso)
                    else:
                        return Reply(-95)
                transfer.submit()
                # _complete runs on this loop, never inline in the libusb callback.
                self._pending[transfer] = future = self._loop.create_future()
        except usb1.USBError as exc:
            return Reply(_ERRORS.get(exc.value, -5))
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            if not future.done():
                self._cancel(transfer)
                # UNLINK can reply immediately, but keep the session's in-flight
                # bytes charged until libusb is actually done with the buffer.
                await _finish(future)
            raise

    async def _close(self):
        async with self._lock:
            if self._usb is None:
                return
            for transfer in self._pending:
                self._cancel(transfer)
            # Native cancellation is asynchronous. Closing a live handle races
            # callbacks, so keep the handle and buffers alive until they drain.
            if self._pending:
                await asyncio.gather(*self._pending.values())
            await asyncio.to_thread(self._release)

    async def close(self):
        await _finish(self._close())
