using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading.Tasks;

namespace LabUsb
{
    // Only the last address and discovery preference. No devices, sessions, or actions.
    sealed class RecentAddress
    {
        readonly string path;
        readonly string discoveryOff;

        public RecentAddress(string directory = null)
        {
            string root = directory ?? Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            if (!String.IsNullOrWhiteSpace(root))
            {
                path = Path.Combine(root, "LabUSB", "last-ipv4.txt");
                discoveryOff = Path.Combine(root, "LabUSB", "discovery-off");
            }
        }

        public bool DiscoveryEnabled { get { return !File.Exists(discoveryOff); } }

        public bool SetDiscovery(bool enabled)
        {
            if (discoveryOff == null) return false;
            try
            {
                if (enabled) { if (File.Exists(discoveryOff)) File.Delete(discoveryOff); }
                else
                {
                    Directory.CreateDirectory(Path.GetDirectoryName(discoveryOff));
                    File.WriteAllText(discoveryOff, "");
                }
                return true;
            }
            catch (IOException) { return false; }
            catch (UnauthorizedAccessException) { return false; }
        }

        public string Read()
        {
            try
            {
                if (!File.Exists(path) || new FileInfo(path).Length > 15) return null;
                return UsbIp.Address(File.ReadAllText(path, Encoding.ASCII)).ToString();
            }
            catch (FormatException) { return null; }
            catch (IOException) { return null; }
            catch (UnauthorizedAccessException) { return null; }
        }

        public bool Store(string host)
        {
            if (path == null) return false;
            try
            {
                if (host == null) { if (File.Exists(path)) File.Delete(path); }
                else
                {
                    UsbIp.Address(host);
                    Directory.CreateDirectory(Path.GetDirectoryName(path));
                    File.WriteAllText(path, host, Encoding.ASCII);
                }
                return true;
            }
            catch (IOException) { return false; }
            catch (UnauthorizedAccessException) { return false; }
        }
    }

    // Read remote descriptors and local ports concurrently. Null means that
    // the corresponding source failed. An empty list is a successful result.
    sealed class Snapshot
    {
        public List<Device> Shared;
        public List<Device> Ports;
        public string Local, QueryError, PortError;
        public bool Online { get { return Shared != null; } }
        public bool Legacy { get { return Online && Shared.Any(d => d.Session == null); } }

        public static async Task<Snapshot> Query(string host, bool automatic)
        {
            var state = new Snapshot();
            var localPorts = Task.Run(async delegate {
                if (!Driver.Installed) return;
                try { state.Ports = Driver.Ports(host, await Driver.Run("port", automatic ? 2500 : 6000)); }
                catch (Exception ex) { state.PortError = ex.Message; }
            });
            try { state.Shared = await Task.Run(() =>
                UsbIp.Query(host, out state.Local, UsbIp.Service, automatic ? 2800 : 5500)); }
            catch (Exception ex) { state.QueryError = ex.Message; }
            await localPorts;
            return state;
        }

        public List<Device> Rows(List<Device> previous)
        {
            var items = Online ? new List<Device>(Shared) :
                previous.Where(d => d.Session != null).Select(d => d.LastSeen()).ToList();
            if (Ports == null) return items;
            if (Online) foreach (var d in items) d.StatusKnown = true;
            foreach (var p in Ports)
            {
                var match = items.SingleOrDefault(d => d.Bus == p.Bus);
                if (match == null) items.Add(p);
                else if (match.HardwareId == p.HardwareId) match.Port = p.Port;
                else items[items.IndexOf(match)] = p;
            }
            return items;
        }
    }
}
