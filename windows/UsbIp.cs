using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Text.RegularExpressions;

namespace LabUsb
{
    sealed class Device
    {
        public string Bus { get; set; }
        public string Name { get; set; }
        public string Vid { get; set; }
        public string Pid { get; set; }
        public string Session { get; set; }
        public string RetryHint { get; set; }
        public bool Armed { get { return !String.IsNullOrEmpty(RetryHint); } }
        public bool CanDisconnect { get { return Connected || Armed; } }
        public string Slot { get { return ScopedBus ? Bus.Split('.')[0] : Bus; } }
        // 0.4 ties IMPORT to this export using the first six session bytes.
        // Older numeric USB/IP IDs remain valid for manual operations only.
        public bool ScopedBus
        {
            get
            {
                if (Session == null || !Regex.IsMatch(Session, @"\A[0-9a-f]{16}\z") || !UsbIp.ValidBus(Bus))
                    return false;
                string[] parts = Bus.Split('.');
                ushort slot;
                if (parts.Length != 7 || !parts[0].StartsWith("1-", StringComparison.Ordinal) ||
                    parts[0][2] == '0' || !UInt16.TryParse(parts[0].Substring(2), out slot)) return false;
                for (int i = 0; i < 6; i++)
                    if (parts[i + 1] != Convert.ToByte(Session.Substring(2*i, 2), 16).ToString("D3",
                        System.Globalization.CultureInfo.InvariantCulture)) return false;
                return true;
            }
        }
        public bool Offline { get; set; }
        public int Interfaces { get; set; }
        public int Speed { get; set; }
        public int Port { get; set; }
        public bool StatusKnown { get; set; }
        public bool Connected { get { return Port > 0; } }
        public bool CanAttach { get { return StatusKnown && !Connected && !Offline; } }
        public string HardwareId { get { return Vid + ":" + Pid; } }
        public string State { get { return Connected ? (Offline ? "本机端口  P" : "已连接  ·  P") + Port :
            Offline ? "上次可见" : StatusKnown ? "未连接" : "状态未知"; } }

        // The server never reuses a bus ID inside a session. Legacy USB/IP
        // servers do not provide this guarantee, so never carry a check mark.
        public bool Matches(Device other)
        {
            return Bus == other.Bus && HardwareId == other.HardwareId && Session == other.Session;
        }

        public bool SameRow(Device other)
        {
            return Matches(other) && Name == other.Name && RetryHint == other.RetryHint &&
                Port == other.Port && Speed == other.Speed &&
                Interfaces == other.Interfaces && Offline == other.Offline && StatusKnown == other.StatusKnown;
        }

        public Device LastSeen()
        {
            var copy = (Device)MemberwiseClone();
            copy.StatusKnown = false;
            copy.Offline = true;
            copy.Port = 0;
            return copy;
        }
        public string Rate
        {
            get
            {
                switch (Speed)
                {
                    case 1: return "1.5 Mb/s";
                    case 2: return "12 Mb/s";
                    case 3: return "480 Mb/s";
                    case 5: return "5 Gb/s";
                    case 6: return "10 Gb/s+";
                    default: return "—";
                }
            }
        }
    }

    // USB/IP 1.1.1 OP_REQ_DEVLIST. No USB driver, attach, or device reset is
    // involved in discovery. Keep a single deadline across all partial reads.
    static class UsbIp
    {
        public const int Service = 3240;
        static readonly byte[] Request = { 1, 17, 128, 5, 0, 0, 0, 0 };

        public static IPAddress Address(string host)
        {
            IPAddress address;
            if (!IPAddress.TryParse(host, out address) ||
                address.AddressFamily != AddressFamily.InterNetwork ||
                address.ToString() != host || address.GetAddressBytes()[0] == 0 ||
                address.GetAddressBytes()[0] >= 224)
                throw new FormatException("请输入 Mac 的 IPv4 地址，例如 192.168.1.20。");
            return address;
        }

        public static bool ValidBus(string value)
        {
            return value != null && Regex.IsMatch(value, @"\A[0-9]{1,5}-[0-9]{1,5}(?:\.[0-9]{1,3})*\z") &&
                value.Length < 32;
        }

        public static List<Device> Query(string host, out string local, int service = Service, int timeout = 5500)
        {
            local = null;
            var clock = Stopwatch.StartNew();
            using (var client = new TcpClient(AddressFamily.InterNetwork))
            {
                var connecting = client.BeginConnect(Address(host), service, null, null);
                using (var ready = connecting.AsyncWaitHandle)
                    if (!ready.WaitOne(timeout)) throw new TimeoutException("连接 Mac 超时。");
                client.EndConnect(connecting);
                local = ((IPEndPoint)client.Client.LocalEndPoint).Address.ToString();
                using (var stream = client.GetStream())
                {
                    stream.WriteTimeout = timeout;
                    stream.Write(Request, 0, Request.Length);
                    return ReadList(delegate(int size) {
                        var data = new byte[size];
                        int received = 0;
                        while (received < size)
                        {
                            int left = timeout - (int)clock.ElapsedMilliseconds;
                            if (left <= 0) throw new TimeoutException("读取设备列表超时。");
                            stream.ReadTimeout = left;
                            int n = stream.Read(data, received, size - received);
                            if (n == 0) throw new EndOfStreamException("Mac 提前关闭了连接，请检查授权地址。");
                            received += n;
                        }
                        return data;
                    });
                }
            }
        }

        static uint Number(byte[] b, int offset)
        {
            return (uint)((b[offset] << 24) | (b[offset + 1] << 16) | (b[offset + 2] << 8) | b[offset + 3]);
        }

        static string Field(byte[] b, int offset, int size)
        {
            int end = Array.IndexOf(b, (byte)0, offset, size);
            return Encoding.UTF8.GetString(b, offset, end < 0 ? size : end - offset);
        }

        internal static List<Device> ReadList(Func<int, byte[]> read)
        {
            byte[] header = read(8);
            if (Number(header, 0) != 0x01110005) throw new InvalidDataException("需要 USB/IP 1.1.1 服务端。");
            if (Number(header, 4) != 0) throw new InvalidDataException("Mac 拒绝了列表请求，请检查授权。");
            uint count = Number(read(4), 0);
            if (count > 512) throw new InvalidDataException("设备数量超出限制。");
            var devices = new List<Device>();
            var buses = new HashSet<string>();
            string firstSession = null;
            for (int i = 0; i < count; i++)
            {
                byte[] d = read(312);
                string bus = Field(d, 256, 32);
                if (!ValidBus(bus) || !buses.Add(bus)) throw new InvalidDataException("设备编号格式错误或重复。");
                int interfaces = d[311];
                byte[] descriptors = read(4 * interfaces);
                string path = Field(d, 0, 256);
                string name = path.StartsWith("/labusb/", StringComparison.Ordinal) ? path.Substring(8) : "";
                string session = null;
                if (name.StartsWith("v2/", StringComparison.Ordinal))
                {
                    var tag = Regex.Match(name, @"\Av2/([0-9a-f]{16})/");
                    if (!tag.Success) throw new InvalidDataException("Mac 共享会话标识无效。");
                    session = tag.Groups[1].Value;
                    name = name.Substring(tag.Length);
                }
                if (i == 0) firstSession = session;
                else if (session != firstSession) throw new InvalidDataException("列表包含不同的共享会话。");
                name = Regex.Replace(name, @"[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]", "").Trim();
                if (name == "")
                {
                    name = "USB 设备";
                    for (int k = 0; k < descriptors.Length; k += 4)
                        if (descriptors[k] == 0xfe && descriptors[k + 1] == 3)
                            name = "USBTMC 测量仪器";
                }
                devices.Add(new Device {
                    Name = name, Bus = bus, Session = session, Interfaces = interfaces, Speed = (int)Number(d, 296),
                    Vid = (d[300] * 256 + d[301]).ToString("X4"), Pid = (d[302] * 256 + d[303]).ToString("X4")
                });
            }
            return devices;
        }
    }
}
