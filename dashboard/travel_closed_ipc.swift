import Darwin
import Foundation
import LocalAuthentication
import SystemConfiguration

private let service = "org.orrery.closed-display"
private let brokerID = "org.orrery.closed-display.broker"
private let clientID = "org.orrery.closed-display.client"
private let root = "/Library/Application Support/ORRERY/ClosedDisplay"

@objc protocol ClosedDisplayIPC {
    func request(_ operation: String, seconds: Int, lease: String, reply: @escaping (String?) -> Void)
}

private func requirement(_ identifier: String) -> String? {
    // The team is embedded in the signed __info_plist by the packager.
    guard let team = Bundle.main.object(forInfoDictionaryKey: "ORRERYClosedDisplayTeamID") as? String,
          team.utf8.count == 10,
          team.utf8.allSatisfy({ (65...90).contains($0) || (48...57).contains($0) }) else { return nil }
    return "anchor apple generic and identifier \"\(identifier)\" and certificate leaf[subject.OU] = \"\(team)\""
}

private func consoleUID() -> uid_t? {
    var uid = uid_t.max
    guard let user = SCDynamicStoreCopyConsoleUser(nil, &uid, nil) as String?,
          user != "loginwindow", uid != 0, uid != uid_t.max else { return nil }
    return uid
}

private func valid(_ operation: String, _ seconds: Int, _ lease: String) -> Bool {
    switch operation {
    case "acquire": return (60...7200).contains(seconds) && lease.isEmpty
    case "ready", "settled": return seconds == 0 && lease.isEmpty
    case "active", "renew", "release": return seconds == 0 && lease.utf8.count == 36 && UUID(uuidString: lease) != nil
    default: return false
    }
}

#if CLOSED_DISPLAY_BROKER
private enum WorkerStartup: Error { case blocked }

private final class Worker {
    let process = Process()
    let input = Pipe()
    let output = Pipe()
    let lock = NSLock()

    init() throws {
        process.executableURL = URL(fileURLWithPath: root + "/runtime/bin/python3")
        process.arguments = ["-I", "-S", root + "/dashboard/travel_closed_worker.py"]
        process.environment = ["LC_ALL": "C"]
        process.standardInput = input
        process.standardOutput = output
        // A dead worker must cause launchd to start a new broker, even without requests.
        process.terminationHandler = { child in
            exit(child.terminationReason == .exit && child.terminationStatus == EX_CONFIG
                 ? EXIT_SUCCESS : EXIT_FAILURE)
        }
        try process.run()
        let response = readReply()
        if response == "blocked" { throw WorkerStartup.blocked }
        guard response == "ready" else { throw CocoaError(.fileReadUnknown) }
    }

    private func readReply() -> String? {
        let stream = output.fileHandleForReading
        var fd = pollfd(fd: stream.fileDescriptor, events: Int16(POLLIN), revents: 0)
        let deadline = ProcessInfo.processInfo.systemUptime + 9
        var buffer = Data()
        while buffer.count < 64 {
            let remaining = deadline - ProcessInfo.processInfo.systemUptime
            guard remaining > 0, poll(&fd, 1, Int32(remaining * 1000)) > 0,
                  let byte = try? stream.read(upToCount: 1), !byte.isEmpty else { return nil }
            if byte == Data([10]) { return String(data: buffer, encoding: .utf8) }
            buffer.append(byte)
        }
        return nil
    }

    func request(uid: uid_t, operation: String, seconds: Int, lease: String) -> String? {
        lock.lock()
        defer { lock.unlock() }
        do {
            var data = try JSONSerialization.data(withJSONObject: ["uid": uid, "operation": operation,
                                                                    "seconds": seconds, "lease": lease])
            data.append(10)
            try input.fileHandleForWriting.write(contentsOf: data)
            guard let response = readReply() else { exit(EXIT_FAILURE) }
            if response == "blocked" { exit(EXIT_SUCCESS) }
            return response == "error" ? nil : response
        } catch {
            exit(EXIT_FAILURE)
        }
    }
}

private final class Peer: NSObject, ClosedDisplayIPC {
    let uid: uid_t
    let worker: Worker

    init(uid: uid_t, worker: Worker) { self.uid = uid; self.worker = worker }

    func request(_ operation: String, seconds: Int, lease: String, reply: @escaping (String?) -> Void) {
        guard valid(operation, seconds, lease), operation != "acquire" || consoleUID() == uid else {
            reply(nil)
            return
        }
        reply(worker.request(uid: uid, operation: operation, seconds: seconds, lease: lease))
    }
}

@available(macOS 13.0, *)
private final class Broker: NSObject, NSXPCListenerDelegate {
    let worker: Worker
    let clientRequirement: String

    init(worker: Worker, clientRequirement: String) { self.worker = worker; self.clientRequirement = clientRequirement }

    func listener(_ listener: NSXPCListener, shouldAcceptNewConnection incoming: NSXPCConnection) -> Bool {
        let uid = incoming.effectiveUserIdentifier
        guard uid != 0, uid != uid_t.max else { return false }
        incoming.setCodeSigningRequirement(clientRequirement)
        incoming.exportedInterface = NSXPCInterface(with: ClosedDisplayIPC.self)
        incoming.exportedObject = Peer(uid: uid, worker: worker)
        incoming.resume()
        return true
    }
}

if #available(macOS 13.0, *), geteuid() == 0, let clientRequirement = requirement(clientID) {
    signal(SIGPIPE, SIG_IGN)
    do {
        let broker = Broker(worker: try Worker(), clientRequirement: clientRequirement)
        let listener = NSXPCListener(machServiceName: service)
        listener.delegate = broker
        listener.resume()
        withExtendedLifetime((broker, listener)) { dispatchMain() }
    } catch {
        if case WorkerStartup.blocked = error { exit(EXIT_SUCCESS) }
        fputs("Closed-display worker unavailable\n", stderr)
        exit(EXIT_FAILURE)
    }
}
fputs("Closed-display broker is disabled or missing signing configuration\n", stderr)
exit(EXIT_SUCCESS)
#else
private final class Reply: @unchecked Sendable {
    let ready = DispatchSemaphore(value: 0)
    private let lock = NSLock()
    private var completed = false
    private var result: String?

    func finish(_ value: String?) {
        lock.lock()
        defer { lock.unlock() }
        guard !completed else { return }
        completed = true
        result = value
        ready.signal()
    }

    func wait(_ seconds: Int) -> String? {
        guard ready.wait(timeout: .now() + .seconds(seconds)) == .success else { return nil }
        lock.lock()
        defer { lock.unlock() }
        return result
    }
}

private func consent(_ seconds: Int) -> Bool {
    guard getuid() != 0, getuid() == geteuid(), consoleUID() == getuid() else { return false }
    let context = LAContext()
    let response = Reply()
    context.evaluatePolicy(.deviceOwnerAuthentication,
                           localizedReason: "Allow ORRERY to keep this Mac awake with the lid closed for up to \(seconds) seconds") { ok, _ in
        response.finish(ok ? "approved" : nil)
    }
    defer { context.invalidate() }
    return response.wait(75) == "approved"
}

@available(macOS 13.0, *)
private func client() -> String? {
    let args = Array(CommandLine.arguments.dropFirst())
    guard getuid() != 0, getuid() == geteuid(), let required = requirement(brokerID),
          let operation = args.first else { return nil }
    let withoutArguments = operation == "ready" || operation == "settled"
    guard args.count == (withoutArguments ? 1 : 2) else { return nil }
    let seconds = operation == "acquire" ? Int(args[1]) ?? 0 : 0
    let lease = operation == "acquire" || withoutArguments ? "" : args[1]
    guard valid(operation, seconds, lease) else { return nil }
    if operation == "acquire" {
        guard consent(seconds) else { return nil }
        print("approved")
        fflush(stdout)
        // Consent authorizes this request only. EOF or cancellation never acquires a lease.
        guard readLine() == "commit" else { return nil }
    }
    let connection = NSXPCConnection(machServiceName: service, options: .privileged)
    connection.setCodeSigningRequirement(required)
    connection.remoteObjectInterface = NSXPCInterface(with: ClosedDisplayIPC.self)
    let response = Reply()
    connection.invalidationHandler = { response.finish(nil) }
    connection.interruptionHandler = { response.finish(nil) }
    connection.resume()
    defer { connection.invalidate() }
    guard let peer = connection.remoteObjectProxyWithErrorHandler({ _ in response.finish(nil) }) as? ClosedDisplayIPC else { return nil }
    peer.request(operation, seconds: seconds, lease: lease) { response.finish($0) }
    return response.wait(10)
}

if #available(macOS 13.0, *), let result = client() {
    print(result)
    exit(EXIT_SUCCESS)
}
exit(EXIT_FAILURE)
#endif
