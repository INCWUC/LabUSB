using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;

namespace LabUsb
{
    // Loopback and fake CLI only. Never install a driver or attach a USB device.
    static class TestSuite
    {
        const string Host = "192.168.0.11";
        const string Session = "0123456789abcdef";
        const string OtherSession = "abffca12a932fe12";
        const string Ports = @"Imported USB devices
====================
Port 02: device in use at High Speed(480Mbps)
         Generic : Instrument (1abc:0001)
           -> usbip://192.168.0.11:3240/1-1
           -> remote bus/dev: 001/001
           -> serial: ABC
           -> mode: zero-copy
Port 12: device in use at Full Speed(12Mbps)
         Other : Device (1abc:0001)
           -> usbip://192.168.0.110:3240/1-1
           -> remote bus/dev: 001/001
           -> serial:
           -> mode: low-latency
";
        static int passed;

        static void Check(bool ok, string what)
        {
            if (!ok) throw new Exception("Failed: " + what);
            Console.WriteLine("PASS " + what);
            passed++;
        }

        static void Reject<T>(Action action, string what) where T : Exception
        {
            try { action(); }
            catch (T) { Check(true, what); return; }
            throw new Exception("Did not reject: " + what);
        }

        static byte[] Descriptor(string bus, string product, byte id)
        {
            var d = new byte[316];
            Encoding.UTF8.GetBytes("/labusb/" + product).CopyTo(d, 0);
            Encoding.ASCII.GetBytes(bus).CopyTo(d, 256);
            d[299] = 3; d[300] = 0x1A; d[301] = 0xbc; d[303] = id;
            d[311] = 1; d[312] = 0xfe; d[313] = 3;
            return d;
        }

        static List<Device> Read(byte[] packet)
        {
            using (var stream = new MemoryStream(packet))
            using (var reader = new BinaryReader(stream))
                return UsbIp.ReadList(reader.ReadBytes);
        }

        static void Network(byte[] packet)
        {
            var listener = new TcpListener(IPAddress.Loopback, 0);
            listener.Start();
            int port = ((IPEndPoint)listener.LocalEndpoint).Port;
            try
            {
                var responder = Task.Run(delegate {
                    using (var client = listener.AcceptTcpClient())
                    using (var stream = client.GetStream())
                    {
                        stream.ReadTimeout = 2000;
                        byte[] header = new BinaryReader(stream).ReadBytes(8);
                        Check(BitConverter.ToString(header) == "01-11-80-05-00-00-00-00", "USB/IP 1.1.1 request");
                        stream.Write(packet, 0, 23);
                        Thread.Sleep(25);
                        stream.Write(packet, 23, packet.Length - 23);
                    }
                });
                string local;
                var result = UsbIp.Query("127.0.0.1", out local, port);
                responder.GetAwaiter().GetResult();
                Check(result.Count == 2 && local == "127.0.0.1", "fragmented TCP reply");
                Reject<IOException>(() => UsbIp.Query("127.0.0.1", out local, port, 160), "silent server deadline");
            }
            finally { listener.Stop(); }
        }

        static async Task DriverLogic(List<Device> devices)
        {
            var calls = new List<string>();
            Func<string,Task<string>> run = command => {
                calls.Add(command); return Task.FromResult(command == "port" ? Ports : "");
            };
            var imported = Driver.Ports(Host, Ports);
            Check(imported.Count == 1 && imported[0].Port == 2, "scope ports to exact host");
            Check(Driver.Ports(Host, Ports.Replace(":3240", ":3241")).Count == 0, "scope to service");
            Check(Driver.Ports(Host, "").Count == 0, "no imported devices");
            Reject<InvalidDataException>(() => Driver.Ports(Host, Ports.Replace("Port 02", "Port 00")), "port zero");
            Reject<InvalidDataException>(() => Driver.Ports(Host, Ports.Replace("Port 12", "Port 02")), "duplicate port");
            await Driver.Change(Host, devices[1], true, run, _ => devices);
            await Driver.Change(Host, imported[0], false, run);
            Check(String.Join("|", calls) == "port|attach --once -r 192.168.0.11 -b 1-2|port|detach -p 2",
                "only precise one-shot commands");
            calls.Clear();
            var stale = new Device { Bus = "1-1", Vid = "1ABC", Pid = "0001", Port = 12 };
            Reject<InvalidOperationException>(() => Driver.Change(Host, stale, false, run).GetAwaiter().GetResult(), "reused port");
            stale.Bus = "1-2";
            Reject<InvalidOperationException>(() => Driver.Change(Host, stale, true, run, _ => devices).GetAwaiter().GetResult(), "changed product");
            stale.Pid = devices[1].Pid;
            stale.Name = devices[1].Name;
            stale.Session = OtherSession;
            Reject<InvalidOperationException>(() => Driver.Change(Host, stale, true, run, _ => devices).GetAwaiter().GetResult(),
                "same product, same slot, different session");
            Check(calls.All(c => c == "port"), "no mutation on mismatch");
        }

        static void DiscoveryChecks()
        {
            var local = IPAddress.Parse("192.168.2.11");
            var target = Discovery.Target.ForInterface(local, IPAddress.Parse("255.255.254.0"));
            Check(target.Destination.ToString() == "192.168.3.255" && target.Service == 3241,
                "directed broadcast uses the actual subnet mask");
            Check(Discovery.Target.ForInterface(IPAddress.Loopback, IPAddress.Parse("255.0.0.0")) == null &&
                  Discovery.Target.ForInterface(IPAddress.Parse("198.51.100.12"), IPAddress.Parse("255.255.255.0")) == null &&
                  Discovery.Target.ForInterface(local, IPAddress.Parse("255.255.255.254")) == null &&
                  Discovery.Target.ForInterface(local, IPAddress.Parse("255.255.13.0")) == null,
                "no discovery on public, loopback, invalid or point-to-point networks");
            string nonce = new String('a', 32);
            string reply = "LabUSB/1 here " + nonce + " 012ABC waiting";
            var sender = new IPEndPoint(IPAddress.Parse("192.168.3.68"), 3241);
            var match = target.Parse(sender, reply, nonce);
            Check(match.Address == "192.168.3.68" && match.Code == "012ABC" && match.State == "waiting",
                "discovery validates peer and uses the source address");
            Check(target.Parse(new IPEndPoint(local, 3241), reply, nonce) == null &&
                target.Parse(new IPEndPoint(sender.Address, 1234), reply, nonce) == null &&
                target.Parse(new IPEndPoint(IPAddress.Parse("192.168.4.1"), 3241), reply, nonce) == null &&
                target.Parse(new IPEndPoint(target.Destination, 3241), reply, nonce) == null,
                "reject local, wrong port, foreign subnet and broadcast replies");
            Check(target.Parse(sender, reply, new string('b', 32)) == null &&
                target.Parse(sender, reply + "\n", nonce) == null &&
                target.Parse(sender, reply.Replace("012ABC", "012abc"), nonce) == null &&
                target.Parse(sender, reply.Replace("waiting", "error"), nonce) == null,
                "reject stale responses and invalid discovery grammar");
            var catalog = new Discovery();
            var peers = catalog.Update(new[] { match, match }, 0);
            var updated = target.Parse(sender, reply.Replace("waiting", "ready"), nonce);
            Check(peers.Count == 1 && catalog.Update(new[] { updated }, 4000).Single().State == "ready",
                "deduplicate and update discovery state by IPv4");
            Check(catalog.Update(new NearbyMac[0], 21999).Count == 1 && catalog.Update(new NearbyMac[0], 22000).Count == 0,
                "expire vanished Mac after 18 seconds");
            using (var responder = new UdpClient(new IPEndPoint(IPAddress.Loopback, 0)))
            {
                responder.Client.ReceiveTimeout = 3000;
                var loopback = Discovery.Target.Loopback(((IPEndPoint)responder.Client.LocalEndPoint).Port);
                var receive = Task.Run(delegate {
                    IPEndPoint origin = null;
                    string message = Encoding.ASCII.GetString(responder.Receive(ref origin));
                    var fields = message.Split(' ');
                    Check(message.StartsWith("LabUSB/1 find ") && fields.Length == 4 && fields[3] == Discovery.ClientCode &&
                        System.Text.RegularExpressions.Regex.IsMatch(message, @"\ALabUSB/1 find [0-9a-f]{32} [0-9A-F]{6}\z"),
                        "wire discovery request contains only nonce and process code");
                    foreach (var id in new [] { "stale", fields[2], fields[2] })
                    {
                        var data = Encoding.ASCII.GetBytes("LabUSB/1 here " + id + " ABC123 busy");
                        responder.Send(data, data.Length, origin);
                    }
                });
                var found = Discovery.Exchange(new[] { loopback }, CancellationToken.None);
                receive.GetAwaiter().GetResult();
                Check(found.Count == 1 && found[0].State == "busy" && found[0].Code == "ABC123" &&
                      found[0].Address == "127.0.0.1", "UDP loopback discovers one valid reply");
            }
        }

        static Snapshot Sample(string id, int count = 2)
        {
            return new Snapshot {
                Local = "192.168.0.28", Ports = new List<Device>(),
                Shared = Enumerable.Range(1, count).Select(n => new Device {
                    Bus = "1-" + n, Session = id, Vid = "1ABC", Pid = "0001", Name = "Identical instrument"
                }).ToList()
            };
        }

        static void RefreshLogic()
        {
            // Isolate the address file inside a new test folder, never %LOCALAPPDATA%.
            string temp = Path.Combine(Environment.CurrentDirectory, "LabUSB.Tests-" + Guid.NewGuid().ToString("N"));
            var store = new RecentAddress(temp);
            var next = new TaskCompletionSource<Snapshot>();
            int reads = 0;
            var window = new Dashboard(store, (ip, automatic) => { reads++; return next.Task; });
            var root = (Grid)window.Content;
            var host = (TextBox)root.FindName("Host");
            var list = (ListBox)root.FindName("Devices");
            var auto = (CheckBox)root.FindName("Automatic");
            var connect = (Button)root.FindName("Attach");
            try
            {
                Check(store.DiscoveryEnabled && store.SetDiscovery(false) && !new RecentAddress(temp).DiscoveryEnabled &&
                      store.SetDiscovery(true) && new RecentAddress(temp).DiscoveryEnabled,
                    "persist discovery opt-out across launches");
                var nearby = (ComboBox)root.FindName("Nearby");
                window.ShowNearby(new List<NearbyMac> {
                    new NearbyMac { Address = Host, State = "waiting", Code = "32FEBA" }
                }, "");
                Check(nearby.Items.Count == 1 && nearby.SelectedIndex < 0 && host.Text == "" && reads == 0,
                    "discovery never overwrites the address or connects");
                nearby.SelectedIndex = 0;
                Check(host.Text == Host && reads == 0 && !connect.IsEnabled,
                    "explicit Mac selection fills IPv4 without any automatic import");
                host.Text = "192.168.0.22";
                Check(nearby.SelectedIndex == -1, "manual IP entry overrides discovered address");
                window.ShowNearby(new List<NearbyMac>(), "已关闭");
                Check(host.Text == "192.168.0.22" && !nearby.IsEnabled, "discovery expiry preserves manual target");
                host.Text = Host;
                window.Execute(null, true).GetAwaiter().GetResult();
                Check(auto.IsChecked == false && reads == 0 && store.Read() == null, "opt-in timer and no startup connection");
                next.SetResult(Sample(Session));
                window.Execute(null).GetAwaiter().GetResult();
                Check(store.Read() == Host && File.ReadAllText(Path.Combine(temp, "LabUSB", "last-ipv4.txt")) == Host,
                    "store only the successful IPv4 address");
                auto.IsChecked = true;
                list.SelectedIndex = 0;
                next = new TaskCompletionSource<Snapshot>();
                var pending = window.Execute(null, true);
                window.Execute(null, true).GetAwaiter().GetResult();
                Check(!pending.IsCompleted && reads == 2 && !connect.IsEnabled && list.IsEnabled, "no overlapping refresh or write");
                list.SelectedIndex = 1;
                next.SetResult(Sample(Session, 3));
                pending.GetAwaiter().GetResult();
                Check(list.Items.Count == 3 && list.SelectedItems.Count == 1 && list.SelectedIndex == 1,
                    "selection changes during refresh survive, new device unselected");
                next = new TaskCompletionSource<Snapshot>();
                next.SetResult(new Snapshot { Local = "192.168.0.28", QueryError = "timeout", Ports = new List<Device>() });
                window.Execute(null, true).GetAwaiter().GetResult();
                Check(!connect.IsEnabled && list.SelectedIndex == 1 && ((Device)list.SelectedItem).Offline,
                    "remember selection offline without allowing attach");
                next = new TaskCompletionSource<Snapshot>();
                next.SetResult(Sample(Session));
                window.Execute(null, true).GetAwaiter().GetResult();
                Check(list.SelectedIndex == 1 && connect.IsEnabled, "same-session recovery enables manual retry");
                next = new TaskCompletionSource<Snapshot>();
                next.SetResult(Sample(OtherSession));
                window.Execute(null, true).GetAwaiter().GetResult();
                Check(list.SelectedIndex < 0 && !connect.IsEnabled, "reset on server restart, even for identical devices");
                next = new TaskCompletionSource<Snapshot>();
                pending = window.Execute(null, true);
                host.Text = "192.168.0.12";
                next.SetResult(Sample(Session));
                pending.GetAwaiter().GetResult();
                Check(!auto.IsChecked.Value && list.Items.Count == 0 && store.Read() == Host, "ignore late reply after address change");
                next = new TaskCompletionSource<Snapshot>();
                next.SetResult(new Snapshot { Local = "192.168.0.28", QueryError = "rejected" });
                window.Execute(null).GetAwaiter().GetResult();
                Check(store.Read() == Host, "failed query never replaces last successful address");
                next = new TaskCompletionSource<Snapshot>();
                next.SetResult(Sample(null));
                window.Execute(null).GetAwaiter().GetResult();
                Check(!auto.IsEnabled && store.Read() == host.Text, "manual-only legacy server support");
                ((Button)root.FindName("Forget")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                Check(host.Text == "" && store.Read() == null && list.Items.Count == 0, "forget action clears address and selections");
            }
            finally
            {
                auto.IsChecked = false;
                store.SetDiscovery(true);
                store.Store(null);
                string appFolder = Path.Combine(temp, "LabUSB");
                if (Directory.Exists(appFolder)) Directory.Delete(appFolder);
                if (Directory.Exists(temp)) Directory.Delete(temp);
            }
        }

        const string Suffix = ".001.035.069.103.137.171";
        static Snapshot Scoped(bool imported)
        {
            var state = Sample(Session);
            foreach (var d in state.Shared) d.Bus += Suffix;
            if (imported) state.Ports.Add(new Device { Bus = "1-1" + Suffix, Vid = "1ABC", Pid = "0001", Port = 2 });
            return state;
        }

        static void ReconnectRules()
        {
            var before = Scoped(true);
            var first = before.Shared[0];
            var retry = new Reconnect();
            Check(first.ScopedBus && first.Slot == "1-1" &&
                new Device { Session = Session, Bus = "1-65535" + Suffix }.ScopedBus, "0.4 bus range and display label");
            Check(new[] { "1-1", "1-01" + Suffix, "1-0" + Suffix, "1-65536" + Suffix, "1-1" + Suffix + ".0",
                "1-1" + Suffix.Replace("171", "172"), "1-1" + Suffix.Replace("001", "1") }
                .All(bus => !new Device { Bus = bus, Session = Session }.ScopedBus), "reject mismatched or malformed session suffix");
            Check(!retry.Register(Host, Sample(Session).Shared[0], before) &&
                !retry.Register(Host, first, Scoped(false)) &&
                !retry.Register(Host, first, new Snapshot { Ports = before.Ports }), "no legacy, missing port or unconfirmed enrollment");
            var calls = new List<string>();
            var latest = Scoped(false);
            latest.Shared[0].Name = "改名后的仪器";
            Driver.Change(Host, first, true, s => { calls.Add(s); return Task.FromResult(""); },
                _ => latest.Shared).GetAwaiter().GetResult();
            Check(calls.Last().EndsWith("-b 1-1" + Suffix), "alias changes preserve exact scoped bus in CLI");
            Check(Driver.Ports(Host, Ports.Replace("3240/1-1", "3240/1-1" + Suffix)).Single().Bus == first.Bus,
                "driver port parser retains full session-bound bus");

            retry.Register(Host, first, before);
            retry.Observe(Host, latest, 0);
            Check(retry.Next(Host, latest, 4999) == null && retry.Next(Host, latest, 5000).Matches(first),
                "initial delay and no accidental selection of another identical product");
            Check(retry.Next(Host, new Snapshot { Shared = latest.Shared }, 5000) == null &&
                retry.Next(Host, new Snapshot { Ports = latest.Ports }, 5000) == null &&
                retry.Next("192.168.0.12", latest, 5000) == null, "no retry without both live snapshots and matching host");
            retry.Attempt(first, 5000);
            Check(retry.Next(Host, latest, 19999) == null && retry.Next(Host, latest, 20000) != null, "15-second backoff");
            retry.Attempt(first, 20000);
            Check(retry.Next(Host, latest, 64999) == null && retry.Next(Host, latest, 65000) != null, "45-second backoff");
            retry.Attempt(first, 65000);
            Check(retry.Next(Host, latest, 1000000) == null && retry.Count == 0, "retry limit");
            retry.Register(Host, first, before);
            retry.Observe(Host, Sample(OtherSession), 0);
            Check(retry.Count == 0, "restart retires enrollment");
            retry.Register(Host, first, before);
            retry.Observe(Host, Sample(Session, 0), 0);
            Check(retry.Count == 0, "withdrawn sharing retires enrollment");
            retry.Register(Host, first, before);
            latest.Shared[0].Pid = "0002";
            retry.Observe(Host, latest, 0);
            Check(retry.Count == 0, "product change retires enrollment");
        }

        static void ReconnectWindow()
        {
            var temp = Path.Combine(Environment.CurrentDirectory, "LabUSB.Tests-" + Guid.NewGuid().ToString("N"));
            var store = new RecentAddress(temp);
            bool attached = false, online = true, confirm = true;
            long time = 0;
            var changes = new List<string>();
            var window = new Dashboard(store,
                (ip, automatic) => Task.FromResult(online ? Scoped(attached) :
                    new Snapshot { Local = "192.168.0.28", Ports = new List<Device>(), QueryError = "offline" }),
                (ip, d, adding) => {
                    changes.Add((adding ? "+" : "-") + d.Slot);
                    attached = confirm && adding;
                    return Task.FromResult(0);
                }, () => time);
            var root = (Grid)window.Content;
            var host = (TextBox)root.FindName("Host");
            var list = (ListBox)root.FindName("Devices");
            var enable = (CheckBox)root.FindName("Reconnect");
            var auto = (CheckBox)root.FindName("Automatic");
            var detach = (Button)root.FindName("Detach");
            Action<bool?> manual = add => window.Execute(add).GetAwaiter().GetResult();
            Action tick = () => { time += 5000; window.Execute(null, true).GetAwaiter().GetResult(); };
            try
            {
                host.Text = Host;
                manual(null);
                list.SelectedIndex = 0;
                manual(true);
                Check(enable.IsEnabled && enable.IsChecked == false && attached, "reconnect off by default");
                enable.IsChecked = true;
                attached = false; tick(); tick();
                Check(auto.IsChecked == true && changes.Count == 1, "opt-in enables polling, never adopts previous connections");
                confirm = false; manual(true); tick(); tick();
                Check(changes.Count == 2, "unconfirmed manual attach cannot authorize retries");
                confirm = true; manual(true);
                Check(((Device)list.SelectedItem).Armed, "manual attach and matching port enroll device");
                attached = false; online = false; tick(); tick();
                Check(changes.Count == 3 && detach.IsEnabled && (string)detach.Content == "取消重连",
                    "offline preserves manual cancellation without issuing imports");
                manual(false); online = true; tick(); tick();
                Check(changes.Count == 3 && !((Device)list.SelectedItem).Armed, "offline cancellation does not call the driver");
                manual(true); attached = false; tick(); tick(); tick();
                Check(changes.Count == 5 && changes.All(s => s == "+1-1") && attached &&
                    ((Device)list.SelectedItem).Connected, "only the explicitly enrolled device returns after a drop");
                manual(false); tick(); tick();
                Check(changes.Count == 6 && !attached && changes.Last() == "-1-1", "manual disconnect cancels reconnect");
                manual(true); attached = false; tick(); auto.IsChecked = false; auto.IsChecked = true; tick(); tick();
                Check(changes.Count == 7 && enable.IsChecked == false, "turning off refresh cancels retries");
                enable.IsChecked = true; list.SelectedIndex = 0; manual(true); attached = false; tick();
                host.Text = "192.168.0.12"; host.Text = Host; manual(null); enable.IsChecked = true; tick(); tick();
                Check(changes.Count == 8 && !attached, "changing host clears reconnect permissions");
            }
            finally
            {
                auto.IsChecked = false;
                store.Store(null);
                string appFolder = Path.Combine(temp, "LabUSB");
                if (Directory.Exists(appFolder)) Directory.Delete(appFolder);
                if (Directory.Exists(temp)) Directory.Delete(temp);
            }
        }

        static void Render(List<Device> items, bool preview)
        {
            var window = new Dashboard();
            var root = (Grid)window.Content;
            ((TextBox)root.FindName("Host")).Text = Host;
            ((TextBlock)root.FindName("ClientCode")).Text = "0A926C";
            window.ShowNearby(new List<NearbyMac> {
                new NearbyMac { Address = Host, Code = "D8B452", State = "ready" }
            }, "");
            ((TextBox)root.FindName("Local")).Text = "192.168.0.28";
            ((TextBlock)root.FindName("DriverStatus")).Text = "驱动就绪";
            ((Button)root.FindName("Download")).Visibility = Visibility.Collapsed;
            ((System.Windows.Shapes.Ellipse)root.FindName("Lamp")).Fill = Brushes.SeaGreen;
            var list = (ListBox)root.FindName("Devices");
            foreach (var d in items) d.Bus += Suffix;
            ((CheckBox)root.FindName("Reconnect")).IsEnabled = true;
            items[0].Port = 2;
            items.ForEach(d => d.StatusKnown = true);
            window.SetList(items, "", "");
            list.SelectAll();
            var size = new Size(934, 660);
            root.Measure(size);
            root.Arrange(new Rect(size));
            root.UpdateLayout();
            Check(list.SelectedItems.Count == 2 && ((Button)root.FindName("Attach")).IsEnabled &&
                ((Button)root.FindName("Detach")).IsEnabled, "WPF view, multi-select and mixed actions");
            if (preview)
            {
                var target = new RenderTargetBitmap((int)size.Width, (int)size.Height, 96, 96, PixelFormats.Pbgra32);
                target.Render(root);
                var png = new PngBitmapEncoder();
                png.Frames.Add(BitmapFrame.Create(target));
                using (var output = File.Create("preview.png")) png.Save(output);
            }
        }

        [STAThread]
        public static int Main(string[] args)
        {
            try
            {
                byte[] header = {1,17,0,5,0,0,0,0,0,0,0,2};
                var a = Descriptor("1-1", "v2/" + Session + "/示波器  ·  USBTMC", 1);
                var b = Descriptor("1-2", "v2/" + Session + "/FPGA Download Cable", 2);
                var packet = header.Concat(a).Concat(b).ToArray();
                var records = Read(packet);
                Check(records.Count == 2 && records[0].Name.StartsWith("示波器") && records[1].HardwareId == "1ABC:0002", "two USB devices and UTF-8");
                Check(records.All(d => d.Session == Session), "v2 session identifier");
                Reject<InvalidDataException>(() => Read(header.Concat(a).Concat(Descriptor("1-2", "v2/bad/B", 2)).ToArray()),
                    "malformed session");
                Reject<InvalidDataException>(() => Read(header.Concat(a).Concat(Descriptor("1-2", "v2/" + OtherSession + "/B", 2)).ToArray()),
                    "mixed sessions");
                Check(Read(header.Concat(Descriptor("1-1", "A", 1)).Concat(Descriptor("1-2", "B", 2)).ToArray())
                    .All(d => d.Session == null && d.Name.Length == 1), "legacy path parsing");
                Reject<InvalidDataException>(() => Read(header.Concat(a).Concat(a).ToArray()), "duplicate bus ID");
                Reject<FormatException>(() => UsbIp.Address("127.1"), "abbreviated IPv4");
                Reject<FormatException>(() => UsbIp.Address("10.0.0.1 --all"), "unsafe host");
                Check(!UsbIp.ValidBus("1-2 -x") && !UsbIp.ValidBus("-a") && UsbIp.ValidBus("2-2.4"), "bus ID allow-list");
                Network(packet);
                DiscoveryChecks();
                DriverLogic(records).GetAwaiter().GetResult();
                RefreshLogic();
                ReconnectRules();
                ReconnectWindow();
                Render(records, args.Contains("--preview"));
                Console.WriteLine("All {0} checks passed.", passed);
                return 0;
            }
            catch (Exception ex) { Console.Error.WriteLine(ex); return 1; }
        }
    }
}
