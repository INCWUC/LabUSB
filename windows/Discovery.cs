using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Net;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;

namespace LabUsb
{
    sealed class NearbyMac
    {
        public string Address, Code, State;
        public string Label
        {
            get
            {
                string status = State == "ready" ? "已授权" : State == "waiting" ? "待授权" : "占用中";
                return "Mac  " + Code + "     ·     " + Address + "     ·     " + status;
            }
        }
    }

    // Discovery is an address hint, never a trusted device list or a request
    // to import a device. Only data received from the socket supplies the IP.
    sealed class Discovery
    {
        internal const int Port = 3241;
        public static readonly string ClientCode = Hex(3).ToUpperInvariant();
        static readonly Regex Response = new Regex(@"\ALabUSB/1 here ([0-9a-f]{32}) ([0-9A-F]{6}) (ready|waiting|busy)\z");
        readonly Dictionary<string, NearbyMac> nearby = new Dictionary<string, NearbyMac>();
        readonly Dictionary<string, long> seen = new Dictionary<string, long>();

        static string Hex(int size)
        {
            var bytes = new byte[size];
            using (var generator = RandomNumberGenerator.Create()) generator.GetBytes(bytes);
            return BitConverter.ToString(bytes).Replace("-", "").ToLowerInvariant();
        }

        public List<NearbyMac> Update(IEnumerable<NearbyMac> replies, long milliseconds)
        {
            foreach (var address in seen.Keys.Where(a => milliseconds - seen[a] >= 18000).ToList())
            {
                nearby.Remove(address);
                seen.Remove(address);
            }
            foreach (var reply in replies)
            {
                if (nearby.Count >= 64 && !nearby.ContainsKey(reply.Address)) continue;
                nearby[reply.Address] = reply;
                seen[reply.Address] = milliseconds;
            }
            return nearby.Values.OrderBy(m => m.State == "ready" ? 0 : m.State == "waiting" ? 1 : 2)
                .ThenBy(m => m.Address, StringComparer.Ordinal).ToList();
        }

        static bool IsLan(IPAddress address)
        {
            if (address == null || address.AddressFamily != AddressFamily.InterNetwork) return false;
            var b = address.GetAddressBytes();
            return b[0] == 10 || (b[0] == 172 && b[1] >= 16 && b[1] <= 31) ||
                   (b[0] == 192 && b[1] == 168) || (b[0] == 169 && b[1] == 254);
        }

        internal sealed class Target
        {
            public readonly IPAddress Local, Destination;
            public readonly int Service;
            readonly uint mask;
            readonly bool loopback;

            Target(IPAddress local, IPAddress destination, uint mask, int service, bool test)
            {
                Local = local; Destination = destination; Service = service; this.mask = mask; loopback = test;
            }

            public static Target Loopback(int service)
            {
                if (service < 1 || service > 65535) throw new ArgumentOutOfRangeException("service");
                return new Target(IPAddress.Loopback, IPAddress.Loopback, 0, service, true);
            }

            static uint Number(IPAddress address)
            {
                var b = address.GetAddressBytes();
                return ((uint)b[0] << 24) | ((uint)b[1] << 16) | ((uint)b[2] << 8) | b[3];
            }

            public static Target ForInterface(IPAddress address, IPAddress netmask)
            {
                if (!IsLan(address) || netmask == null || netmask.AddressFamily != AddressFamily.InterNetwork) return null;
                uint mask = Number(netmask), host = ~mask;
                if (mask == 0 || host < 3 || (host & (host + 1)) != 0) return null;
                uint last = Number(address) | host;
                var broadcast = new IPAddress(new [] {
                    (byte)(last >> 24), (byte)(last >> 16), (byte)(last >> 8), (byte)last });
                if (!IsLan(broadcast) || broadcast.Equals(address)) return null;
                return new Target(address, broadcast, mask, Port, false);
            }

            public NearbyMac Parse(IPEndPoint sender, string text, string nonce)
            {
                if (sender.Port != Service) return null;
                var ip = sender.Address;
                if (loopback ? !ip.Equals(Local) : !IsLan(ip) || ip.Equals(Local) || ip.Equals(Destination) ||
                    (Number(ip) & mask) != (Number(Local) & mask) || (Number(ip) & ~mask) == 0) return null;
                var match = Response.Match(text);
                if (!match.Success || nonce != match.Groups[1].Value) return null;
                return new NearbyMac { Address = ip.ToString(), Code = match.Groups[2].Value, State = match.Groups[3].Value };
            }
        }

        public static List<NearbyMac> Find(CancellationToken cancel)
        {
            var targets = new List<Target>();
            foreach (var nic in NetworkInterface.GetAllNetworkInterfaces())
            {
                if (nic.OperationalStatus != OperationalStatus.Up || nic.NetworkInterfaceType == NetworkInterfaceType.Loopback ||
                    nic.NetworkInterfaceType == NetworkInterfaceType.Tunnel || !nic.Supports(NetworkInterfaceComponent.IPv4)) continue;
                try
                {
                    foreach (var ip in nic.GetIPProperties().UnicastAddresses)
                    {
                        if (!IsLan(ip.Address)) continue;
                        var target = Target.ForInterface(ip.Address, ip.IPv4Mask);
                        if (target != null && targets.All(t => !t.Local.Equals(ip.Address))) targets.Add(target);
                    }
                }
                catch (NetworkInformationException) { } // An adapter may be going away.
            }
            return Exchange(targets, cancel);
        }

        public static List<NearbyMac> Exchange(IEnumerable<Target> targets, CancellationToken cancel)
        {
            var macs = new List<NearbyMac>();
            var sockets = new Dictionary<Socket, Target>();
            var nonce = Hex(16);
            var request = Encoding.ASCII.GetBytes("LabUSB/1 find " + nonce + " " + ClientCode);
            try
            {
                foreach (var target in targets.Take(32))
                {
                    if (cancel.IsCancellationRequested) return macs;
                    var socket = new Socket(AddressFamily.InterNetwork, SocketType.Dgram, ProtocolType.Udp);
                    try
                    {
                        socket.Ttl = 1;
                        socket.EnableBroadcast = !IPAddress.IsLoopback(target.Local);
                        socket.Bind(new IPEndPoint(target.Local, 0));
                        socket.Blocking = false;
                        socket.SendTo(request, new IPEndPoint(target.Destination, target.Service));
                        sockets.Add(socket, target);
                    }
                    catch (SocketException) { socket.Dispose(); }
                }
                var watch = Stopwatch.StartNew();
                var data = new byte[96];
                while (sockets.Count > 0 && macs.Count < 64 && watch.ElapsedMilliseconds < 1200 && !cancel.IsCancellationRequested)
                {
                    var readable = sockets.Keys.ToList();
                    Socket.Select(readable, null, null, 100000);
                    foreach (var socket in readable)
                    {
                        EndPoint sender = new IPEndPoint(IPAddress.Any, 0);
                        try
                        {
                            int count = socket.ReceiveFrom(data, ref sender);
                            var mac = sockets[socket].Parse((IPEndPoint)sender, Encoding.ASCII.GetString(data, 0, count), nonce);
                            if (mac != null && macs.All(m => m.Address != mac.Address)) macs.Add(mac);
                        }
                        catch (SocketException ex)
                        {
                            if (ex.SocketErrorCode == SocketError.MessageSize || ex.SocketErrorCode == SocketError.WouldBlock) continue;
                            sockets.Remove(socket);
                            socket.Dispose();
                        }
                    }
                }
                return macs;
            }
            finally { foreach (var socket in sockets.Keys) socket.Dispose(); }
        }
    }
}
