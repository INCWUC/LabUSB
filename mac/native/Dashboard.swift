import AppKit
import SwiftUI

private let jade = Color(red: 0.035, green: 0.49, blue: 0.43)

@MainActor
struct Dashboard: View {
    @ObservedObject var model: ShareModel
    var body: some View {
        VStack(spacing: 0) {
            header
            Divider()
            if !message.isEmpty {
                HStack {
                    Image(systemName: "exclamationmark.triangle.fill").foregroundColor(.orange)
                    Text(message).textSelection(.enabled).lineLimit(4).help(message)
                    Spacer()
                    if model.offline {
                        Button("重启服务") { model.start() }
                    }
                }
                .padding(13)
                .background(Color.orange.opacity(0.09))
            }
            HStack(spacing: 0) {
                DeviceList(model: model)
                Divider()
                Sidebar(model: model).frame(width: 292)
            }
        }
        .tint(jade)
        .frame(minWidth: 846, minHeight: 532)
        .background(Color(nsColor: .windowBackgroundColor))
    }

    private var message: String {
        if !model.error.isEmpty { return model.error }
        if let s = model.snapshot, !s.scanError.isEmpty { return "USB 扫描失败，正在重试。 " + s.scanError }
        return ""
    }

    private var header: some View {
        HStack(spacing: 12) {
            Image(systemName: "waveform.path.ecg")
                .font(.system(size: 21, weight: .semibold))
                .foregroundColor(.white)
                .frame(width: 36, height: 36)
                .background(jade, in: RoundedRectangle(cornerRadius: 10))
            Text("LabUSB").font(.title2.bold())
            Divider().frame(height: 18)
            Text("Mac 共享端").foregroundColor(.secondary)
            Spacer()
            if model.busy { ProgressView().controlSize(.small) }
            Circle().fill(model.sharing ? jade : Color.secondary.opacity(0.45)).frame(width: 8, height: 8)
            Text(model.sharing ? "已连接 \(model.connected) 台" : "未开启共享")
                .monospacedDigit()
        }
        .padding(.horizontal, 21).padding(.vertical, 15)
    }
}

@MainActor
private struct DeviceList: View {
    @ObservedObject var model: ShareModel
    var body: some View {
        let visible = model.visible
        let hidden = model.selection.subtracting(visible.map(\.token)).count
        return VStack(spacing: 0) {
            VStack(spacing: 12) {
                HStack {
                    Text("本机设备").font(.title3.weight(.semibold))
                    Text("\(model.devices.count)").foregroundColor(.secondary)
                    Spacer()
                    Button(action: model.scan) { Label("刷新", systemImage: "arrow.clockwise") }
                        .keyboardShortcut("r")
                        .disabled(model.offline || model.busy)
                }
                HStack(spacing: 14) {
                    TextField("搜索名称、VID、PID 或 USB 位置", text: $model.search)
                        .textFieldStyle(.roundedBorder)
                    Toggle("仅已共享", isOn: $model.sharedOnly)
                        .toggleStyle(.checkbox)
                        .disabled(!model.sharing)
                }
            }.padding(18)
            Divider()
            if visible.isEmpty {
                empty
            } else {
                ScrollView {
                    LazyVStack(spacing: 0) {
                        ForEach(visible) { device in
                            DeviceRow(device: device, model: model)
                            Divider()
                        }
                    }
                }
            }
            Divider()
            HStack {
                Text("已选 \(model.selection.count) 台").fontWeight(.medium)
                if hidden > 0 { Text("含已隐藏的 \(hidden) 台").foregroundColor(.secondary) }
                Spacer()
                Text("共享中 \(model.devices.filter(\.shared).count) 台").foregroundColor(.secondary)
            }.padding(.horizontal, 18).padding(.vertical, 12)
        }.background(Color(nsColor: .controlBackgroundColor))
    }

    private var empty: some View {
        let filtering = !model.search.isEmpty || model.sharedOnly
        return VStack(spacing: 10) {
            Image(systemName: filtering ? "magnifyingglass" : "cable.connector")
                .font(.system(size: 34))
            if filtering {
                Text("没有匹配的设备")
                Button("清除筛选") { model.search = ""; model.sharedOnly = false }
            } else if model.snapshot == nil {
                Text(model.offline ? "服务未运行" : "正在读取设备…")
            } else {
                Text("未发现可共享的 USB 设备")
                Text("接入设备并允许 Mac 访问后，点击刷新。").font(.callout)
            }
        }
        .foregroundColor(.secondary)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

@MainActor
private struct DeviceRow: View {
    let device: USBDevice
    @ObservedObject var model: ShareModel

    private var checked: Binding<Bool> {
        Binding(get: { model.selection.contains(device.token) }, set: { value in
            if value { model.selection.insert(device.token) }
            else { model.selection.remove(device.token) }
        })
    }

    private var status: String {
        if device.connected { return "已连接" }
        if device.claimed { return "切换中" }
        return device.shared ? "共享中" : "仅本机"
    }
    var body: some View {
        HStack(spacing: 12) {
            Toggle(device.name, isOn: checked).labelsHidden().toggleStyle(.checkbox)
                .disabled(device.claimed || model.busy)
            Image(systemName: device.symbol)
                .font(.title3).frame(width: 24).foregroundColor(.secondary)
            VStack(alignment: .leading, spacing: 5) {
                Text(device.name).fontWeight(.semibold).lineLimit(1).help(device.name)
                Text("\(device.code)  ·  \(device.location)  ·  \(device.interfaces) 接口  \(device.rate)")
                    .monospacedDigit().font(.caption).foregroundColor(.secondary).lineLimit(1)
                    .truncationMode(.middle)
                if let traffic = device.traffic, traffic.connections > 0 {
                    Text(traffic.summary).font(.caption).monospacedDigit()
                        .foregroundColor(traffic.errors > 0 ? .orange : .secondary)
                }
                if !device.error.isEmpty {
                    Text(device.error).font(.caption).foregroundColor(.orange)
                        .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                }
            }.frame(maxWidth: .infinity, alignment: .leading)
            VStack(alignment: .trailing, spacing: 6) {
                Text(device.shared ? "\(status) · \(device.bus)" : status)
                    .font(.callout.weight(.medium))
                    .foregroundColor(device.connected ? jade : .secondary)
                if device.shared {
                    Button(device.claimed ? "收回设备" : "停止共享") { model.revoke(device) }
                        .buttonStyle(.link).font(.caption).disabled(model.busy)
                }
            }.fixedSize()
        }
        .padding(.horizontal, 18).padding(.vertical, 15)
        .background(checked.wrappedValue ? jade.opacity(0.07) : Color.clear)
    }
}

@MainActor
private struct Sidebar: View {
    @ObservedObject var model: ShareModel
    private var discovery: Discovery? { model.snapshot?.discovery }
    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                Toggle("局域网自动发现", isOn: Binding(
                    get: { discovery?.enabled == true },
                    set: { model.discovery($0) }
                )).toggleStyle(.switch).font(.headline)
                    .disabled(model.snapshot == nil || model.busy)
                if let discovery, discovery.enabled {
                    HStack {
                        Text("本机识别码").foregroundColor(.secondary)
                        Spacer()
                        Text(discovery.code).font(.system(.title3, design: .monospaced).bold())
                            .textSelection(.enabled)
                    }
                    Text("在 Windows 的 LabUSB 中选择这个 Mac 识别码。")
                        .font(.callout).foregroundColor(.secondary)
                }
                if let discovery, !discovery.error.isEmpty {
                    Text(discovery.error).font(.caption).foregroundColor(.orange)
                }
                Divider()
                Text("允许连接的 Windows").font(.headline)
                if !model.sharing && discovery?.enabled == true {
                    Menu {
                        ForEach(model.peers) { peer in
                            Button("\(peer.code)    \(peer.address)") { model.choose(peer) }
                        }
                    } label: {
                        Text(model.peers.isEmpty ? "等待 Windows 发现…" : "选择附近的电脑（\(model.peers.count)）")
                    }.disabled(model.peers.isEmpty || model.busy)
                }
                TextField("手动输入 Windows IPv4", text: Binding(
                    get: { model.address }, set: { model.editAddress($0) }
                )).textFieldStyle(.roundedBorder).monospacedDigit()
                    .disabled(model.sharing || model.busy)
                if let state = model.snapshot, state.sharing {
                    VStack(alignment: .leading, spacing: 7) {
                        Text("本机连接地址").font(.caption).foregroundColor(.secondary)
                        HStack {
                            Text(state.address).font(.system(.body, design: .monospaced))
                                .textSelection(.enabled)
                            Spacer()
                            Button("复制") {
                                NSPasteboard.general.clearContents()
                                NSPasteboard.general.setString(state.address, forType: .string)
                            }.controlSize(.small)
                        }
                    }.padding(11).background(jade.opacity(0.09), in: RoundedRectangle(cornerRadius: 8))
                }
                Button { model.apply() } label: {
                    Text(model.sharing ? "更新共享" : "开始共享").frame(maxWidth: .infinity)
                }.buttonStyle(.borderedProminent).controlSize(.large).disabled(!model.canApply)
                if model.sharing {
                    Button { model.stop() } label: {
                        Text("停止全部共享").frame(maxWidth: .infinity)
                    }.controlSize(.large).disabled(model.busy)
                }
                Divider()
                Text("仅在可信局域网内使用。USB/IP 传输未加密，Windows 连接后会独占整台设备。")
                Text("关闭窗口后服务继续运行，可从菜单栏重新打开。")
            }.font(.callout).padding(18)
        }
    }
}
