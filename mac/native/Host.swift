import Darwin
import Foundation

struct Peer: Decodable, Identifiable, Equatable {
    let address, code: String
    var id: String { address + "/" + code }
}

struct Discovery: Decodable {
    let enabled: Bool
    let code, error: String
    let peers: [Peer]
}

struct Traffic: Decodable {
    let read, written, requests, errors, connections: Int
    let readRate, writeRate: Double

    static func size(_ bytes: Double) -> String {
        guard bytes.isFinite, bytes > 0 else { return "0 B" }
        let units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"]
        var n = bytes
        var i = 0
        while n >= 1024 && i < units.count - 1 { n /= 1024; i += 1 }
        let value = String(format: i > 0 && n < 100 ? "%.1f" : "%.0f", n)
        return value + " " + units[i]
    }

    var summary: String {
        "累计读 \(Self.size(Double(read))) · 写 \(Self.size(Double(written))) · \(requests) 次请求"
    }
}

enum DeviceAlias {
    static let limit = 32

    static func validationError(_ text: String) -> String? {
        if text.unicodeScalars.count > limit { return "别名最多可用 \(limit) 个字符。" }
        for scalar in text.unicodeScalars {
            if scalar == " " { continue }
            if scalar == "/" || scalar == "\\" { return "别名中不能使用正斜线或反斜线。" }
            switch scalar.properties.generalCategory {
            case .control, .format, .unassigned, .privateUse, .surrogate,
                 .lineSeparator, .paragraphSeparator, .spaceSeparator:
                return "请移除换行、特殊空格或不可见字符。"
            default:
                break
            }
        }
        return nil
    }
}

struct USBDevice: Decodable, Identifiable {
    let token, name, alias, code, location, bus, error: String
    let interfaces, speed: Int
    let classes: [Int]
    let connected, claimed: Bool
    let traffic: Traffic?
    var id: String { token }
    var displayName: String { alias.isEmpty ? name : alias }
    var description: String { "\(displayName)（\(location)）" }
    var shared: Bool { !bus.isEmpty }
    var rate: String {
        [1: "1.5 Mb/s", 2: "12 Mb/s", 3: "480 Mb/s", 5: "5 Gb/s", 6: "10 Gb/s+"][speed] ?? ""
    }
    var symbol: String {
        if classes.contains(8) { return "externaldrive" }
        if classes.contains(14) { return "video" }
        if classes.contains(1) { return "headphones" }
        if classes.contains(3) { return "keyboard" }
        if classes.contains(7) { return "printer" }
        return "cable.connector"
    }
}

struct Snapshot: Decodable {
    let version: Int
    let peer, address, scanError: String
    let devices: [USBDevice]
    let discovery: Discovery
    var sharing: Bool { !peer.isEmpty }
}

struct Request: Encodable {
    let action: String
    var version: Int?
    var selected: [String]?
    var peer: String?
    var token: String?
    var enabled: Bool?
    var alias: String?
}

struct Response: Decodable {
    let ok: Bool
    let state: Snapshot?
    let error: String?
}

struct HostError: LocalizedError {
    let message: String
    var errorDescription: String? { message }
}

// A single private pipe pair, never a shell command or externally reachable API.
// Only one exchange runs at a time. Reads and writes stay off the AppKit thread.
final class Host: @unchecked Sendable {
    private let process = Process()
    private let input = Pipe()
    private let output = Pipe()
    private let queue = DispatchQueue(label: "LabUSB.helper")

    init(testing: Bool = false) throws {
        let executable = Bundle.main.bundleURL
            .appendingPathComponent("Contents/Helpers/labusb-host/labusb-host")
        guard FileManager.default.isExecutableFile(atPath: executable.path) else {
            throw HostError(message: "找不到 USB 服务程序，请重新解压并复制完整的 LabUSB.app。")
        }
        process.executableURL = executable
        if testing { process.arguments = ["--no-discovery"] }
        process.currentDirectoryURL = executable.deletingLastPathComponent()
        process.standardInput = input
        process.standardOutput = output
        try process.run()
    }

    private func exchange(_ request: Request) throws -> Response {
        var message = try JSONEncoder().encode(request)
        message.append(10)
        try input.fileHandleForWriting.write(contentsOf: message)
        var line = Data()
        var buffer = [UInt8](repeating: 0, count: 16384)
        let descriptor = output.fileHandleForReading.fileDescriptor
        while line.count < 4 * 1024 * 1024 {
            let count = buffer.withUnsafeMutableBytes { raw in
                Darwin.read(descriptor, raw.baseAddress, raw.count)
            }
            if count < 0 && errno == EINTR { continue }
            guard count > 0 else {
                throw HostError(message: "USB 服务已退出，请重新启动服务。")
            }
            line.append(contentsOf: buffer.prefix(count))
            if line.last == 10 {
                return try JSONDecoder().decode(Response.self, from: line)
            }
        }
        throw HostError(message: "USB 服务的设备列表过长。")
    }

    func send(_ request: Request, completion: @escaping @MainActor (Result<Response, Error>) -> Void) {
        queue.async {
            let result = Result { try self.exchange(request) }
            DispatchQueue.main.async { completion(result) }
        }
    }

    func shutdown(_ completion: @escaping @MainActor () -> Void) {
        // EOF lets the helper drain USB requests and restore claimed interfaces.
        // The deadline also covers a helper stuck on an earlier read.
        queue.async {
            try? self.input.fileHandleForWriting.close()
            self.process.waitUntilExit()
            DispatchQueue.main.async { completion() }
        }
        DispatchQueue.global().asyncAfter(deadline: .now() + 8) {
            if self.process.isRunning { self.process.terminate() }
        }
    }

    static func selfTest() throws {
        // Verify the UI and the helper agree on alias, speed and identity fields
        // even on CI machines without physical USB devices.
        let fixture = Data(#"{"token":"test","name":"Probe","alias":"通道 A","code":"1234:ABCD","location":"1-1@2","bus":"1-1","error":"","interfaces":1,"speed":3,"classes":[255],"connected":true,"claimed":true,"traffic":{"read":1536,"written":8,"requests":2,"errors":0,"connections":1,"readRate":1536.5,"writeRate":8}}"#.utf8)
        let device = try JSONDecoder().decode(USBDevice.self, from: fixture)
        let rename = Request(action: "rename", version: 1, token: device.token, alias: device.alias)
        let message = try JSONSerialization.jsonObject(with: JSONEncoder().encode(rename)) as? [String: Any]
        guard device.displayName == "通道 A", device.traffic?.readRate == 1536.5,
              device.traffic?.writeRate == 8, Traffic.size(0) == "0 B",
              message?["alias"] as? String == device.alias,
              message?["token"] as? String == device.token,
              message?["version"] as? Int == 1,
              DeviceAlias.validationError(String(repeating: "测", count: 32)) == nil,
              DeviceAlias.validationError(String(repeating: "测", count: 33)) != nil,
              DeviceAlias.validationError("A/B") != nil,
              DeviceAlias.validationError("A\nB") != nil else {
            throw HostError(message: "USB device metadata self-test failed")
        }
        let host = try Host(testing: true)
        defer { if host.process.isRunning { host.process.terminate() } }
        let result = try host.exchange(Request(action: "state"))
        guard result.ok, let state = result.state, !state.sharing, !state.discovery.enabled else {
            throw HostError(message: result.error ?? "Unexpected startup state")
        }
        let stale = try host.exchange(Request(action: "rename", version: state.version,
                                              token: "no-such-device", alias: ""))
        guard !stale.ok, stale.error != nil else {
            throw HostError(message: "Helper accepted an unavailable USB device")
        }
        try host.input.fileHandleForWriting.close()
        host.process.waitUntilExit()
        guard host.process.terminationStatus == 0 else {
            throw HostError(message: "USB helper failed to exit cleanly")
        }
        print("PASS Native app received helper state and closed the worker via EOF")
    }
}
