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
                    TextField("搜索别名、设备名称、VID、PID 或位置", text: $model.search)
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
                }.frame(maxWidth: .infinity, maxHeight: .infinity)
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
    @State private var editing = false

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
    private var statusColor: Color {
        if device.connected { return jade }
        return device.shared ? .blue : .secondary
    }

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            Toggle(device.displayName, isOn: checked).labelsHidden().toggleStyle(.checkbox)
                .disabled(device.claimed || model.busy)
                .padding(.top, 8)
            Image(systemName: device.symbol)
                .font(.title3).frame(width: 34, height: 34)
                .foregroundColor(statusColor)
                .background(statusColor.opacity(0.09), in: RoundedRectangle(cornerRadius: 8))
            VStack(alignment: .leading, spacing: 6) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(verbatim: device.displayName)
                        .fontWeight(.semibold).fixedSize(horizontal: false, vertical: true)
                    Button { editing = true } label: {
                        Image(systemName: "pencil").frame(width: 20, height: 18)
                    }
                    .buttonStyle(.borderless)
                    .disabled(model.busy || model.offline)
                    .accessibilityLabel("编辑设备别名")
                    .help("设置或清除设备别名")
                    .popover(isPresented: $editing) {
                        AliasEditor(device: device, model: model)
                    }
                }
                if !device.alias.isEmpty {
                    Text(verbatim: device.name).font(.callout).foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Text("\(device.code)  ·  \(device.location)  ·  \(device.interfaces) 接口  \(device.rate)")
                    .monospacedDigit().font(.caption).foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
                if let traffic = device.traffic, traffic.connections > 0 {
                    TransferInfo(traffic: traffic, live: device.connected)
                }
                if !device.error.isEmpty {
                    Text(device.error).font(.caption).foregroundColor(.orange)
                        .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                }
            }.frame(maxWidth: .infinity, alignment: .leading)
            VStack(alignment: .trailing, spacing: 8) {
                Text(device.shared ? "\(status) · \(device.bus)" : status)
                    .font(.caption.weight(.semibold)).monospacedDigit()
                    .foregroundColor(statusColor)
                    .padding(.vertical, 4).padding(.horizontal, 9)
                    .background(statusColor.opacity(0.09), in: Capsule())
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
private struct TransferInfo: View {
    let traffic: Traffic
    let live: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            if live {
                HStack(spacing: 16) {
                    Label("读 \(Traffic.size(traffic.readRate))/s", systemImage: "arrow.down")
                        .foregroundColor(traffic.readRate > 0 ? jade : .secondary)
                    Label("写 \(Traffic.size(traffic.writeRate))/s", systemImage: "arrow.up")
                        .foregroundColor(traffic.writeRate > 0 ? .blue : .secondary)
                }.font(.callout.weight(.medium))
            }
            Text(traffic.summary).foregroundColor(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            if traffic.errors > 0 {
                Label("失败 \(traffic.errors) 次", systemImage: "exclamationmark.triangle")
                    .foregroundColor(.orange)
                    .help("失败次数也包含设备在枚举期间拒绝的请求。")
            }
        }
        .font(.caption).monospacedDigit()
        .padding(.top, 3)
        .help("速率为最近一段时间的 USB 有效数据量，累计值从本次共享开始计算。")
    }
}

@MainActor
private struct AliasEditor: View {
    let device: USBDevice
    @ObservedObject var model: ShareModel
    @State private var draft: String
    @Environment(\.dismiss) private var dismiss
    @FocusState private var focused: Bool

    init(device: USBDevice, model: ShareModel) {
        self.device = device
        self.model = model
        _draft = State(initialValue: device.alias)
    }

    private var value: String { draft.trimmingCharacters(in: CharacterSet(charactersIn: " ")) }
    private var validation: String? { DeviceAlias.validationError(value) }
    private var canSave: Bool { !model.busy && value != device.alias && validation == nil }

    private func save() {
        guard canSave else { return }
        model.rename(device, to: value)
        dismiss()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("设备别名").font(.headline)
            Text(verbatim: device.name).fixedSize(horizontal: false, vertical: true)
            Text("\(device.code)  ·  \(device.location)")
                .font(.caption).foregroundColor(.secondary).monospacedDigit()
            HStack {
                TextField("左侧下载器", text: $draft)
                    .textFieldStyle(.roundedBorder).focused($focused).onSubmit(save)
                Text("\(value.unicodeScalars.count)/\(DeviceAlias.limit)")
                    .font(.caption).foregroundColor(.secondary).monospacedDigit()
            }
            if let validation {
                Text(validation).font(.caption).foregroundColor(.orange)
            } else {
                Text("Windows 刷新后可见。拔下设备或退出 Mac 应用后，别名会自动清除。")
                    .font(.callout).foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                if !device.alias.isEmpty {
                    Button("清除别名") {
                        model.rename(device, to: "")
                        dismiss()
                    }.disabled(model.busy)
                }
                Spacer()
                Button("取消") { dismiss() }.keyboardShortcut(.cancelAction)
                Button("保存", action: save).keyboardShortcut(.defaultAction).disabled(!canSave)
            }
        }
        .padding(18).frame(width: 344)
        .onAppear { focused = true }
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
