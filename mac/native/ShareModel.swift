import AppKit
import SwiftUI

@MainActor
func confirm(_ title: String, detail: String, action: String) -> Bool {
    let alert = NSAlert()
    alert.alertStyle = .warning
    alert.messageText = title
    alert.informativeText = detail
    alert.addButton(withTitle: "取消")
    alert.addButton(withTitle: action)
    return alert.runModal() == .alertSecondButtonReturn
}

@MainActor
final class ShareModel: ObservableObject {
    @Published private(set) var snapshot: Snapshot?
    @Published private(set) var error = ""
    @Published private(set) var busy = false
    @Published private(set) var offline = false
    @Published var selection = Set<String>()
    @Published var address = ""
    @Published var search = ""
    @Published var sharedOnly = false
    private var host: Host?
    private var timer: Timer?
    private var pending: Request?
    private var inFlight = false
    private var tick = 0
    private var quitting = false
    private var chosenPeer: Peer?

    var devices: [USBDevice] { snapshot?.devices ?? [] }
    var sharing: Bool { snapshot?.sharing == true }
    var peers: [Peer] { snapshot?.discovery.peers ?? [] }
    var connected: Int { devices.filter(\.connected).count }
    var target: String { address.trimmingCharacters(in: .whitespacesAndNewlines) }
    var visible: [USBDevice] {
        let q = search.trimmingCharacters(in: .whitespacesAndNewlines)
        return devices.filter { d in
            (!sharedOnly || d.shared) && (q.isEmpty ||
                [d.alias, d.name, d.code, d.location, d.bus].contains { $0.localizedCaseInsensitiveContains(q) })
        }
    }
    var canApply: Bool {
        !offline && !busy && !target.isEmpty && !selection.isEmpty &&
            selection != Set(devices.filter(\.shared).map(\.token))
    }

    func start() {
        guard host == nil, !quitting else { return }
        do {
            host = try Host()
            offline = false
            request(Request(action: "scan"))
            timer = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in
                Task { @MainActor in self?.poll() }
            }
        } catch {
            self.error = error.localizedDescription
            offline = true
        }
    }

    private func poll() {
        guard !inFlight, !quitting else { return }
        tick = (tick + 1) % 4
        let scan = !sharing && (tick == 0 || snapshot == nil)
        request(Request(action: scan ? "scan" : "state"), automatic: true)
    }

    private func request(_ request: Request, automatic: Bool = false) {
        guard let host, !quitting else { return }
        if !automatic {
            busy = true
            error = ""
        }
        if inFlight {
            // Queue a click arriving during an automatic poll. The helper checks
            // the version captured at click time before changing the export.
            if !automatic { pending = request }
            return
        }
        inFlight = true
        host.send(request) { [weak self] result in
            guard let self, !self.quitting else { return }
            self.inFlight = false
            switch result {
            case .success(let reply):
                if reply.ok, let state = reply.state {
                    self.update(state, reset: request.action == "apply" || request.action == "stop")
                } else {
                    self.error = reply.error ?? "无法读取 USB 服务状态。"
                }
            case .failure(let failure):
                self.error = failure.localizedDescription
                self.timer?.invalidate()
                self.pending = nil
                self.snapshot = nil
                self.selection.removeAll()
                host.shutdown { [weak self] in
                    self?.host = nil
                    self?.offline = true
                }
            }
            if let next = self.pending {
                self.pending = nil
                self.request(next)
            } else {
                self.busy = false
            }
        }
    }

    private func update(_ state: Snapshot, reset: Bool) {
        let old = Dictionary(uniqueKeysWithValues: devices.map { ($0.token, $0.bus) })
        var next = selection.intersection(state.devices.map(\.token))
        for d in state.devices where reset || old[d.token] != d.bus || d.claimed {
            if d.shared { next.insert(d.token) } else { next.remove(d.token) }
        }
        selection = next
        snapshot = state
        if state.sharing {
            address = state.peer
            chosenPeer = nil
        } else {
            sharedOnly = false
            if let chosenPeer, !state.discovery.peers.contains(chosenPeer) {
                self.chosenPeer = nil
                address = ""
                error = "选择的 Windows 已离线，请重新选择或手动填写地址。"
            }
        }
    }

    func choose(_ peer: Peer?) {
        chosenPeer = peer
        address = peer?.address ?? ""
    }

    func editAddress(_ text: String) {
        chosenPeer = nil
        address = text
    }

    func scan() { request(Request(action: "scan")) }
    func discovery(_ enabled: Bool) {
        if !enabled, chosenPeer != nil { choose(nil) }
        request(Request(action: "discovery", enabled: enabled))
    }

    func rename(_ device: USBDevice, to alias: String) {
        guard !busy, !offline, let snap = snapshot,
              snap.devices.contains(where: { $0.token == device.token }),
              DeviceAlias.validationError(alias) == nil else { return }
        request(Request(action: "rename", version: snap.version, token: device.token, alias: alias))
    }

    func apply() {
        guard canApply, let snap = snapshot else { return }
        let chosen = devices.filter { selection.contains($0.token) }
        let action = Request(action: "apply", version: snap.version,
                             selected: chosen.map(\.token), peer: target)
        let added = chosen.filter { !$0.shared }
        if !added.isEmpty {
            let names = added.prefix(4).map(\.description).joined(separator: "、") +
                (added.count > 4 ? " 等 \(added.count) 台设备" : "")
            let warning = "Windows 连接后将独占所选设备。请先推出已挂载的磁盘，并保留 Mac 所需的键鼠和网卡。"
            guard confirm("允许 \(target) 使用 \(names)？", detail: warning, action: "允许共享")
            else { return }
        }
        guard chosenPeer == nil || peers.contains(where: { $0 == chosenPeer }),
              action.peer == target else { return }
        request(action)
    }

    func revoke(_ d: USBDevice) {
        guard let snap = snapshot,
              confirm("停止共享「\(d.description)」？", detail: "这台设备的连接将立即中断，请先完成读写。",
                      action: "停止共享") else { return }
        request(Request(action: "revoke", version: snap.version, token: d.token))
    }

    func stop() {
        guard let snap = snapshot, sharing,
              confirm("停止全部共享？", detail: "所有设备将从 Windows 断开，请先完成读写。",
                      action: "停止全部共享") else { return }
        request(Request(action: "stop", version: snap.version))
    }

    func shutdown(_ completion: @escaping @MainActor () -> Void) {
        quitting = true
        timer?.invalidate()
        pending = nil
        if let host { host.shutdown(completion) } else { completion() }
    }

    #if LABUSB_PREVIEW
    static func preview() -> ShareModel {
        let scope = USBDevice(token: "a", name: "USB Test & Measurement Device", alias: "工作台示波器",
                              code: "1ABC:0001", location: "1-3@5", bus: "1-1", error: "",
                              interfaces: 1, speed: 3, classes: [254], connected: true, claimed: true,
                              traffic: Traffic(read: 48168960, written: 81920, requests: 1286, errors: 0,
                                               connections: 1, readRate: 2437120, writeRate: 32768))
        let cable = USBDevice(token: "b", name: "FPGA Download Cable", alias: "主板 FPGA 下载器",
                              code: "1ABC:0002", location: "1-4@6", bus: "1-2", error: "",
                              interfaces: 2, speed: 3, classes: [255], connected: true, claimed: true,
                              traffic: Traffic(read: 172032, written: 8912896, requests: 475, errors: 0,
                                               connections: 1, readRate: 12288, writeRate: 663552))
        let other = USBDevice(token: "c", name: "USB Audio Interface", alias: "",
                              code: "1ABC:0003", location: "2-2@7", bus: "", error: "",
                              interfaces: 3, speed: 2, classes: [1], connected: false, claimed: false,
                              traffic: nil)
        let model = ShareModel()
        let pc = Peer(address: "192.168.0.28", code: "0A926C")
        let nearby = Discovery(enabled: true, code: "D8B452", error: "", peers: [pc])
        model.update(Snapshot(version: 1, peer: pc.address, address: "192.168.0.11", scanError: "",
                              devices: [scope, cable, other], discovery: nearby), reset: true)
        return model
    }
    #endif
}
