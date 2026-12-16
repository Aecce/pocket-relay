import XCTest

final class SecureTaskDemoTests: XCTestCase {
    func testPinnedPairingAndResume() throws {
        try XCTSkipIf(TaskDemoFixture.fingerprint.isEmpty, "Requires the disposable localhost demo fixture.")
        let wrongPin = String(repeating: "0", count: 64)
        let rejected = launch(pin: wrongPin, reset: true)
        rejected.buttons["demo.pair"].tap()
        // Wait for an element with the exact rejection label. Hosted simulators can
        // stall on the first accessibility snapshot even after TLS has rejected the pin.
        let rejection = rejected.staticTexts
            .matching(identifier: "demo.status")
            .matching(NSPredicate(format: "label == %@", "证书指纹不匹配，连接已拒绝。请在 Windows 上核对桥接显示的指纹"))
            .firstMatch
        XCTAssertTrue(rejection.waitForExistence(timeout: 45), "Wrong certificate pin did not show rejection")
        XCTAssertTrue(rejected.buttons["demo.pair"].exists)
        XCTAssertFalse(rejected.buttons["demo.start"].exists)
        rejected.terminate()

        let app = launch(pin: TaskDemoFixture.fingerprint)
        XCTAssertFalse(app.buttons["demo.codex.list"].exists)
        app.buttons["demo.pair"].tap()
        waitForText(app, "已配对")
        app.buttons["demo.bridge.check"].tap()
        let checked = app.staticTexts.matching(identifier: "demo.bridge.result")
            .matching(NSPredicate(format: "label == %@", "桥接可达，证书和配对均已通过验证"))
            .firstMatch
        XCTAssertTrue(checked.waitForExistence(timeout: 12))
        XCTAssertFalse(app.staticTexts["demo.task.id"].exists, "Connection check must not create a task")
        let codexList = app.buttons["demo.codex.list"]
        let codexClose = app.buttons["demo.codex.close"]
        codexList.tap()
        waitForText(app, "桥接未开启 Codex 只读列表", element: "demo.codex.message")
        codexList.tap()
        waitForText(app, "指定工作区没有 Codex 会话", element: "demo.codex.message")
        codexList.tap()
        XCTAssertTrue(app.staticTexts["demo.codex.id.codex_fixture_a"].waitForExistence(timeout: 15))
        XCTAssertTrue(app.staticTexts["demo.codex.id.codex_fixture_b"].exists)
        XCTAssertFalse(app.staticTexts["demo.sessions.heading"].exists)
        codexList.tap()
        waitForText(app, "未能读取指定工作区的 Codex 会话", element: "demo.codex.message")
        XCTAssertFalse(app.staticTexts["demo.codex.id.codex_fixture_a"].exists)
        XCTAssertFalse(app.staticTexts["demo.task.id"].exists)
        codexClose.tap()
        app.buttons["demo.sessions.open"].tap()
        XCTAssertTrue(app.staticTexts["demo.sessions.heading"].waitForExistence(timeout: 20))
        XCTAssertTrue(app.staticTexts["demo.sessions.empty"].exists)
        XCTAssertFalse(app.staticTexts["demo.sessions.error"].exists)
        app.buttons["demo.sessions.close"].tap()
        app.buttons["demo.sessions.open"].tap()
        let knownExample = app.buttons["demo.sessions.row.fixture-session-001"]
        let unknownExample = app.buttons["demo.sessions.row.550e8400-e29b-41d4-a716-446655440000"]
        XCTAssertTrue(knownExample.waitForExistence(timeout: 20))
        XCTAssertTrue(unknownExample.exists)
        XCTAssertFalse(app.staticTexts["demo.sessions.empty"].exists)
        knownExample.tap()
        waitForText(app, "内置样本校验", element: "demo.sessions.detail.title")
        XCTAssertEqual(app.staticTexts["demo.sessions.detail.id"].label, "编号：fixture-session-001")
        XCTAssertFalse(app.staticTexts["demo.task.id"].exists)
        app.buttons["demo.sessions.detail.close"].tap()
        XCTAssertFalse(app.staticTexts["demo.sessions.detail.heading"].exists)
        unknownExample.tap()
        waitForText(app, "没有该会话示例的详情", element: "demo.sessions.detail.message")
        XCTAssertFalse(app.staticTexts["demo.sessions.detail.heading"].exists)
        app.buttons["demo.sessions.close"].tap()
        XCTAssertFalse(app.staticTexts["demo.sessions.heading"].exists)
        app.buttons["demo.sessions.open"].tap()
        XCTAssertTrue(app.staticTexts["demo.sessions.error"].waitForExistence(timeout: 20))
        XCTAssertFalse(app.staticTexts["demo.sessions.empty"].exists)
        selectTarget(app, "Linux（模拟 SSH）")
        XCTAssertFalse(app.buttons["demo.checksum"].exists)
        app.buttons["demo.start"].tap()
        let pause = app.buttons["demo.pause"]
        XCTAssertTrue(pause.waitForExistence(timeout: 12))
        pause.tap()
        XCTAssertEqual(pause.label, "恢复并补看进度")
        pause.tap()
        XCTAssertTrue(app.staticTexts["demo.event.1"].waitForExistence(timeout: 15))
        waitForText(app, "连接中断，正在重试…", timeout: 20)
        XCTAssertFalse(app.staticTexts["demo.event.2"].exists)
        XCTAssertFalse(app.staticTexts["demo.event.3"].exists)
        let taskLabel = app.staticTexts["demo.task.id"]
        XCTAssertTrue(taskLabel.exists)
        let originalTask = taskLabel.label
        XCTAssertTrue(originalTask.contains("任务编号："))
        app.terminate()

        let reopened = launch(pin: TaskDemoFixture.fingerprint)
        XCTAssertFalse(reopened.buttons["demo.pair"].exists)
        XCTAssertTrue(reopened.staticTexts["demo.task.id"].waitForExistence(timeout: 8))
        XCTAssertEqual(reopened.staticTexts["demo.task.id"].label, originalTask)
        waitForText(reopened, "桥接未确认任务目标，未读取进度。请核对桥接版本", timeout: 18)
        for seq in 1...3 {
            XCTAssertFalse(reopened.staticTexts["demo.event.\(seq)"].exists)
        }
        let retry = reopened.buttons["demo.receipt.retry"]
        XCTAssertTrue(retry.waitForExistence(timeout: 12))
        XCTAssertFalse(reopened.buttons["demo.pause"].exists)
        XCTAssertFalse(reopened.buttons["demo.start"].exists)
        XCTAssertEqual(reopened.staticTexts["demo.task.id"].label, originalTask)
        retry.tap()
        waitForText(reopened, "模拟任务已完成", timeout: 18)
        XCTAssertFalse(retry.exists)
        XCTAssertEqual(reopened.staticTexts["demo.task.id"].label, originalTask)
        for seq in 1...3 {
            XCTAssertEqual(reopened.staticTexts.matching(identifier: "demo.event.\(seq)").count, 1)
        }
        reopened.buttons["demo.advance"].tap()
        XCTAssertFalse(reopened.buttons["demo.checksum"].exists, "Restoring the task must retain its Linux target")
        selectTarget(reopened, "Windows")
        reopened.buttons["demo.checksum"].tap()
        waitForText(reopened, "样本校验已完成", timeout: 15)
        let result = reopened.staticTexts["demo.checksum.result"]
        XCTAssertTrue(result.label.contains("14a110b04c7ba713ad23312093c2a5341ade5a256ac23cd5fa2549d8de6a9de2"))
        let copy = reopened.buttons["demo.checksum.copy"]
        XCTAssertTrue(copy.waitForExistence(timeout: 12))
        XCTAssertEqual(copy.label, "复制 SHA-256")
        copy.tap()
        let copied = reopened.buttons.matching(identifier: "demo.checksum.copy")
            .matching(NSPredicate(format: "label == %@", "已复制 SHA-256")).firstMatch
        XCTAssertTrue(copied.waitForExistence(timeout: 15))
        reopened.buttons["demo.advance"].tap()
        XCTAssertFalse(copy.exists)
        XCTAssertFalse(reopened.buttons["demo.cancel"].exists)
        reopened.buttons["demo.start"].tap()
        let cancel = reopened.buttons["demo.cancel"]
        XCTAssertTrue(cancel.waitForExistence(timeout: 15))
        let cancelledTask = reopened.staticTexts["demo.task.id"].label
        XCTAssertNotEqual(cancelledTask, originalTask)
        cancel.tap()
        let alert = reopened.alerts.firstMatch
        XCTAssertTrue(alert.buttons["返回"].waitForExistence(timeout: 10))
        alert.buttons["返回"].tap()
        waitForText(reopened, "任务已接收")
        cancel.tap()
        alert.buttons["确认取消"].tap()
        waitForText(reopened, "模拟任务已取消", timeout: 20)
        XCTAssertEqual(reopened.staticTexts["demo.task.id"].label, cancelledTask)
        XCTAssertFalse(cancel.exists)
        reopened.terminate()

        let afterCancel = launch(pin: TaskDemoFixture.fingerprint)
        waitForText(afterCancel, "模拟任务已取消", timeout: 20)
        XCTAssertEqual(afterCancel.staticTexts["demo.task.id"].label, cancelledTask)
        XCTAssertEqual(afterCancel.staticTexts.matching(identifier: "demo.event.2").count, 1)
        XCTAssertFalse(afterCancel.buttons["demo.cancel"].exists)

        afterCancel.buttons["demo.advance"].tap()
        afterCancel.buttons["demo.start"].tap()
        waitForText(afterCancel, "桥接回执已满，未启动新任务；已有回执仍可读取")
        XCTAssertFalse(afterCancel.staticTexts["demo.task.id"].exists)
        XCTAssertFalse(afterCancel.buttons["demo.pause"].exists)
        afterCancel.terminate()

        let afterRejection = launch(pin: TaskDemoFixture.fingerprint)
        waitForText(afterRejection, "已配对")
        XCTAssertFalse(afterRejection.staticTexts["demo.task.id"].exists)
        XCTAssertFalse(afterRejection.buttons["demo.receipt.retry"].exists)

        selectTarget(afterRejection, "Linux（模拟 SSH）")
        afterRejection.buttons["demo.history.open"].tap()
        let originalID = String(originalTask.dropFirst("任务编号：".count))
        let originalHistoryIdentifier = "demo.history.row.\(originalID)"
        let historyRow = afterRejection.buttons[originalHistoryIdentifier]
        XCTAssertTrue(historyRow.waitForExistence(timeout: 15))
        XCTAssertEqual(afterRejection.staticTexts["demo.history.target"].label, "Linux（模拟 SSH）")
        historyRow.tap()
        let historyComplete = afterRejection.staticTexts["demo.history.event.3"]
        XCTAssertTrue(historyComplete.waitForExistence(timeout: 15))
        XCTAssertEqual(historyComplete.label, "模拟任务已完成")
        XCTAssertEqual(afterRejection.staticTexts["demo.history.id"].label, originalTask)
        XCTAssertFalse(afterRejection.buttons["demo.cancel"].isHittable)
        XCTAssertFalse(afterRejection.buttons["demo.start"].isHittable)
        let windowsHistory = afterRejection.buttons["demo.history.target.windows"]
        let linuxHistory = afterRejection.buttons["demo.history.target.linux"]
        XCTAssertTrue(windowsHistory.waitForExistence(timeout: 12))
        XCTAssertFalse(linuxHistory.isEnabled)
        windowsHistory.tap()
        waitForText(afterRejection, "Windows", element: "demo.history.target")
        XCTAssertFalse(windowsHistory.isEnabled)
        XCTAssertTrue(linuxHistory.isEnabled)
        let anyReceipt = afterRejection.buttons.matching(
            NSPredicate(format: "identifier BEGINSWITH %@", "demo.history.row.")
        ).firstMatch
        XCTAssertTrue(anyReceipt.waitForExistence(timeout: 15))
        XCTAssertNotEqual(anyReceipt.identifier, originalHistoryIdentifier)
        XCTAssertFalse(historyRow.exists, "Windows history must not show the Linux receipt")
        XCTAssertFalse(historyComplete.exists, "Switching target must clear the prior detail")
        XCTAssertFalse(afterRejection.staticTexts["demo.history.id"].exists)
        let closeHistory = afterRejection.buttons["demo.history.close"]
        let openHistory = afterRejection.buttons["demo.history.open"]
        closeHistory.tap()
        // Existence alone does not mean the dismissed sheet no longer intercepts taps.
        let dismissed = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"),
                                                  object: closeHistory)
        guard XCTWaiter.wait(for: [dismissed], timeout: 15) == .completed else {
            return XCTFail("History sheet did not dismiss")
        }
        let canReopen = XCTNSPredicateExpectation(predicate: NSPredicate(format: "hittable == true"),
                                                   object: openHistory)
        guard XCTWaiter.wait(for: [canReopen], timeout: 15) == .completed else {
            return XCTFail("History button is not tappable after dismissal")
        }
        XCTAssertFalse(afterRejection.staticTexts["demo.task.id"].exists)
        XCTAssertFalse(afterRejection.buttons["demo.checksum"].exists,
                       "Browsing another target must not change the main task target")
        openHistory.tap()
        waitForText(afterRejection, "Linux（模拟 SSH）", element: "demo.history.target")
        XCTAssertTrue(historyRow.waitForExistence(timeout: 15))
        let finalHistoryClose = afterRejection.buttons["demo.history.close"]
        finalHistoryClose.tap()
        let historyGone = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"),
                                                     object: finalHistoryClose)
        guard XCTWaiter.wait(for: [historyGone], timeout: 15) == .completed else {
            return XCTFail("History sheet did not dismiss before the example dispatch test")
        }

        let list = afterRejection.buttons["demo.sessions.open"]
        for _ in 0..<3 where !list.isHittable { afterRejection.scrollViews.firstMatch.swipeDown() }
        XCTAssertTrue(list.isHittable)
        list.tap()
        let example = afterRejection.buttons["demo.sessions.row.fixture-session-002"]
        XCTAssertTrue(example.waitForExistence(timeout: 15))
        example.tap()
        waitForText(afterRejection, "模拟任务进度", element: "demo.sessions.detail.title")
        let request = afterRejection.staticTexts["demo.example.request.id"]
        XCTAssertFalse(request.exists, "Selecting an example must not start it")
        let dispatch = afterRejection.buttons["demo.example.dispatch"]
        XCTAssertTrue(dispatch.waitForExistence(timeout: 12))
        dispatch.tap()
        let confirm = afterRejection.buttons["确认提交内置模拟任务"]
        XCTAssertTrue(confirm.waitForExistence(timeout: 12))
        XCTAssertFalse(request.exists, "Opening confirmation must not start the task")
        confirm.tap()
        waitForText(afterRejection, "模拟任务待确认，未重发", timeout: 20,
                    element: "demo.example.receipt.status")
        XCTAssertTrue(request.exists)
        let savedRequest = request.label
        XCTAssertTrue(savedRequest.hasPrefix("模拟提交编号："))
        let submittedID = String(savedRequest.dropFirst("模拟提交编号：".count))
        XCTAssertEqual(UUID(uuidString: submittedID)?.uuidString.lowercased(), submittedID)
        XCTAssertFalse(afterRejection.staticTexts["demo.example.output"].exists)
        afterRejection.terminate()

        let acknowledgedExample = launch(pin: TaskDemoFixture.fingerprint)
        waitForText(acknowledgedExample, "模拟任务已接收", timeout: 20,
                    element: "demo.example.receipt.status")
        XCTAssertEqual(acknowledgedExample.staticTexts["demo.example.request.id"].label, savedRequest)
        XCTAssertFalse(acknowledgedExample.staticTexts["demo.example.output"].exists)
        acknowledgedExample.terminate()

        #if POCKET_RELAY_DELAY_PREVIEW
        let restoredWithoutPreview = launch(pin: TaskDemoFixture.fingerprint)
        waitForText(restoredWithoutPreview, "内置模拟任务已完成，暂无可显示回复", timeout: 20,
                    element: "demo.example.receipt.status")
        XCTAssertEqual(restoredWithoutPreview.staticTexts["demo.example.request.id"].label, savedRequest)
        XCTAssertFalse(restoredWithoutPreview.staticTexts["demo.example.output"].exists)
        XCTAssertFalse(restoredWithoutPreview.buttons["demo.example.dispatch"].exists)
        restoredWithoutPreview.terminate()
        #endif

        let recoveredExample = launch(pin: TaskDemoFixture.fingerprint)
        waitForText(recoveredExample, "内置模拟任务已完成", timeout: 20,
                    element: "demo.example.receipt.status")
        #if POCKET_RELAY_FRESH_REPLY
        let expectedReply = TaskDemoFixture.expectedReply
        XCTAssertNotNil(expectedReply.range(of: #"^POCKET_RELAY_FIXTURE_REPLY_[0-9a-f]{32}$"#,
                                            options: .regularExpression))
        #else
        let expectedReply = "Pocket Relay simulated task completed. No Codex request was sent."
        #endif
        waitForText(recoveredExample, expectedReply, timeout: 20, element: "demo.example.output")
        XCTAssertEqual(recoveredExample.staticTexts["demo.example.request.id"].label, savedRequest)
        XCTAssertFalse(recoveredExample.buttons["demo.example.followup.send"].exists)
        XCTAssertTrue(recoveredExample.buttons["demo.example.receipt.read"].exists)
        XCTAssertFalse(recoveredExample.buttons["demo.example.dispatch"].exists)
    }

    func testTwoTurnExampleRecoversBothReplies() throws {
        let marker = "TWO_TURN:"
        let fixture = TaskDemoFixture.expectedReply
        try XCTSkipUnless(fixture.hasPrefix(marker), "Requires the dedicated two-turn localhost fixture.")
        let expectedFirst = String(fixture.dropFirst(marker.count))
        XCTAssertTrue(expectedFirst.hasPrefix("POCKET_RELAY_FIXTURE_REPLY_"))
        let expectedSecond = "POCKET_RELAY_FOLLOWUP:" + expectedFirst
        let app = launch(pin: TaskDemoFixture.fingerprint, reset: true, port: "48084", twoTurns: true)
        app.buttons["demo.pair"].tap()
        waitForText(app, "已配对")
        let list = app.buttons["demo.sessions.open"]
        for _ in 0..<3 where !list.isHittable { app.scrollViews.firstMatch.swipeDown() }
        guard list.isHittable else { return XCTFail("Synthetic session list is not tappable") }
        list.tap()
        XCTAssertTrue(app.buttons["demo.sessions.row.fixture-session-001"].waitForExistence(timeout: 15))
        let row = app.buttons["demo.sessions.row.fixture-session-002"]
        guard row.waitForExistence(timeout: 15), row.isHittable else {
            return XCTFail("Two-turn example is not tappable")
        }
        row.tap()
        let dispatch = app.buttons["demo.example.dispatch"]
        guard dispatch.waitForExistence(timeout: 12), dispatch.isHittable else {
            return XCTFail("First send is not tappable")
        }
        dispatch.tap()
        app.buttons["确认提交内置模拟任务"].tap()

        waitForText(app, expectedFirst, timeout: 20, element: "demo.example.output")
        let parent = app.staticTexts["demo.example.request.id"].label
        let sendFollowup = app.buttons["demo.example.followup.send"]
        guard sendFollowup.waitForExistence(timeout: 12) else {
            return XCTFail("No follow-up button after the first reply")
        }
        for _ in 0..<3 where !sendFollowup.isHittable { app.scrollViews.firstMatch.swipeUp() }
        guard sendFollowup.isHittable else { return XCTFail("Follow-up button is not tappable") }
        sendFollowup.tap()
        waitForText(app, expectedSecond, timeout: 20, element: "demo.example.followup.output")
        let child = app.staticTexts["demo.example.followup.id"].label
        let parentPrefix = "模拟提交编号："
        let childPrefix = "模拟追问编号："
        XCTAssertTrue(parent.hasPrefix(parentPrefix))
        XCTAssertTrue(child.hasPrefix(childPrefix))
        let parentID = String(parent.dropFirst(parentPrefix.count))
        let childID = String(child.dropFirst(childPrefix.count))
        XCTAssertNotNil(UUID(uuidString: parentID))
        XCTAssertNotNil(UUID(uuidString: childID))
        XCTAssertNotEqual(parentID, childID)
        XCTAssertEqual(app.staticTexts["demo.example.output"].label, expectedFirst)
        app.terminate()

        let reopened = launch(pin: TaskDemoFixture.fingerprint, port: "48084", twoTurns: true)
        waitForText(reopened, expectedFirst, timeout: 20, element: "demo.example.output")
        waitForText(reopened, expectedSecond, timeout: 20, element: "demo.example.followup.output")
        XCTAssertEqual(reopened.staticTexts["demo.example.request.id"].label, parent)
        XCTAssertEqual(reopened.staticTexts["demo.example.followup.id"].label, child)
        XCTAssertFalse(reopened.buttons["demo.example.followup.send"].exists)
        XCTAssertTrue(reopened.buttons["demo.example.followup.read"].exists)
    }

    func testPairedAddressMigrationPreservesOriginalTask() throws {
        let fields = TaskDemoFixture.expectedReply.split(separator: ":", omittingEmptySubsequences: false)
        try XCTSkipUnless(fields.first == "ADDRESS", "Requires the dedicated loopback address fixture.")
        guard fields.count == 6, !TaskDemoFixture.fingerprint.isEmpty, !TaskDemoFixture.code.isEmpty,
              fields[5].range(of: "^[0-9a-f]{32}$", options: .regularExpression) != nil else {
            return XCTFail("Invalid disposable address fixture")
        }
        let ports = Array(fields[1...4]).compactMap { UInt16($0) }
        guard ports.count == 4, Set(ports).count == 4, ports.allSatisfy({ $0 > 0 }) else {
            return XCTFail("Expected four distinct local ports")
        }
        let original = String(ports[0])
        let moved = String(ports[1])
        let different = String(ports[2])
        let stale = String(ports[3])
        let tmp = FileManager.default.temporaryDirectory
        let marker = tmp.appendingPathComponent("pocket-relay-address-\(fields[5]).close")
        let closed = marker.deletingPathExtension().appendingPathExtension("closed")
        let verified = marker.deletingPathExtension().appendingPathExtension("verified")
        defer {
            for url in [marker, closed] { try? FileManager.default.removeItem(at: url) }
        }

        func changePort(_ app: XCUIApplication, to new: String) -> Bool {
            let open = app.buttons["demo.address.open"]
            for _ in 0..<5 where !open.isHittable { app.scrollViews.firstMatch.swipeUp() }
            guard open.isHittable else {
                XCTFail("Paired address editor is not reachable")
                return false
            }
            open.tap()
            let port = app.textFields["demo.address.port"]
            for _ in 0..<3 where !port.isHittable { app.scrollViews.firstMatch.swipeUp() }
            guard port.isHittable, let current = port.value as? String, current == original else {
                XCTFail("Editor did not begin with saved original port")
                return false
            }
            port.tap()
            port.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: current.count) + new)
            let apply = app.buttons["demo.address.apply"]
            for _ in 0..<4 where !apply.isHittable { app.scrollViews.firstMatch.swipeUp() }
            guard apply.isHittable else {
                XCTFail("Save control is not reachable")
                return false
            }
            apply.tap()
            return true
        }

        guard let first = launchAddressFixture(port: original, reset: true) else { return }
        first.buttons["demo.pair"].tap()
        waitForText(first, "已配对")
        first.buttons["demo.start"].tap()
        waitForText(first, "模拟任务已完成", timeout: 25)
        let label = first.staticTexts["demo.task.id"].label
        let prefix = "任务编号："
        let id = String(label.dropFirst(prefix.count))
        guard label.hasPrefix(prefix), UUID(uuidString: id)?.uuidString.lowercased() == id,
              changePort(first, to: different) else { return XCTFail("Missing original recorded task") }
        waitForText(first, "新地址的证书指纹不同，仍保留原地址", timeout: 15,
                    element: "demo.address.status")
        first.terminate()

        guard let afterRejection = launchAddressFixture(port: original) else { return }
        waitForText(afterRejection, "模拟任务已完成", timeout: 25)
        XCTAssertEqual(afterRejection.staticTexts["demo.task.id"].label, label)
        XCTAssertFalse(afterRejection.buttons["demo.pair"].exists)
        guard changePort(afterRejection, to: stale) else { return }
        waitForText(afterRejection, "新地址可连接，但找不到原任务回执，仍保留原地址，未重发",
                    timeout: 15, element: "demo.address.status")
        afterRejection.terminate()

        guard let afterStale = launchAddressFixture(port: original) else { return }
        waitForText(afterStale, "模拟任务已完成", timeout: 25)
        XCTAssertEqual(afterStale.staticTexts["demo.task.id"].label, label)
        XCTAssertFalse(afterStale.buttons["demo.pair"].exists)
        XCTAssertFalse(afterStale.buttons["demo.start"].exists)
        guard changePort(afterStale, to: moved) else { return }
        waitForText(afterStale, "已更新桥接地址，配对和任务编号未变", timeout: 15,
                    element: "demo.address.status")
        afterStale.terminate()

        // XCTest starts again with the now-dead fallback port in launch config.
        // Only the saved new endpoint can retrieve the receipt after restart.
        try id.write(to: marker, atomically: true, encoding: .ascii)
        let closedOriginal = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
            (try? String(contentsOf: closed, encoding: .ascii)) == id
        }, object: nil)
        guard XCTWaiter.wait(for: [closedOriginal], timeout: 20) == .completed else {
            return XCTFail("Runner did not close the original listener")
        }
        guard let reopened = launchAddressFixture(port: original) else { return }
        waitForText(reopened, "模拟任务已完成", timeout: 25)
        XCTAssertEqual(reopened.staticTexts["demo.task.id"].label, label)
        XCTAssertFalse(reopened.buttons["demo.pair"].exists)
        XCTAssertFalse(reopened.buttons["demo.start"].exists)
        try id.write(to: verified, atomically: true, encoding: .ascii)
    }

    func testSameProcessForegroundReadsOriginalFollowup() throws {
        let marker = "FOREGROUND:"
        let fixture = TaskDemoFixture.expectedReply
        try XCTSkipUnless(fixture.hasPrefix(marker), "Requires the dedicated foreground fixture.")
        let expectedFirst = String(fixture.dropFirst(marker.count))
        let prefix = "POCKET_RELAY_FIXTURE_REPLY_"
        guard expectedFirst.hasPrefix(prefix) else { return XCTFail("Invalid synthetic reply") }
        let nonce = String(expectedFirst.dropFirst(prefix.count))
        guard nonce.range(of: "^[0-9a-f]{32}$", options: .regularExpression) != nil else {
            return XCTFail("Invalid rendezvous nonce")
        }
        let app = launch(pin: TaskDemoFixture.fingerprint, reset: true, port: "48084",
                         twoTurns: true, foregroundFixture: true)
        app.buttons["demo.pair"].tap()
        waitForText(app, "已配对")
        let process = app.staticTexts["demo.fixture.process"]
        guard process.waitForExistence(timeout: 12) else { return XCTFail("Process marker absent") }
        let processID = process.label
        XCTAssertNotNil(UUID(uuidString: processID))
        let list = app.buttons["demo.sessions.open"]
        for _ in 0..<3 where !list.isHittable { app.scrollViews.firstMatch.swipeDown() }
        guard list.isHittable else { return XCTFail("Session list not tappable") }
        list.tap()
        let row = app.buttons["demo.sessions.row.fixture-session-002"]
        guard row.waitForExistence(timeout: 15), row.isHittable else {
            return XCTFail("Two-turn example not tappable")
        }
        row.tap()
        let dispatch = app.buttons["demo.example.dispatch"]
        guard dispatch.waitForExistence(timeout: 12), dispatch.isHittable else {
            return XCTFail("First send not tappable")
        }
        dispatch.tap()
        app.buttons["确认提交内置模拟任务"].tap()
        waitForText(app, expectedFirst, timeout: 20, element: "demo.example.output")
        let send = app.buttons["demo.example.followup.send"]
        guard send.waitForExistence(timeout: 12) else { return XCTFail("Follow-up missing") }
        for _ in 0..<3 where !send.isHittable { app.scrollViews.firstMatch.swipeUp() }
        guard send.isHittable else { return XCTFail("Follow-up not tappable") }
        send.tap()
        waitForText(app, "尚未读到追问回复，未重发", timeout: 20, element: "demo.example.followup.status")
        XCTAssertFalse(app.staticTexts["demo.example.followup.output"].exists)

        let childLabel = app.staticTexts["demo.example.followup.id"].label
        let childPrefix = "模拟追问编号："
        let child = String(childLabel.dropFirst(childPrefix.count))
        guard childLabel.hasPrefix(childPrefix), UUID(uuidString: child)?.uuidString.lowercased() == child else {
            return XCTFail("Missing canonical child ID")
        }
        let temp = FileManager.default.temporaryDirectory
        let stem = "pocket-relay-foreground-\(nonce)"
        let background = temp.appendingPathComponent(stem + ".background")
        let ready = temp.appendingPathComponent(stem + ".ready")
        let second = temp.appendingPathComponent(stem + ".second")
        defer {
            for file in [background, ready] { try? FileManager.default.removeItem(at: file) }
        }
        XCUIDevice.shared.press(.home)
        guard waitForBackground(app) else {
            return XCTFail("App did not enter the background")
        }
        try child.write(to: background, atomically: true, encoding: .ascii)
        let released = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
            (try? String(contentsOf: ready, encoding: .ascii)) == child
        }, object: nil)
        guard XCTWaiter.wait(for: [released], timeout: 15) == .completed,
              app.state == .runningBackground || app.state == .runningBackgroundSuspended else {
            return XCTFail("Fixture did not release while the same app was still backgrounded")
        }
        app.activate()
        waitForText(app, "POCKET_RELAY_FOLLOWUP:" + expectedFirst, timeout: 20,
                    element: "demo.example.followup.output")
        XCTAssertEqual(app.staticTexts["demo.example.followup.id"].label, childLabel)
        XCTAssertEqual(app.staticTexts["demo.example.output"].label, expectedFirst)
        XCTAssertEqual(process.label, processID, "Activation relaunched the app")
        XCTAssertTrue(app.buttons["demo.example.followup.read"].exists)
        XCTAssertFalse(app.buttons["demo.example.followup.send"].exists)

        XCUIDevice.shared.press(.home)
        guard waitForBackground(app) else {
            return XCTFail("Second return did not start from background")
        }
        app.activate()
        XCTAssertEqual(process.label, processID)
        XCTAssertEqual(app.staticTexts["demo.example.followup.output"].label,
                       "POCKET_RELAY_FOLLOWUP:" + expectedFirst)
        // Left for the runner to check after Xcode completes.
        try child.write(to: second, atomically: true, encoding: .ascii)
    }

    #if POCKET_RELAY_ACK_GATE
    func testRecoversReplyCommittedWhileAppWasTerminated() throws {
        let app = launch(pin: TaskDemoFixture.fingerprint, reset: true, port: "48083")
        app.buttons["demo.pair"].tap()
        waitForText(app, "已配对")
        let list = app.buttons["demo.sessions.open"]
        let listHeading = app.staticTexts["demo.sessions.heading"]
        for _ in 0..<3 where !list.isHittable { app.scrollViews.firstMatch.swipeDown() }
        guard list.isHittable else { return XCTFail("Sample session list is not tappable after pairing") }
        list.tap()
        guard listHeading.waitForExistence(timeout: 12) else {
            return XCTFail("Sample session sheet did not open after pairing")
        }
        guard app.staticTexts["demo.sessions.empty"].waitForExistence(timeout: 10) else {
            return XCTFail("First fixture response did not contain the expected empty list")
        }
        let close = app.buttons["demo.sessions.close"]
        guard close.isHittable else { return XCTFail("Sample session sheet has no tappable close button") }
        close.tap()
        let dismissed = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"),
                                                   object: listHeading)
        guard XCTWaiter.wait(for: [dismissed], timeout: 10) == .completed else {
            return XCTFail("Sample session sheet did not dismiss")
        }
        let canReopen = XCTNSPredicateExpectation(predicate: NSPredicate(format: "hittable == true"),
                                                   object: list)
        guard XCTWaiter.wait(for: [canReopen], timeout: 15) == .completed else {
            return XCTFail("Sample session list did not become tappable")
        }
        list.tap()
        let row = app.buttons["demo.sessions.row.fixture-session-002"]
        guard row.waitForExistence(timeout: 20), row.isHittable else {
            return XCTFail("Fixed synthetic task row did not become tappable")
        }
        row.tap()
        let dispatch = app.buttons["demo.example.dispatch"]
        XCTAssertTrue(dispatch.waitForExistence(timeout: 12))
        dispatch.tap()
        app.buttons["确认提交内置模拟任务"].tap()
        let status = app.staticTexts["demo.example.receipt.status"]
        let pending = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "label == %@", "桥接已收到提交，尚未确认执行"), object: status)
        guard XCTWaiter.wait(for: [pending], timeout: 20) == .completed else {
            return XCTFail("The pending receipt was not displayed")
        }
        let request = app.staticTexts["demo.example.request.id"]
        let prefix = "模拟提交编号："
        guard request.exists, request.label.hasPrefix(prefix) else {
            return XCTFail("The pending receipt had no saved request ID")
        }
        let savedRequest = request.label
        let task = String(savedRequest.dropFirst(prefix.count))
        guard UUID(uuidString: task)?.uuidString.lowercased() == task else {
            return XCTFail("The saved request did not use a canonical task ID")
        }
        XCTAssertFalse(app.staticTexts["demo.example.output"].exists)
        app.terminate()
        guard app.wait(for: .notRunning, timeout: 8) else {
            return XCTFail("The app did not terminate before the provider was released")
        }

        let temp = FileManager.default.temporaryDirectory
        let stem = "pocket-relay-ack-\(TaskDemoFixture.ackGateNonce)"
        let terminated = temp.appendingPathComponent(stem + ".terminated")
        let committed = temp.appendingPathComponent(stem + ".committed")
        defer {
            try? FileManager.default.removeItem(at: terminated)
            try? FileManager.default.removeItem(at: committed)
        }
        try task.write(to: terminated, atomically: true, encoding: .ascii)
        let saved = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
            (try? String(contentsOf: committed, encoding: .ascii)) == task
        }, object: nil)
        guard XCTWaiter.wait(for: [saved], timeout: 20) == .completed else {
            return XCTFail("The bridge did not confirm commit while the app was terminated")
        }

        let reopened = launch(pin: TaskDemoFixture.fingerprint, port: "48083")
        XCTAssertFalse(reopened.buttons["demo.pair"].exists)
        waitForText(reopened, "内置模拟任务已完成", timeout: 20, element: "demo.example.receipt.status")
        waitForText(reopened, TaskDemoFixture.expectedReply, timeout: 20, element: "demo.example.output")
        XCTAssertEqual(reopened.staticTexts["demo.example.request.id"].label, savedRequest)
        XCTAssertFalse(reopened.buttons["demo.example.dispatch"].exists)

        // XCTest may scroll to an offscreen control when tapping it. Check without a gesture.
        let receipt = reopened.buttons["demo.example.receipt.read"]
        let ready = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "exists == true AND enabled == true AND hittable == true"),
            object: receipt)
        guard XCTWaiter.wait(for: [ready], timeout: 10) == .completed else {
            return XCTFail("The original receipt action must be reachable without scrolling")
        }
        let frame = receipt.frame
        let window = reopened.windows.firstMatch
        XCTAssertTrue(window.exists)
        XCTAssertGreaterThanOrEqual(frame.width, 44)
        XCTAssertGreaterThanOrEqual(frame.height, 44)
        XCTAssertTrue(window.frame.contains(frame))
        XCTAssertGreaterThan(frame.midY, window.frame.midY, "The action should be below the screen midpoint")
    }
    #endif

    func testPairingExplainsWhichInputNeedsCorrection() {
        let pin = String(repeating: "a", count: 64)
        let cases = [
            ("192.0.2.10", "48082", pin, "请输入 Windows 的局域网 IPv4 地址（例如 192.168.1.20）"),
            ("127.0.0.1", "0", pin, "请输入 1 到 65535 之间的端口（默认 48082）"),
            ("127.0.0.1", "48082", "bad", "请复制 Windows 桥接显示的 64 位 SHA-256 证书指纹")
        ]
        for (host, port, fingerprint, message) in cases {
            let app = launch(pin: fingerprint, reset: true, host: host, port: port)
            app.buttons["demo.pair"].tap()
            waitForText(app, message)
            XCTAssertTrue(app.buttons["demo.pair"].exists)
            XCTAssertFalse(app.buttons["demo.start"].exists)
            app.terminate()
        }
    }

    func testPairingDistinguishesRejectedCodeFromUnexpectedReply() throws {
        let code = TaskDemoFixture.code
        try XCTSkipIf(TaskDemoFixture.fingerprint.isEmpty || code.isEmpty,
                      "Requires the disposable localhost demo fixture.")
        let wrongCode = (code.first == "2" ? "3" : "2") + String(code.dropFirst())
        let unexpectedReplyCode = (code.first == "0" ? "1" : "0") + String(code.dropFirst())
        for (code, message) in [
            (wrongCode, "配对码错误、过期或已使用"),
            (unexpectedReplyCode, "桥接返回了意外的配对响应，请确认地址、端口和桥接版本")
        ] {
            let app = launch(pin: TaskDemoFixture.fingerprint, reset: true, code: code)
            app.buttons["demo.pair"].tap()
            waitForText(app, message)
            XCTAssertTrue(app.buttons["demo.pair"].exists)
            XCTAssertFalse(app.buttons["demo.start"].exists)
            app.terminate()
        }
    }

    func testPairingExplainsClosedBridgePort() throws {
        try XCTSkipIf(TaskDemoFixture.fingerprint.isEmpty, "Requires the disposable localhost demo fixture.")
        // The hosted runner has no service on privileged TCP port 1.
        let app = launch(pin: TaskDemoFixture.fingerprint, reset: true, port: "1")
        app.buttons["demo.pair"].tap()
        waitForText(app, "端口拒绝连接，请确认 Windows 桥接已启动且端口正确")
        XCTAssertTrue(app.buttons["demo.pair"].exists)
        XCTAssertFalse(app.buttons["demo.start"].exists)
    }

    func testPairingWaitsPastOldDeadlineThenReadsReply() throws {
        try XCTSkipIf(TaskDemoFixture.code.isEmpty, "Requires the disposable localhost demo fixture.")
        let invalid = String(TaskDemoFixture.code.dropLast()) + (TaskDemoFixture.code.last == "0" ? "1" : "0")
        let app = launch(pin: TaskDemoFixture.fingerprint, reset: true, code: invalid,
                         localAccessTest: "late-ready")
        app.buttons["demo.pair"].tap()
        waitForText(app, "配对码错误、过期或已使用", timeout: 25)
        XCTAssertFalse(app.buttons["demo.pair.cancel_wait"].exists)
        XCTAssertFalse(app.buttons["demo.start"].exists)
    }

    func testPairingPermissionWaitExpiresWithoutPairing() throws {
        try XCTSkipIf(TaskDemoFixture.code.isEmpty, "Requires the disposable localhost demo fixture.")
        let app = launch(pin: TaskDemoFixture.fingerprint, reset: true, localAccessTest: "timeout")
        app.buttons["demo.pair"].tap()
        waitForText(app, "局域网权限不可用，请在设置中允许 Pocket Relay 访问局域网后重试")
        XCTAssertFalse(app.buttons["demo.pair.cancel_wait"].exists)
        XCTAssertTrue(app.buttons["demo.pair"].exists)
    }

    func testPairingPermissionWaitCanBeCancelledBeforeSend() throws {
        try XCTSkipIf(TaskDemoFixture.code.isEmpty, "Requires the disposable localhost demo fixture.")
        let app = launch(pin: TaskDemoFixture.fingerprint, reset: true, localAccessTest: "stay")
        app.buttons["demo.pair"].tap()
        let cancel = app.buttons["demo.pair.cancel_wait"]
        XCTAssertTrue(cancel.waitForExistence(timeout: 12))
        cancel.tap()
        waitForText(app, "已取消等待，未发送配对请求")
        XCTAssertFalse(app.buttons["demo.start"].exists)
    }

    private func waitForBackground(_ app: XCUIApplication) -> Bool {
        let backgrounded = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
            app.state == .runningBackground || app.state == .runningBackgroundSuspended
        }, object: nil)
        return XCTWaiter.wait(for: [backgrounded], timeout: 8) == .completed
    }

    private func selectTarget(_ app: XCUIApplication, _ label: String) {
        let picker = app.buttons["demo.target"]
        XCTAssertTrue(picker.waitForExistence(timeout: 12))
        picker.tap()
        let option = app.buttons[label]
        XCTAssertTrue(option.waitForExistence(timeout: 8))
        option.tap()
    }

    private func launch(pin: String, reset: Bool = false, host: String = "127.0.0.1",
                        port: String = "48082", code: String = TaskDemoFixture.code,
                        localAccessTest: String = "", twoTurns: Bool = false,
                        foregroundFixture: Bool = false,
                        deferDemoNavigation: Bool = false) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["--secure-demo-test-loopback"] + (reset ? ["--secure-demo-test-reset"] : [])
            + (twoTurns ? ["--secure-demo-test-two-turns"] : [])
            + (foregroundFixture ? ["--secure-demo-test-foreground"] : [])
        app.launchEnvironment = [
            "POCKET_DEMO_HOST": host,
            "POCKET_DEMO_PORT": port,
            "POCKET_DEMO_FINGERPRINT": pin,
            "POCKET_DEMO_CODE": code,
            "POCKET_DEMO_LOCAL_ACCESS_TEST": localAccessTest
        ]
        app.launch()
        if !deferDemoNavigation { app.buttons["taskDemo.open"].tap() }
        return app
    }

    private func launchAddressFixture(port: String, reset: Bool = false) -> XCUIApplication? {
        let app = launch(pin: TaskDemoFixture.fingerprint, reset: reset, port: port,
                         deferDemoNavigation: true)
        let open = app.buttons["taskDemo.open"]
        let destination = app.staticTexts["demo.status"]
        guard open.waitForExistence(timeout: 10), open.isHittable else {
            XCTFail("Could not open encrypted task demo from the home screen")
            return nil
        }
        open.tap()
        if !destination.waitForExistence(timeout: 5), open.isHittable, !destination.exists {
            // Retry only a dropped navigation tap, never a pairing or task command.
            open.tap()
        }
        guard destination.waitForExistence(timeout: 8) else {
            XCTFail("Encrypted task demo did not open; no network assertion performed")
            return nil
        }
        return app
    }

    private func waitForText(_ app: XCUIApplication, _ expected: String, timeout: TimeInterval = 15,
                             element: String = "demo.status") {
        let status = app.staticTexts[element]
        let condition = XCTNSPredicateExpectation(predicate: NSPredicate(format: "label == %@", expected), object: status)
        XCTAssertEqual(XCTWaiter.wait(for: [condition], timeout: timeout), .completed, "Actual: \(status.label)")
    }
}
