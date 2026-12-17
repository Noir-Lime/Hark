// webcheck.swift: load a page in an off-screen WebKit view and run a script inside it. Nothing appears on the screen:
// no window is ever made, and the process has no Dock icon and cannot come to the front.
//
//   /usr/bin/swift webcheck.swift ADDRESS STEPS.js [SECONDS]
//
// ADDRESS is loaded with a real browser engine (WebKit, as in Safari), so the page's content policy, its module scripts and its
// style sheets are treated exactly as a browser treats them. When the load has finished, the text of STEPS.js runs inside the
// page as the body of an async function: `await` works, `return` gives the result (anything JSON can hold), and two helpers are
// there:  await sleep(ms)   and   await until(test, ms = 5000)  (calls test() every 25 ms until it returns something truthy,
// which it then returns; throws when the time is up).
//
// One line of JSON is printed:
//   {"ok": true|false, "status": the page's HTTP status, "result": what the function returned, "error": "…" when not ok,
//    "problems": ["…"]}
// problems lists what a browser's console would show in red while the page loaded and the steps ran: uncaught errors, unhandled
// promise rejections, console.error calls, files that failed to load, and content-policy violations.
// Exit code: 0 when ok and no problems, 1 otherwise. SECONDS (default 30) is the limit for the whole run.
//
// Notes: the view is not in a window, so document.visibilityState is "hidden" and focus events do not happen by themselves
// (dispatch them from the steps when needed). To type into a field as a user would: set its value, then
// dispatchEvent(new Event("input", {bubbles: true})). Each run starts without cookies or stored data.
// Time: once the page has run for a moment, the engine lets the timers of a view that nobody sees fire only once a second,
// so sleep() and until() are good to the second, not to the millisecond (a step that must look at the page while a short
// request is under way cannot rely on them), and requestAnimationFrame never fires.
//
// Four switches in the environment:  WEBCHECK_PNG=/path/file.png  also saves a picture of the page as it is drawn at the end
// (for that the view sits in a window that is never put on the screen);  WEBCHECK_WIDTH=420  makes the view that many points
// wide (default 1000);  WEBCHECK_DARK=1  draws the dark look and  WEBCHECK_LIGHT=1  the light one — without either, the page
// is drawn in the look this Mac is set to, whichever that is.

import AppKit
import WebKit

let arguments = CommandLine.arguments
guard arguments.count >= 3, let address = URL(string: arguments[1]), let steps = try? String(contentsOfFile: arguments[2], encoding: .utf8) else {
    FileHandle.standardError.write("usage: swift webcheck.swift ADDRESS STEPS.js [SECONDS]\n".data(using: .utf8)!)
    exit(2)
}
let limit = arguments.count > 3 ? Double(arguments[3]) ?? 30 : 30

let watcher = """
(() => {
  const tell = text => window.webkit.messageHandlers.check.postMessage(String(text));
  addEventListener("error", event => {
    const from = event.target && event.target !== window ? (event.target.src || event.target.href || event.target.tagName) : "";
    tell(from ? "failed to load: " + from : "uncaught error: " + (event.message || "unknown"));
  }, true);
  addEventListener("unhandledrejection", event => tell("unhandled rejection: " + ((event.reason && event.reason.message) || event.reason)));
  document.addEventListener("securitypolicyviolation", event =>
    tell("content policy: " + event.violatedDirective + " blocked " + (event.blockedURI || "inline code") + (event.sourceFile ? " in " + event.sourceFile : "")));
  const error = console.error;
  console.error = (...parts) => { tell("console.error: " + parts.map(String).join(" ")); error.apply(console, parts); };
})();
"""

let helpers = """
const sleep = ms => new Promise(done => setTimeout(done, ms));
const until = async (test, ms = 5000) => {
  const end = Date.now() + ms;
  for (;;) {
    const got = await test();
    if (got) return got;
    if (Date.now() > end) throw new Error("until: nothing after " + ms + " ms");
    await sleep(25);
  }
};

"""

final class Check: NSObject, WKNavigationDelegate, WKScriptMessageHandler {
    let address: URL
    let steps: String
    let limit: Double
    var problems: [String] = []
    var status = 0
    var view: WKWebView!
    var window: NSWindow?

    init(address: URL, steps: String, limit: Double) {
        self.address = address
        self.steps = steps
        self.limit = limit
    }

    func start() {
        let setup = WKWebViewConfiguration()
        setup.websiteDataStore = .nonPersistent()
        setup.userContentController.add(self, name: "check")
        setup.userContentController.addUserScript(WKUserScript(source: watcher, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        view = WKWebView(frame: NSRect(x: 0, y: 0, width: 1000, height: 800), configuration: setup)
        view.navigationDelegate = self
        if ProcessInfo.processInfo.environment["WEBCHECK_DARK"] != nil { view.appearance = NSAppearance(named: .darkAqua) }
        if ProcessInfo.processInfo.environment["WEBCHECK_LIGHT"] != nil { view.appearance = NSAppearance(named: .aqua) }
        if let width = ProcessInfo.processInfo.environment["WEBCHECK_WIDTH"].flatMap(Double.init) { view.frame.size.width = width }
        if ProcessInfo.processInfo.environment["WEBCHECK_PNG"] != nil {   // drawing needs a window; this one is never put on the screen
            window = NSWindow(contentRect: view.frame, styleMask: .borderless, backing: .buffered, defer: false)
            window?.contentView = view
        }
        view.load(URLRequest(url: address, cachePolicy: .reloadIgnoringLocalAndRemoteCacheData))
        DispatchQueue.main.asyncAfter(deadline: .now() + limit) { self.finish(ok: false, result: nil, error: "not finished after \(Int(self.limit)) seconds") }
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        problems.append(String(describing: message.body))
    }

    func webView(_ view: WKWebView, decidePolicyFor response: WKNavigationResponse, decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        if response.isForMainFrame, let answer = response.response as? HTTPURLResponse { status = answer.statusCode }
        decisionHandler(.allow)
    }

    func webView(_ view: WKWebView, didFinish navigation: WKNavigation!) {
        view.callAsyncJavaScript(helpers + steps, arguments: [:], in: nil, in: .page) { outcome in
            switch outcome {
            case .success(let value): self.finish(ok: true, result: value, error: nil)
            case .failure(let problem):
                let details = (problem as NSError).userInfo["WKJavaScriptExceptionMessage"] as? String
                self.finish(ok: false, result: nil, error: "the steps failed: " + (details ?? problem.localizedDescription))
            }
        }
    }

    func webView(_ view: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        finish(ok: false, result: nil, error: "the page did not load: " + error.localizedDescription)
    }

    func webView(_ view: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        finish(ok: false, result: nil, error: "the page did not load: " + error.localizedDescription)
    }

    func webViewWebContentProcessDidTerminate(_ view: WKWebView) {
        finish(ok: false, result: nil, error: "the browser engine's process ended")
    }

    func finish(ok: Bool, result: Any?, error: String?) {
        // a moment for late messages (a policy violation is reported just after the code that caused it)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) {
            var report: [String: Any] = ["ok": ok, "status": self.status, "problems": self.problems]
            if let result, JSONSerialization.isValidJSONObject([result]) { report["result"] = result } else { report["result"] = NSNull() }
            if let error { report["error"] = error }
            let done = {
                let data = (try? JSONSerialization.data(withJSONObject: report, options: [.sortedKeys])) ?? Data("{\"ok\": false}".utf8)
                FileHandle.standardOutput.write(data + Data("\n".utf8))
                exit(ok && self.problems.isEmpty ? 0 : 1)
            }
            guard let picture = ProcessInfo.processInfo.environment["WEBCHECK_PNG"] else { return done() }
            let wanted = WKSnapshotConfiguration()                      // a picture of the page as drawn, for looking at the layout
            wanted.afterScreenUpdates = true
            self.view.takeSnapshot(with: wanted) { image, problem in
                if let image, let tiff = image.tiffRepresentation, let bitmap = NSBitmapImageRep(data: tiff),
                   let png = bitmap.representation(using: .png, properties: [:]) {
                    try? png.write(to: URL(fileURLWithPath: picture))
                    report["picture"] = "\(Int(image.size.width)) x \(Int(image.size.height))"
                } else {
                    report["picture"] = "none: " + (problem?.localizedDescription ?? "no image")
                }
                done()
            }
        }
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.prohibited)
let check = Check(address: address, steps: steps, limit: limit)
check.start()
app.run()
