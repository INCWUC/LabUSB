using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Shapes;
using System.Windows.Threading;

[assembly: AssemblyTitle("LabUSB")]
[assembly: AssemblyProduct("LabUSB")]
[assembly: AssemblyDescription("局域网 USB 设备客户端")]
[assembly: AssemblyVersion("0.4.0.0")]

namespace LabUsb
{
    static class Program
    {
        [STAThread]
        public static int Main(string[] args)
        {
            try
            {
                if (args.Length == 0) return new Application().Run(new Dashboard());
                if (args.Length == 2 && args[0] == "--discover-loopback")
                {
                    var target = Discovery.Target.Loopback(Int32.Parse(args[1]));
                    var macs = Discovery.Exchange(new[] { target }, CancellationToken.None)
                        .Select(m => new { address = m.Address, code = m.Code, state = m.State });
                    Write(Console.OpenStandardOutput(), new JavaScriptSerializer().Serialize(new { client = Discovery.ClientCode, macs = macs }));
                    return 0;
                }
                if (args.Length != 2 || args[0] != "--probe") throw new ArgumentException("Usage: LabUSB.exe --probe IPv4 | --discover-loopback PORT");
                string local;
                var records = UsbIp.Query(args[1], out local).Select(d => new {
                    busid = d.Bus, name = d.Name, vid = d.Vid, pid = d.Pid, interfaces = d.Interfaces, speed = d.Speed
                });
                Write(Console.OpenStandardOutput(), new JavaScriptSerializer().Serialize(records));
                return 0;
            }
            catch (Exception ex)
            {
                if (args.Length != 0) Write(Console.OpenStandardError(), ex.GetBaseException().Message);
                else MessageBox.Show(ex.GetBaseException().Message, "LabUSB");
                return 1;
            }
        }

        static void Write(Stream stream, string value)
        {
            using (var writer = new StreamWriter(stream, new UTF8Encoding(false))) writer.WriteLine(value);
        }
    }

    sealed class Dashboard : Window
    {
        readonly Grid view;
        readonly TextBox host, local;
        readonly ListBox devices;
        readonly CheckBox all, automatic, reconnect;
        readonly Reconnect retries = new Reconnect();
        readonly CheckBox discover;
        readonly ComboBox nearby;
        readonly DispatcherTimer discoveryTimer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(5) };
        readonly Stopwatch clock = Stopwatch.StartNew();
        Discovery catalog = new Discovery();
        CancellationTokenSource scanning;
        bool updatingNearby;
        readonly Button refresh, attach, detach, forget;
        readonly DispatcherTimer timer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(5) };
        readonly RecentAddress recent;
        readonly Func<string, bool, Task<Snapshot>> query;
        readonly Func<string, Device, bool, Task> change;
        readonly Func<long> now;
        List<Device> rows = new List<Device>();
        string queriedHost, addresses, remembered;
        bool busy, writing, closed, rebinding, offline, manualOnly;
        int generation;

        T Get<T>(string name) where T : FrameworkElement { return (T)view.FindName(name); }
        TextBlock Label(string name) { return Get<TextBlock>(name); }
        static Brush ColorOf(string hex) { return (Brush)new BrushConverter().ConvertFromString(hex); }

        public Dashboard() : this(new RecentAddress(), Snapshot.Query) { }

        internal Dashboard(RecentAddress storage, Func<string, bool, Task<Snapshot>> reader,
            Func<string, Device, bool, Task> changer = null, Func<long> timerClock = null)
        {
            recent = storage;
            query = reader;
            change = changer ?? ((ip, device, connect) => Driver.Change(ip, device, connect, Driver.Invoke));
            now = timerClock ?? (() => clock.ElapsedMilliseconds);
            Title = "LabUSB   ·   局域网 USB 设备";
            Width = 948; Height = 716; MinWidth = 805; MinHeight = 626;
            WindowStartupLocation = WindowStartupLocation.CenterScreen;
            using (var xml = Assembly.GetExecutingAssembly().GetManifestResourceStream("Main.xaml"))
                Content = view = (Grid)XamlReader.Load(xml);
            host = Get<TextBox>("Host"); local = Get<TextBox>("Local");
            devices = Get<ListBox>("Devices"); all = Get<CheckBox>("All");
            automatic = Get<CheckBox>("Automatic"); forget = Get<Button>("Forget");
            reconnect = Get<CheckBox>("Reconnect");
            refresh = Get<Button>("Refresh"); attach = Get<Button>("Attach"); detach = Get<Button>("Detach");
            nearby = Get<ComboBox>("Nearby");
            discover = Get<CheckBox>("Discover");
            Label("ClientCode").Text = Discovery.ClientCode;
            discoveryTimer.Tick += delegate { DiscoverNow(); };
            discover.Click += delegate {
                if (!recent.SetDiscovery(discover.IsChecked == true))
                    Note("无法保存自动发现偏好，本次运行仍会使用当前选择。", true);
                ToggleDiscovery();
            };
            nearby.SelectionChanged += delegate {
                if (updatingNearby || writing) return;
                var mac = nearby.SelectedItem as NearbyMac;
                if (mac == null) return;
                host.Text = mac.Address;
                Note(mac.State == "ready" ? "已填入 Mac 地址，点击「查询设备」获取列表。" :
                    mac.State == "waiting" ? "请在 Mac 上选择匹配码 " + Discovery.ClientCode + " 并开始共享。" :
                    "这台 Mac 正在为其它电脑共享，请先在 Mac 上更换授权。", false);
            };
            Loaded += async delegate {
                discover.IsChecked = recent.DiscoveryEnabled;
                ToggleDiscovery();
                remembered = recent.Read();
                if (remembered != null) { host.Text = remembered; host.SelectAll(); }
                host.Focus();
                bool installed = Driver.Installed;
                DriverBadge(installed, installed ? "已检测到 usbip-win2" : "未安装 usbip-win2");
                if (!installed) Note("无需驱动即可查询。要连接设备，请先安装官方 usbip-win2 签名驱动。", false);
                addresses = await Task.Run(() => LocalAddresses(null));
                if (!closed && String.IsNullOrEmpty(local.Text)) local.Text = addresses;
            };
            var download = Get<Button>("Download");
            download.Click += delegate {
                try { Process.Start(new ProcessStartInfo(Driver.Releases) { UseShellExecute = true }); }
                catch (Exception ex) { Note(ex.Message, true); }
            };
            host.TextChanged += delegate {
                SelectNearby();
                generation++;
                reconnect.IsChecked = false;
                reconnect.IsEnabled = false;
                if (queriedHost == null && !busy) return;
                queriedHost = null;
                automatic.IsChecked = false;
                manualOnly = false;
                automatic.IsEnabled = true;
                offline = false;
                local.Text = addresses;
                refresh.Content = "查询设备";
                SetList(new List<Device>(), "重新查询设备", "地址已更改，请查询新地址的共享设备。");
                Note("仅在可信局域网使用。USB/IP 传输未加密。", false);
            };
            forget.Click += delegate {
                if (writing) return;
                automatic.IsChecked = false;
                host.Clear();
                if (recent.Store(null)) { remembered = null; Note("已清除保存的 Mac 地址。现有 USB 连接不受影响。", false); }
                else Note("无法清除本机记录，请检查用户目录权限。", true);
                host.Focus();
            };
            host.KeyDown += async delegate(object sender, KeyEventArgs e) {
                if (e.Key == Key.Enter && !busy) { e.Handled = true; await Execute(null); }
            };
            devices.SelectionChanged += delegate { if (!rebinding) UpdateActions(); };
            all.Click += delegate { if (all.IsChecked == true) devices.SelectAll(); else devices.UnselectAll(); };
            refresh.Click += async delegate { await Execute(null); };
            attach.Click += async delegate { await Execute(true); };
            detach.Click += async delegate { await Execute(false); };
            timer.Tick += async delegate { await Execute(null, true); };
            automatic.Checked += delegate { Schedule(); };
            automatic.Unchecked += delegate { reconnect.IsChecked = false; Schedule(); };
            reconnect.Checked += delegate {
                automatic.IsChecked = true;
                Note("仅为接下来手动连接成功的设备启用重连，每台最多重试 3 次。不会恢复烧录、写入或应用任务。", false);
            };
            reconnect.Unchecked += delegate {
                retries.Clear();
                foreach (var row in rows) row.RetryHint = null;
                devices.Items.Refresh();
                UpdateActions();
                Note("已取消所有重连，现有连接不受影响。", false);
            };
            Closing += delegate(object sender, System.ComponentModel.CancelEventArgs e) {
                if (writing) { e.Cancel = true; Note("请等待当前设备操作结束。", false); }
            };
            Closed += delegate {
                closed = true; timer.Stop(); discoveryTimer.Stop();
                retries.Clear();
                if (scanning != null) scanning.Cancel();
            };
        }

        void ToggleDiscovery()
        {
            discoveryTimer.Stop();
            if (scanning != null) scanning.Cancel();
            catalog = new Discovery();
            ShowNearby(new List<NearbyMac>(), discover.IsChecked == true ? "正在查找附近的 Mac…" : "自动发现已关闭，请手动输入地址");
            if (discover.IsChecked == true)
            {
                discoveryTimer.Start();
                DiscoverNow();
            }
        }

        async void DiscoverNow()
        {
            if (closed || discover.IsChecked != true || (scanning != null && !scanning.IsCancellationRequested)) return;
            using (var current = new CancellationTokenSource())
            {
                scanning = current;
                try
                {
                    var responses = await Task.Run(() => Discovery.Find(current.Token));
                    if (!current.IsCancellationRequested)
                        ShowNearby(catalog.Update(responses, clock.ElapsedMilliseconds), "暂未发现 Mac，可手动输入地址");
                }
                catch (Exception)
                {
                    if (!current.IsCancellationRequested)
                        ShowNearby(catalog.Update(new NearbyMac[0], clock.ElapsedMilliseconds), "自动发现失败，请检查局域网或手动输入地址");
                }
                finally { if (scanning == current) scanning = null; }
            }
        }

        void SelectNearby()
        {
            updatingNearby = true;
            try { nearby.SelectedItem = nearby.Items.Cast<NearbyMac>().FirstOrDefault(m => m.Address == host.Text.Trim()); }
            finally { updatingNearby = false; }
        }

        internal void ShowNearby(List<NearbyMac> macs, string hint)
        {
            // Don't reorder items while a user is choosing an entry.
            if (nearby.IsDropDownOpen && discover.IsChecked == true) return;
            if (!nearby.Items.Cast<NearbyMac>().Select(m => m.Label).SequenceEqual(macs.Select(m => m.Label)))
            {
                updatingNearby = true;
                try { nearby.ItemsSource = macs; }
                finally { updatingNearby = false; }
                SelectNearby();
            }
            nearby.IsEnabled = !writing && macs.Count > 0;
            Label("NearbyHint").Text = macs.Count > 0 ? "发现 " + macs.Count + " 台 Mac，点击选择" : hint;
        }

        void Schedule()
        {
            timer.Stop();
            if (!closed && !busy && automatic.IsChecked == true && queriedHost != null) timer.Start();
        }

        static string LocalAddresses(string hostName)
        {
            try
            {
                if (hostName != null)
                {
                    using (var route = new Socket(AddressFamily.InterNetwork, SocketType.Dgram, ProtocolType.Udp))
                    {
                        // Route lookup only, no packets sent.
                        route.Connect(UsbIp.Address(hostName), UsbIp.Service);
                        return ((System.Net.IPEndPoint)route.LocalEndPoint).Address.ToString();
                    }
                }
                var result = NetworkInterface.GetAllNetworkInterfaces()
                    .Where(x => x.OperationalStatus == OperationalStatus.Up && x.NetworkInterfaceType != NetworkInterfaceType.Loopback)
                    .SelectMany(x => x.GetIPProperties().UnicastAddresses)
                    .Where(x => x.Address.AddressFamily == AddressFamily.InterNetwork)
                    .Select(x => x.Address.ToString()).Distinct().ToArray();
                if (result.Length > 0) return String.Join("   ", result);
            }
            catch (Exception) { }
            return "未找到可用的 IPv4 地址";
        }

        void DriverBadge(bool ready, string text)
        {
            Label("DriverStatus").Text = text;
            Get<Ellipse>("Lamp").Fill = ColorOf(ready ? "#198362" : "#C9821B");
            Get<Button>("Download").Visibility = ready ? Visibility.Collapsed : Visibility.Visible;
        }

        void Note(string text, bool error)
        {
            var message = Label("Message");
            message.Text = text.Replace("\r", "").Replace("\n", "  ");
            message.ToolTip = text;
            message.Foreground = ColorOf(error ? "#AF3C23" : "#47616E");
        }

        void UpdateActions()
        {
            var selected = devices.SelectedItems.Cast<Device>().ToList();
            int add = selected.Count(x => x.CanAttach);
            int remove = selected.Count(x => x.Connected);
            int cancel = selected.Count(x => x.Armed && !x.Connected);
            attach.IsEnabled = !busy && add > 0;
            detach.IsEnabled = !busy && remove + cancel > 0;
            attach.Content = add == 0 ? "连接所选" : "连接 " + add + " 台";
            detach.Content = cancel > 0 ? (remove > 0 ? "断开并取消" : "取消重连") :
                remove == 0 ? "断开所选" : "断开 " + remove + " 台";
            reconnect.Content = retries.Count == 0 ? "断线重连" : "断线重连 · " + retries.Count;
            Label("Selected").Text = selected.Count == 0 ? "点击设备行可多选" : "已选 " + selected.Count + " 台设备";
            all.IsEnabled = !writing && rows.Count > 0;
            all.IsChecked = selected.Count == 0 ? false : selected.Count == rows.Count ? true : (bool?)null;
        }

        internal bool SetList(List<Device> items, string title, string hint, bool preserve = false)
        {
            // Snapshot selections at commit time, including any checkmarks
            // changed while a background query was in flight.
            foreach (var item in items) item.RetryHint = retries.Hint(item);
            bool unchanged = preserve && rows.Count == items.Count &&
                rows.Zip(items, (a,b) => a.Session != null && a.SameRow(b)).All(same => same);
            if (!unchanged)
            {
                var selected = devices.SelectedItems.Cast<Device>().Where(d => d.Session != null).ToList();
                rebinding = true;
                try
                {
                    rows = items;
                    devices.ItemsSource = items;
                    if (preserve)
                        foreach (var item in items.Where(d => selected.Any(d.Matches)))
                            devices.SelectedItems.Add(item);
                }
                finally { rebinding = false; }
            }
            Get<StackPanel>("Empty").Visibility = items.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
            Label("EmptyTitle").Text = title;
            Label("EmptyHint").Text = hint;
            Label("Counts").Text = items.Count == 0 ? "" : items.Count + " 台" +
                (items.All(x => x.StatusKnown) ? "    ·    已连接 " + items.Count(x => x.Connected) + " 台" : "");
            Label("Stamp").Text = queriedHost == null ? "" : "更新于 " + DateTime.Now.ToString("HH:mm:ss");
            UpdateActions();
            return !unchanged;
        }

        void Writing(bool value)
        {
            writing = host.IsReadOnly = value;
            nearby.IsEnabled = !value && nearby.Items.Count > 0;
            forget.IsEnabled = devices.IsEnabled = !value;
            automatic.IsEnabled = !value && !manualOnly;
            reconnect.IsEnabled = !value && rows.Any(d => d.ScopedBus);
            UpdateActions();
        }

        internal async Task Execute(bool? connect, bool background = false)
        {
            if (closed || busy || (background && (connect.HasValue || automatic.IsChecked != true))) return;
            string ip = host.Text.Trim();
            if ((background || connect.HasValue) && queriedHost != ip) return;
            try { UsbIp.Address(ip); }
            catch (FormatException ex) { if (!background) { Note(ex.Message, true); host.Focus(); } return; }

            var targets = devices.SelectedItems.Cast<Device>()
                .Where(d => connect == true ? d.CanAttach : d.CanDisconnect).ToList();
            if (connect.HasValue && targets.Count == 0) return;
            var errors = new List<string>();
            var successful = new List<Device>();
            string recoveryResult = null;
            int cancelled = targets.Count(d => !d.Connected);
            bool register = connect == true && reconnect.IsChecked == true;
            int ticket = generation;
            bool sameHost = ip == queriedHost;
            busy = true;
            timer.Stop();
            if (connect.HasValue)
            {
                // Stop all selected policies even if one operation fails.
                foreach (var d in targets) retries.Forget(d);
                Writing(true);
            }
            refresh.IsEnabled = false;
            if (!background) refresh.Content = "处理中…";
            UpdateActions();
            try
            {
                if (writing)
                {
                    int n = 0;
                    foreach (var d in targets)
                    {
                        if (connect == false && !d.Connected) continue;
                        Note(String.Format("正在{0} {1}    ({2}/{3})", connect.Value ? "连接" : "断开", d.Slot, ++n, targets.Count), false);
                        try { await change(ip, d, connect.Value); successful.Add(d); }
                        catch (Exception ex)
                        {
                            errors.Add(d.Slot + "  " + ex.Message);
                            if (ex is TimeoutException) { errors.Add("已停止后续操作。"); break; }
                        }
                    }
                }

                if (!background) Note("正在查询共享设备和本机连接…", false);
                var state = await query(ip, background);
                if (state.Local == null && !sameHost) state.Local = await Task.Run(() => LocalAddresses(ip));
                if (closed || ticket != generation || (background && automatic.IsChecked != true)) return;
                retries.Observe(ip, state, now());
                var target = background && reconnect.IsChecked == true ? retries.Next(ip, state, now()) : null;
                if (target != null)
                {
                    Writing(true);
                    int attempt = retries.Attempt(target, now());
                    string progress = target.Slot + "（" + attempt + "/" + Reconnect.Limit + "）";
                    Note("正在重连 " + progress, false);
                    try { await change(ip, target, true); }
                    catch (Exception ex) { errors.Add("重连失败 " + progress + "  " + ex.Message); }
                    state = await query(ip, true);
                    retries.Observe(ip, state, now());
                    bool restored = state.Online && state.Shared.Any(target.Matches) && state.Ports != null &&
                        state.Ports.Any(p => p.Bus == target.Bus && p.HardwareId == target.HardwareId);
                    if (restored) recoveryResult = "已重连 " + progress + "，请在原厂应用中检查任务状态。";
                    else if (errors.Count == 0) errors.Add("未确认重连 " + progress + "，请检查 Mac 共享状态。");
                    if (attempt == Reconnect.Limit)
                    {
                        string end = "该设备已达到重试上限，自动重连结束。";
                        if (errors.Count == 0) recoveryResult += end;
                        else errors.Add(end);
                    }
                }
                bool wasOffline = offline;
                offline = !state.Online;
                queriedHost = ip;
                if (state.Local != null) local.Text = state.Local;
                if (state.Online)
                {
                    if (ip != remembered && recent.Store(ip)) remembered = ip;
                    manualOnly = state.Legacy;
                    if (manualOnly) automatic.IsChecked = false;
                    automatic.IsEnabled = !manualOnly;
                    reconnect.IsEnabled = state.Shared.Any(d => d.ScopedBus);
                    if (!reconnect.IsEnabled) reconnect.IsChecked = false;
                }
                else errors.Add("无法读取 Mac 共享列表，" + state.QueryError);

                if (state.Ports == null)
                {
                    DriverBadge(false, state.PortError == null ? "未安装 usbip-win2" : "驱动不可用");
                    errors.Add(state.PortError ?? "可浏览设备。连接前请安装 usbip-win2 签名驱动。");
                }
                else
                {
                    DriverBadge(true, "驱动就绪");
                    if (connect.HasValue)
                        foreach (var d in successful)
                        {
                            if (state.Ports.Any(p => p.Bus == d.Bus && p.HardwareId == d.HardwareId) != connect.Value)
                                errors.Add(d.Slot + " 操作结果未确认，请刷新检查。");
                            else if (register && !retries.Register(ip, d, state))
                                errors.Add(d.Slot + " 共享身份无法确认，未启用重连。");
                        }
                }
                var items = state.Rows(rows);
                bool restarted = sameHost && state.Online && state.Shared.Count > 0 &&
                    rows.Any(d => d.Session != null && d.Session != state.Shared[0].Session);
                if (restarted) reconnect.IsChecked = false;
                bool disconnected = items.Any(d => d.CanAttach && rows.Any(r => r.Connected && d.Matches(r)));
                bool changed = SetList(items,
                    state.Online ? "暂时没有共享设备" : "未能获取共享列表",
                    state.Online ? "请在 Mac 端选择要共享的 USB 设备，再刷新列表。" : "请检查 Mac 地址、授权、服务状态及 TCP 3240 端口。",
                    sameHost && !state.Legacy);
                if (offline) Label("Stamp").Text = "Mac 不可达";
                string result = "仅在可信局域网使用。关闭窗口不会断开设备，完成后请手动断开。";
                if (restarted) result = "Mac 共享会话已更换，请重新选择需要的设备。";
                else if (recoveryResult != null) result = recoveryResult;
                else if (connect == false && cancelled > 0)
                    result = (successful.Count > 0 ? "已断开 " + successful.Count + " 台，" : "") +
                        "已取消 " + cancelled + " 台设备的重连。";
                else if (connect.HasValue) result = "已" + (connect.Value ? "连接 " : "断开 ") + targets.Count + " 台设备。";
                else if (items.Any(d => d.Armed && d.CanAttach)) result = "有设备正在等待重连。选中并点击「取消重连」可停止重试。";
                else if (wasOffline && !offline) result = "Mac 已恢复响应。请核对所选设备，按需重新连接。";
                else if (disconnected) result = "有设备已断开。请核对所选设备，点击「连接」即可重试。";
                if (state.Legacy) result += " 服务端未提供会话标识，仅支持手动刷新和选择。";
                if (state.Online && ip != remembered) result += " 无法保存地址，请检查用户目录权限。";
                if (!background || errors.Count != 0 || wasOffline || state.Legacy || changed || recoveryResult != null)
                    Note(errors.Count == 0 ? result : String.Join("\n", errors), errors.Count > 0);
            }
            catch (Exception ex) { if (!closed && ticket == generation) Note(ex.Message, true); }
            finally
            {
                busy = false;
                if (!closed)
                {
                    if (writing) Writing(false);
                    refresh.Content = queriedHost == null ? "查询设备" : offline ? "重新查询" : "刷新设备";
                    refresh.IsEnabled = true;
                    UpdateActions();
                    Schedule();
                }
            }
        }
    }
}
