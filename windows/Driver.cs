using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;

namespace LabUsb
{
    // CLI contract: vadimgrn/usbip-win2 v.0.9.8.1, userspace/usbip/{port,attach,detach}.cpp.
    // No shell, PATH lookup, persistent attachment, global detach or elevation.
    static class Driver
    {
        public static readonly string Exe = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), @"USBip\usbip.exe");
        public const string Releases = "https://github.com/vadimgrn/usbip-win2/releases";
        public static bool Installed { get { return Path.IsPathRooted(Exe) && File.Exists(Exe); } }

        public static Task<string> Invoke(string args) { return Run(args, 12000); }

        internal static async Task<string> Run(string args, int timeout)
        {
            if (!Installed) throw new FileNotFoundException("请先安装 usbip-win2 签名驱动。");
            using (var process = new Process())
            {
                process.StartInfo = new ProcessStartInfo(Exe, args) {
                    UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = Path.GetDirectoryName(Exe),
                    StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8,
                    RedirectStandardError = true, RedirectStandardOutput = true
                };
                try { process.Start(); }
                catch (System.ComponentModel.Win32Exception ex)
                {
                    if (ex.NativeErrorCode == 740 || ex.NativeErrorCode == 5)
                        throw new InvalidOperationException("权限不足，请以管理员身份运行 LabUSB 后重试。", ex);
                    throw;
                }
                var stdout = process.StandardOutput.ReadToEndAsync();
                var stderr = process.StandardError.ReadToEndAsync();
                if (!await Task.Run(() => process.WaitForExit(timeout)))
                {
                    try { process.Kill(); } catch (InvalidOperationException) { }
                    throw new TimeoutException("驱动操作超时，刷新后核对连接状态。");
                }
                var output = Task.WhenAll(stdout, stderr);
                if (await Task.WhenAny(output, Task.Delay(1500)) != output)
                    throw new TimeoutException("读取驱动输出超时。");
                string[] text = await output;
                if (process.ExitCode != 0)
                {
                    string reason = (text[1] + " " + text[0]).Trim();
                    if (Regex.IsMatch(reason, @"(?i)access (?:is )?denied|拒绝访问|0x80070005"))
                        reason = "权限不足，请以管理员身份运行 LabUSB 后重试。";
                    if (reason == "") reason = "usbip.exe 返回错误 " + process.ExitCode;
                    throw new InvalidOperationException(reason);
                }
                return text[0];
            }
        }

        public static List<Device> Ports(string host, string output)
        {
            UsbIp.Address(host);
            var imported = new List<Device>();
            if (String.IsNullOrWhiteSpace(output)) return imported;
            var lines = output.Replace("\r", "").Split('\n');
            var seen = new HashSet<int>();
            for (int i = 0; i < lines.Length; i++)
            {
                if (!lines[i].StartsWith("Port ", StringComparison.Ordinal)) continue;
                if (i + 2 >= lines.Length) throw new InvalidDataException("驱动端口记录不完整。");
                var head = Regex.Match(lines[i], @"^Port ([0-9]{1,3}): device in use at .+$");
                var ids = Regex.Match(lines[++i], @"^\s+(.+) \(([0-9a-fA-F]{4}):([0-9a-fA-F]{4})\)$");
                var uri = Regex.Match(lines[++i], @"^\s+-> usbip://([^/]+)/([^/]+)$");
                int port;
                if (!head.Success || !ids.Success || !uri.Success || !Int32.TryParse(head.Groups[1].Value, out port) ||
                    port < 1 || port > 255 || !seen.Add(port))
                    throw new InvalidDataException("无法可靠识别驱动端口，已停止操作。");
                if (uri.Groups[1].Value != host + ":" + UsbIp.Service) continue;
                string bus = uri.Groups[2].Value;
                if (!UsbIp.ValidBus(bus)) continue;
                if (imported.Any(x => x.Bus == bus)) throw new InvalidDataException("同一设备对应多个端口。");
                imported.Add(new Device { Port = port, Bus = bus, Name = ids.Groups[1].Value, StatusKnown = true,
                    Vid = ids.Groups[2].Value.ToUpperInvariant(), Pid = ids.Groups[3].Value.ToUpperInvariant() });
            }
            if (seen.Count == 0) throw new InvalidDataException("无法解析驱动输出，请核对 usbip-win2 版本。");
            return imported;
        }

        // Checked just before each operation. Never detach using a stale port from the UI.
        public static async Task Change(string host, Device device, bool connect, Func<string,Task<string>> run,
            Func<string, List<Device>> query = null)
        {
            UsbIp.Address(host);
            if (!UsbIp.ValidBus(device.Bus)) throw new FormatException("设备编号格式错误。");
            var current = Ports(host, await run("port")).SingleOrDefault(x => x.Bus == device.Bus);
            if (connect)
            {
                if (current != null) throw new InvalidOperationException("该设备已被连接，请刷新。");
                string local;
                var latest = await Task.Run(() => query == null ? UsbIp.Query(host, out local) : query(host));
                if (device.Offline || !latest.Any(x => x.Matches(device) &&
                    (device.ScopedBus || x.Name == device.Name)))
                    throw new InvalidOperationException("共享会话或设备已变化，未连接，请重新勾选。");
                await run("attach --once -r " + host + " -b " + device.Bus);
            }
            else
            {
                if (current == null || current.Port != device.Port || current.HardwareId != device.HardwareId)
                    throw new InvalidOperationException("端口或设备已变化，未断开，请刷新。");
                await run("detach -p " + current.Port);
            }
        }
    }
}
