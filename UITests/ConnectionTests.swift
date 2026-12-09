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

    func testSSHReportsUnavailableWithoutConfiguration() {
        let app = XCUIApplication()
        app.launchArguments = ["--lan-test-loopback"]
        app.launch()
        app.buttons["SSH Linux"].tap()
        app.buttons["connection.run"].tap()
        expectStatus(app, "Windows 尚无通过的 SSH Linux 自检")
    }

    func testSavedTargetSurvivesRestartAndCanBeDeleted() {
        let app = XCUIApplication()
        app.launchEnvironment["POCKET_RELAY_UI_TEST_STORE"] = UUID().uuidString
        // This test covers save/load/delete through the UI, not the simulator keyboard.
        app.launchArguments = ["--ui-test-prefill-saved-target"]
        app.launch()
        let host = app.textFields["connection.host"]
        XCTAssertEqual(host.value as? String, "192.168.50.42")
        XCTAssertEqual(app.textFields["targets.name"].value as? String, "Test PC")
        app.buttons["targets.save"].tap()
        XCTAssertEqual(app.staticTexts["targets.feedback"].label, "已保存")

        app.terminate()
        app.launchArguments = []
        app.launch()
        XCTAssertNotEqual(host.value as? String, "192.168.50.42", "Relaunch must not prefill the fixture")
        app.buttons["targets.menu"].tap()
        app.buttons["Test PC"].tap()
        XCTAssertEqual(host.value as? String, "192.168.50.42")
        app.buttons["targets.delete"].tap()
        XCTAssertEqual(app.staticTexts["targets.feedback"].label, "已删除")
        app.terminate()
        app.launch()
        XCTAssertTrue(app.buttons["targets.menu"].label.contains("0"))
    }

    private func expectStatus(_ app: XCUIApplication, _ expected: String) {
        let status = app.staticTexts["connection.status"]
        let condition = XCTNSPredicateExpectation(predicate: NSPredicate(format: "label == %@", expected), object: status)
        XCTAssertEqual(XCTWaiter.wait(for: [condition], timeout: 12), .completed)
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
