import XCTest

final class ConnectionTests: XCTestCase {
    func testMockSuccess() { check(arguments: ["--mock"], expected: "模拟连接通过") }
    func testMockFailure() { check(arguments: ["--mock-failure"], expected: "模拟连接失败") }

    func testTCPProbeReturnsReceipt() {
        check(arguments: ["--lan-test-loopback"], expected: "已收到 Windows 端测试回执")
    }

    func testLANRejectsMissingAddress() {
        check(arguments: [], expected: "请输入有效的局域网 IPv4 和端口")
    }

    private func check(arguments: [String], expected: String) {
        let app = XCUIApplication()
        app.launchArguments = arguments
        app.launch()
        let status = app.staticTexts["connection.status"]
        XCTAssertEqual(status.label, "尚未测试")
        app.buttons["connection.run"].tap()
        let predicate = NSPredicate(format: "label == %@", expected)
        let expectation = XCTNSPredicateExpectation(predicate: predicate, object: status)
        XCTAssertEqual(XCTWaiter.wait(for: [expectation], timeout: 12), .completed)
        let screenshot = XCTAttachment(screenshot: app.screenshot())
        screenshot.lifetime = .keepAlways
        add(screenshot)
    }
}
