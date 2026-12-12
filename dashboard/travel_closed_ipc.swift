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

private enum TrustedPayload {
    private static func unchanged(_ path: String, observed: stat) -> Bool {
        var current = stat()
        guard lstat(path, &current) == 0 else { return false }
        return current.st_dev == observed.st_dev && current.st_ino == observed.st_ino
            && current.st_mode == observed.st_mode && current.st_uid == observed.st_uid
            && current.st_gid == observed.st_gid && current.st_nlink == observed.st_nlink
            && current.st_ctimespec.tv_sec == observed.st_ctimespec.tv_sec
            && current.st_ctimespec.tv_nsec == observed.st_ctimespec.tv_nsec
    }

    private static func noWritableACL(_ path: String, observed: stat) -> Bool {
        guard let acl = acl_get_file(path, ACL_TYPE_EXTENDED) else {
            return errno == ENOENT && unchanged(path, observed: observed)
        }
        defer { acl_free(UnsafeMutableRawPointer(acl)) }
        guard acl_valid(acl) == 0 else { return false }
        var entry: acl_entry_t?
        var position = Int32(truncatingIfNeeded: ACL_FIRST_ENTRY.rawValue)
        let writes: [acl_perm_t] = [ACL_WRITE_DATA, ACL_APPEND_DATA, ACL_DELETE,
            ACL_DELETE_CHILD, ACL_WRITE_ATTRIBUTES, ACL_WRITE_EXTATTRIBUTES,
            ACL_WRITE_SECURITY, ACL_CHANGE_OWNER]
        while acl_get_entry(acl, position, &entry) == 0 {
            position = Int32(truncatingIfNeeded: ACL_NEXT_ENTRY.rawValue)
            guard let entry else { return false }
            var tag = ACL_UNDEFINED_TAG
            guard acl_get_tag_type(entry, &tag) == 0 else { return false }
            if tag == ACL_EXTENDED_DENY { continue }
            guard tag == ACL_EXTENDED_ALLOW else { return false }
            var permissions: acl_permset_t?
            guard acl_get_permset(entry, &permissions) == 0, let permissions else { return false }
            for permission in writes {
                if acl_get_perm_np(permissions, permission) != 0 { return false }
            }
        }
        return errno == EINVAL && unchanged(path, observed: observed)
    }

    private static func metadata(_ path: String, owner: uid_t) -> mode_t? {
        var info = stat()
        guard lstat(path, &info) == 0, info.st_uid == owner,
              info.st_mode & 0o022 == 0, noWritableACL(path, observed: info) else { return nil }
        let kind = info.st_mode & mode_t(S_IFMT)
        return kind == mode_t(S_IFDIR) || kind == mode_t(S_IFREG) ? kind : nil
    }

    static func ancestors(_ path: String, owner: uid_t = 0) -> Bool {
        var url = URL(fileURLWithPath: path)
        guard url.standardizedFileURL.path == path else { return false }
        var paths = [String]()
        while true {
            paths.append(url.path)
            if url.path == "/" { break }
            url.deleteLastPathComponent()
        }
        // Once a parent is trusted, an unprivileged caller cannot swap a child.
        return paths.reversed().allSatisfy { metadata($0, owner: owner) == mode_t(S_IFDIR) }
    }

    static func tree(_ path: String, owner: uid_t = 0) -> Bool {
        var pending = [path]
        var inspected = 0
        while let item = pending.popLast() {
            inspected += 1
            guard inspected <= 100_000, let kind = metadata(item, owner: owner) else { return false }
            if kind == mode_t(S_IFDIR) {
                guard let children = try? FileManager.default.contentsOfDirectory(atPath: item) else { return false }
                // contentsOfDirectory includes dotfiles; no symlink is followed.
                pending.append(contentsOf: children.map { item + "/" + $0 })
            }
        }
        return true
    }

    static func layout(_ path: String) -> Bool {
        let files = ["runtime/bin/python3", "dashboard/travel_closed_worker.py",
                     "dashboard/travel_closed_provider.py", "dashboard/travel_mode.py",
                     "dashboard/travel_closed_paths.py"]
        for file in files {
            var info = stat()
            guard lstat(path + "/" + file, &info) == 0,
                  info.st_mode & mode_t(S_IFMT) == mode_t(S_IFREG) else { return false }
        }
        var library = stat()
        guard lstat(path + "/runtime/lib", &library) == 0,
              library.st_mode & mode_t(S_IFMT) == mode_t(S_IFDIR) else { return false }
        for file in ["runtime/pyvenv.cfg", "runtime/bin/pyvenv.cfg"] {
            var info = stat()
            if lstat(path + "/" + file, &info) == 0 || errno != ENOENT { return false }
        }
        return true
    }

    static func installed() -> Bool {
        ancestors(root) && tree(root) && layout(root)
    }
}

#if CLOSED_DISPLAY_PAYLOAD_TEST
// This separate, unprivileged test binary cannot start a broker or a worker.
let arguments = Array(CommandLine.arguments.dropFirst())
if getuid() != 0, arguments.count == 2, ["owned", "root"].contains(arguments[0]) {
    let owner: uid_t = arguments[0] == "root" ? 0 : getuid()
    exit(TrustedPayload.tree(arguments[1], owner: owner) && TrustedPayload.layout(arguments[1]) ? 0 : 1)
}
exit(EXIT_FAILURE)
#elseif CLOSED_DISPLAY_BROKER
private enum WorkerStartup: Error { case blocked }

private final class Worker {
    let process = Process()
    let input = Pipe()
    let output = Pipe()
    let lock = NSLock()

    init() throws {
        guard TrustedPayload.installed(), TrustedPayload.ancestors("/private/var/db") else { throw WorkerStartup.blocked }
        process.executableURL = URL(fileURLWithPath: root + "/runtime/bin/python3")
        // A complete fixed environment and PYTHONHOME bind even startup imports
        // to the verified runtime. -I would ignore this PYTHONHOME setting.
        process.arguments = ["-s", "-S", "-P", root + "/dashboard/travel_closed_worker.py"]
        process.environment = ["LC_ALL": "C", "PYTHONHOME": root + "/runtime",
                               "PYTHONPLATLIBDIR": "lib", "PYTHONDONTWRITEBYTECODE": "1"]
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
