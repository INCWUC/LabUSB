using System;
using System.Collections.Generic;
using System.Linq;

namespace LabUsb
{
    // Volatile opt-in. Nothing from a saved address, discovery, or an existing
    // driver port can register a device. Enrollment requires a manual attach.
    sealed class Reconnect
    {
        sealed class Entry
        {
            public Device Identity;
            public int Port, Attempts;
            public long Due;
        }

        static readonly int[] Delays = { 5000, 15000, 45000 };
        public static int Limit { get { return Delays.Length; } }
        readonly Dictionary<string, Entry> entries = new Dictionary<string, Entry>();
        string host;
        public int Count { get { return entries.Count; } }

        public void Clear() { entries.Clear(); host = null; }

        public void Forget(Device d)
        {
            Entry e;
            if (entries.TryGetValue(d.Bus, out e) && d.Matches(e.Identity)) entries.Remove(d.Bus);
        }

        public bool Register(string ip, Device d, Snapshot now)
        {
            if (!d.ScopedBus || d.Offline || !now.Online || now.Ports == null ||
                !now.Shared.Any(d.Matches)) return false;
            var port = now.Ports.SingleOrDefault(p => p.Bus == d.Bus && p.HardwareId == d.HardwareId);
            if (port == null || !port.Connected) return false;
            if (host != ip) Clear();
            host = ip;
            entries[d.Bus] = new Entry { Identity = d, Port = port.Port };
            return true;
        }

        // Missing snapshots are inconclusive. A successful list omitting a
        // device, including an empty list, conclusively retires its permission.
        public void Observe(string ip, Snapshot now, long time)
        {
            if (ip != host) { Clear(); return; }
            if (!now.Online) return;
            foreach (var e in entries.Values.ToList())
            {
                Device d = e.Identity;
                if (!now.Shared.Any(d.Matches)) { Forget(d); continue; }
                if (now.Ports == null) continue;
                var port = now.Ports.SingleOrDefault(p => p.Bus == d.Bus);
                if (port == null)
                {
                    if (e.Due == 0) e.Due = time + Delays[e.Attempts];
                }
                else if (d.HardwareId != port.HardwareId || (e.Port != 0 && e.Port != port.Port))
                    Forget(d);
                else
                {
                    e.Due = 0;
                    e.Port = port.Port;
                }
            }
        }

        // At most one write per automatic refresh. No action until both a
        // current Mac list and a current driver snapshot agree it is missing.
        public Device Next(string ip, Snapshot now, long time)
        {
            if (host != ip || !now.Online || now.Ports == null) return null;
            foreach (var e in entries.Values.Where(x => x.Due != 0 && x.Due <= time).OrderBy(x => x.Due))
            {
                var d = now.Shared.SingleOrDefault(e.Identity.Matches);
                if (d != null && !d.Offline && d.ScopedBus && !now.Ports.Any(p => p.Bus == d.Bus))
                    return d;
            }
            return null;
        }

        // A failed command or an unconfirmed command spends the same budget.
        // A flapping connection cannot reset the limit by briefly recovering.
        public int Attempt(Device d, long time)
        {
            var e = entries[d.Bus];
            e.Port = 0;
            if (++e.Attempts == Limit) entries.Remove(d.Bus);
            else e.Due = time + Delays[e.Attempts];
            return e.Attempts;
        }

        public string Hint(Device d)
        {
            Entry e;
            if (!entries.TryGetValue(d.Bus, out e) || !d.Matches(e.Identity)) return null;
            if (d.Offline || !d.StatusKnown) return "重连暂停，等待状态确认";
            return d.Connected ? "断线重连已开启" : "等待重连 · 第 " + (e.Attempts + 1) + " / " + Limit + " 次";
        }
    }
}
