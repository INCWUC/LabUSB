"""No broadcasts: discovery and the desktop worker are tested over loopback or pipes."""
import asyncio
from io import BytesIO
import json
import unittest
from unittest.mock import Mock, patch

from labusb.control import Control
from labusb.discovery import Discovery, LIFETIME, MAX_PEERS
from labusb.model import Device
from worker import serve

HOST = "127.0.0.1"
FIND = b"LabUSB/1 find " + b"e94a" * 8 + b" 0FE194"


class Client(asyncio.DatagramProtocol):
    def __init__(self):
        self.replies = asyncio.Queue()

    def datagram_received(self, data, addr):
        self.replies.put_nowait((data, addr))


class DiscoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_udp_peer_appears_and_expires_but_never_grants_usb_access(self):
        hw = Mock(capture=False)
        c = Control(hw)
        d = c.discovery = Discovery(c.peer_status, bind=HOST, port=0)
        self.addCleanup(d.close)
        state = await c.handle(dict(action="discovery", enabled=True))
        self.assertTrue(state["discovery"]["enabled"])
        server = d.transport.get_extra_info("sockname")
        sock, receiver = await asyncio.get_running_loop().create_datagram_endpoint(
            Client, local_addr=(HOST, 0))
        self.addCleanup(sock.close)
        sock.sendto(FIND, server)
        data, addr = await asyncio.wait_for(receiver.replies.get(), 2)
        self.assertEqual(addr, server)
        self.assertEqual(data, b"LabUSB/1 here " + b"e94a" * 8 + b" " + d.code.encode() + b" waiting")
        self.assertEqual(d.snapshot()["peers"], [{"address": HOST, "code": "0FE194"}])
        self.assertIsNone(c.listener)
        hw.open.assert_not_called()
        _, seen = d.peers[HOST]
        with patch("labusb.discovery.time.monotonic", return_value=seen + LIFETIME + 1):
            self.assertEqual(d.snapshot()["peers"], [])
        state = await c.handle(dict(action="discovery", enabled=False))
        self.assertFalse(state["discovery"]["enabled"])
        self.assertIsNone(d.transport)

    async def test_binding_error_is_nonfatal(self):
        c = Control(Mock(capture=False))
        used, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            Client, local_addr=(HOST, 0))
        self.addCleanup(used.close)
        c.discovery = Discovery(c.peer_status, bind=HOST, port=used.get_extra_info("sockname")[1])
        self.addCleanup(c.discovery.close)
        state = await c.handle(dict(action="discovery", enabled=True))
        self.assertTrue(state["discovery"]["error"])
        self.assertFalse(state["discovery"]["enabled"])
        self.assertFalse(state["address"])
        with self.assertRaises(ValueError):
            await c.handle(dict(action="discovery", enabled="false"))

    async def test_drop_bad_probes_limit_flood_and_disclose_no_usb_details(self):
        c = Control(Mock(capture=False))
        d = c.discovery
        sock = d.transport = Mock()
        src = ("192.168.1.10", 21643)
        for bad in (FIND + b"\n", FIND[:-1], FIND.replace(b"0FE194", b"0fe194"),
                    FIND + b"\x00", b"A" * 65536):
            d.receive(bad, src)
        for bad in ((HOST, 1156), ("8.8.8.8", 44456), ("10.1.2.3", 7)):
            d.receive(FIND, bad)
        sock.sendto.assert_not_called()
        c.export = Mock(peer=src[0])
        with patch("labusb.discovery.time.monotonic", return_value=10):
            d.receive(FIND, src)
            d.receive(FIND, src)
            self.assertEqual(sock.sendto.call_count, 1)
            self.assertTrue(sock.sendto.call_args.args[0].endswith(b" ready"))
            for n in range(1, 50):
                d.receive(FIND, (f"192.168.5.{n}", 49501))
            self.assertEqual(len(d.snapshot()["peers"]), MAX_PEERS)
            self.assertTrue(sock.sendto.call_args.args[0].endswith(b" busy"))
        d.close()
        self.assertFalse(d.snapshot()["peers"])

    async def test_worker_protocol_and_eof_teardown(self):
        hw = Mock(capture=False)
        hw.scan.return_value = [Device("A", "仪器", 1, 2, 0x100, 3, 0, 0, 0, 1, 1, ((255,0,0),))]
        c = Control(hw, port=0)
        output = BytesIO()
        request = dict(action="apply", selected=["fixed"], peer="192.168.0.8", version=1)
        source = BytesIO(b'bad\n{"action":"scan"}\n' + json.dumps(request).encode() + b'\n')
        with patch("labusb.control.route_to", return_value=HOST), \
                patch("labusb.control.secrets.token_hex", side_effect=["fixed", "0123456789abcdef"]):
            await serve(c, source, output, discovery=False)
        bad, scanned, shared = map(json.loads, output.getvalue().splitlines())
        self.assertFalse(bad["ok"])
        self.assertEqual(scanned["state"]["devices"][0]["name"], "仪器")
        self.assertEqual(shared["state"]["devices"][0]["bus"], "1-1")
        self.assertIsNone(c.listener)
        self.assertIsNone(c.discovery.transport)
        hw.open.assert_not_called()
