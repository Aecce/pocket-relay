import XCTest

final class ConnectionTests: XCTestCase {
    func testMockSuccess() { check(arguments: [], expected: "模拟连接通过") }
    func testMockFailure() { check(arguments: ["--mock-failure"], expected: "模拟连接失败") }

    private func check(arguments: [String], expected: String) {
        let app = XCUIApplication()
        app.launchArguments = arguments
        app.launch()
        let status = app.staticTexts["connection.status"]
        XCTAssertEqual(status.label, "尚未测试")
        app.buttons["connection.run"].tap()
        let predicate = NSPredicate(format: "label == %@", expected)
        let expectation = XCTNSPredicateExpectation(predicate: predicate, object: status)
        XCTAssertEqual(XCTWaiter.wait(for: [expectation], timeout: 5), .completed)
        let screenshot = XCTAttachment(screenshot: app.screenshot())
        screenshot.lifetime = .keepAlways
        add(screenshot)
    }
}
