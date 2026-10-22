import Foundation

/// An API failure. `status` 0 means the backend couldn't be reached at all.
struct APIError: Error, LocalizedError, Sendable {
    let status: Int
    let message: String

    var errorDescription: String? { message }
    var isConnection: Bool { status == 0 }
    var isUnavailable: Bool { status == 503 }
    var isCancelled: Bool { status == -1 }

    static let cancelled = APIError(status: -1, message: "Cancelled")
}

/// Client for the local Jarvis API on 127.0.0.1:<port>.
/// Every request goes to 127.0.0.1 (so the Host header is `127.0.0.1:<port>`, which the server
/// requires) and every state-changing request carries `X-Jarvis: 1`.
final class API: @unchecked Sendable {
    private let lock = NSLock()
    private var _port: Int
    private let session: URLSession

    var port: Int {
        get { lock.lock(); defer { lock.unlock() }; return _port }
        set { lock.lock(); _port = newValue; lock.unlock() }
    }

    init(port: Int) {
        _port = port
        let cfg = URLSessionConfiguration.ephemeral
        cfg.requestCachePolicy = .reloadIgnoringLocalCacheData
        cfg.urlCache = nil
        cfg.connectionProxyDictionary = [:]          // never route 127.0.0.1 through a proxy
        cfg.timeoutIntervalForRequest = 20
        cfg.timeoutIntervalForResource = 600
        cfg.httpMaximumConnectionsPerHost = 6
        cfg.waitsForConnectivity = false
        session = URLSession(configuration: cfg)
    }

    var baseURL: URL { URL(string: "http://127.0.0.1:\(port)")! }

    private static let decoder = JSONDecoder()

    func get<T: Decodable>(_ path: String, as: T.Type = T.self, timeout: TimeInterval = 20) async throws -> T {
        try await request("GET", path, body: nil, timeout: timeout)
    }

    func post<T: Decodable>(_ path: String, _ body: [String: Any] = [:], as: T.Type = T.self,
                            timeout: TimeInterval = 30) async throws -> T {
        try await request("POST", path, body: body, timeout: timeout)
    }

    func patch<T: Decodable>(_ path: String, _ body: [String: Any], as: T.Type = T.self) async throws -> T {
        try await request("PATCH", path, body: body, timeout: 20)
    }

    func put<T: Decodable>(_ path: String, _ body: [String: Any], as: T.Type = T.self,
                           timeout: TimeInterval = 20) async throws -> T {
        try await request("PUT", path, body: body, timeout: timeout)
    }

    func delete<T: Decodable>(_ path: String, as: T.Type = T.self) async throws -> T {
        try await request("DELETE", path, body: nil, timeout: 20)
    }

    /// Raw bytes of a GET (for --selftest and sample capture).
    func raw(_ path: String, timeout: TimeInterval = 20) async throws -> Data {
        let (data, _) = try await perform(makeRequest("GET", path, body: nil, timeout: timeout))
        return data
    }

    func request<T: Decodable>(_ method: String, _ path: String, body: [String: Any]?, timeout: TimeInterval) async throws -> T {
        let (data, _) = try await perform(makeRequest(method, path, body: body, timeout: timeout))
        do {
            return try API.decoder.decode(T.self, from: data)
        } catch {
            throw APIError(status: 500, message: "Couldn't read the reply from \(path): \(API.describe(error))")
        }
    }

    private func makeRequest(_ method: String, _ path: String, body: [String: Any]?, timeout: TimeInterval) -> URLRequest {
        var req = URLRequest(url: URL(string: path, relativeTo: baseURL)!)
        req.httpMethod = method
        req.timeoutInterval = timeout
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        if method != "GET" {
            req.setValue("1", forHTTPHeaderField: "X-Jarvis")
        }
        if let body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        } else if method == "POST" {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = Data("{}".utf8)
        }
        return req
    }

    private func perform(_ req: URLRequest) async throws -> (Data, HTTPURLResponse) {
        let data: Data, resp: URLResponse
        do {
            (data, resp) = try await session.data(for: req)
        } catch let e as URLError where e.code == .cancelled {
            throw APIError.cancelled
        } catch is CancellationError {
            throw APIError.cancelled
        } catch let e as URLError where e.code == .timedOut {
            throw APIError(status: 0, message: "Jarvis didn't answer in time")
        } catch {
            throw APIError(status: 0, message: "Can't reach Jarvis's engine (\(error.localizedDescription))")
        }
        guard let http = resp as? HTTPURLResponse else { throw APIError(status: 0, message: "No reply") }
        if !(200..<300).contains(http.statusCode) {
            let msg = (try? API.decoder.decode(ErrorBody.self, from: data))?.error
                ?? HTTPURLResponse.localizedString(forStatusCode: http.statusCode).capitalized
            throw APIError(status: http.statusCode, message: msg)
        }
        return (data, http)
    }

    static func describe(_ error: Error) -> String {
        if let e = error as? DecodingError {
            switch e {
            case .keyNotFound(let k, let ctx): return "missing \(k.stringValue) at \(path(ctx))"
            case .typeMismatch(let t, let ctx): return "expected \(t) at \(path(ctx))"
            case .valueNotFound(let t, let ctx): return "null \(t) at \(path(ctx))"
            case .dataCorrupted(let ctx): return "bad data at \(path(ctx)): \(ctx.debugDescription)"
            @unknown default: return "\(e)"
            }
        }
        return error.localizedDescription
    }

    private static func path(_ ctx: DecodingError.Context) -> String {
        ctx.codingPath.map { $0.intValue.map(String.init) ?? $0.stringValue }.joined(separator: ".")
    }

    static func decode<T: Decodable>(_ type: T.Type, from data: Data) throws -> T {
        try decoder.decode(type, from: data)
    }
}

/// Decodes any reply, for endpoints whose body we don't need.
struct Ignored: Decodable {
    init(from decoder: Decoder) throws {}
}
