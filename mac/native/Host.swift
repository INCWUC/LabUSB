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

    var summary: String {
        let size: (Int) -> String = {
            ByteCountFormatter.string(fromByteCount: Int64($0), countStyle: .file)
        }
        let failures = errors > 0 ? " · 失败 \(errors) 次" : ""
        return "读 \(size(read)) · 写 \(size(written)) · \(requests) 次请求" + failures
    }
}

struct USBDevice: Decodable, Identifiable {
    let token, name, code, location, bus, error: String
    let interfaces, speed: Int
    let classes: [Int]
    let connected, claimed: Bool
    let traffic: Traffic?
    var id: String { token }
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
        let host = try Host(testing: true)
        defer { if host.process.isRunning { host.process.terminate() } }
        let result = try host.exchange(Request(action: "state"))
        guard result.ok, let state = result.state, !state.sharing, !state.discovery.enabled else {
            throw HostError(message: result.error ?? "Unexpected startup state")
        }
        try host.input.fileHandleForWriting.close()
        host.process.waitUntilExit()
        guard host.process.terminationStatus == 0 else {
            throw HostError(message: "USB helper failed to exit cleanly")
        }
        print("PASS Native app received helper state and closed the worker via EOF")
    }
}
