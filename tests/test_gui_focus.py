from __future__ import annotations

import os
import sys
import types
import unittest
from unittest.mock import patch

from beam import gui


class FakeShown:
    def wait(self, timeout: float) -> bool:
        self.timeout = timeout
        return True


class FakeWindowEvents:
    def __init__(self) -> None:
        self.shown = FakeShown()


class FakePywebviewWindow:
    def __init__(self, native: object) -> None:
        self.native = native
        self.events = FakeWindowEvents()


class FakeNSWindow:
    def __init__(self, number: int = 7) -> None:
        self.number = number
        self.key = False
        self.actions: list[object] = []

    def windowNumber(self) -> int:
        return self.number

    def orderFrontRegardless(self) -> None:
        self.actions.append("orderFrontRegardless")

    def makeKeyAndOrderFront_(self, sender: object) -> None:
        self.key = True
        self.actions.append("makeKeyAndOrderFront")

    def makeFirstResponder_(self, responder: object) -> None:
        self.actions.append(("makeFirstResponder", responder))

    def isKeyWindow(self) -> bool:
        return self.key


class FakeApp:
    def __init__(self) -> None:
        self.policies: list[int] = []
        self.unhide_count = 0
        self.legacy_activate_count = 0

    def setActivationPolicy_(self, policy: int) -> None:
        self.policies.append(policy)

    def unhide_(self, sender: object) -> None:
        self.unhide_count += 1

    def activateIgnoringOtherApps_(self, yes: bool) -> None:
        self.legacy_activate_count += 1


class FakeRunningApplication:
    def __init__(self) -> None:
        self.options: list[int] = []

    def activateWithOptions_(self, options: int) -> None:
        self.options.append(options)


class FakeFrontApplication:
    def __init__(self, pid: int) -> None:
        self.pid = pid

    def processIdentifier(self) -> int:
        return self.pid


class FakeWorkspace:
    def __init__(self, front_pid: int) -> None:
        self.front_pid = front_pid

    def frontmostApplication(self) -> FakeFrontApplication:
        return FakeFrontApplication(self.front_pid)


class ImmediateThread:
    def __init__(self, target: object, args: tuple = (), daemon: bool = False) -> None:
        self.target = target
        self.args = args
        self.daemon = daemon

    def start(self) -> None:
        self.target(*self.args)


def fake_focus_modules(
    *,
    native: FakeNSWindow,
    webview: object,
    front_pid: int,
) -> tuple[dict[str, types.ModuleType], FakeApp, FakeRunningApplication, types.ModuleType]:
    app = FakeApp()
    running = FakeRunningApplication()

    appkit = types.ModuleType("AppKit")
    appkit.NSApplicationActivationPolicyRegular = 0
    appkit.NSApplicationActivateAllWindows = 1
    appkit.NSApplicationActivateIgnoringOtherApps = 2
    appkit.NSApplication = types.SimpleNamespace(sharedApplication=lambda: app)
    appkit.NSRunningApplication = types.SimpleNamespace(currentApplication=lambda: running)
    appkit.NSWorkspace = types.SimpleNamespace(
        sharedWorkspace=lambda: FakeWorkspace(front_pid)
    )

    foundation = types.ModuleType("Foundation")
    foundation.YES = True

    apphelper = types.ModuleType("AppHelper")
    apphelper.after: list[str] = []
    apphelper.later: list[tuple[float, str]] = []

    def call_after(func: object, *args: object) -> None:
        apphelper.after.append(func.__name__)
        func(*args)

    def call_later(delay: float, func: object, *args: object) -> None:
        apphelper.later.append((delay, func.__name__))

    apphelper.callAfter = call_after
    apphelper.callLater = call_later

    pyobjc_tools = types.ModuleType("PyObjCTools")
    pyobjc_tools.AppHelper = apphelper

    cocoa = types.ModuleType("cocoa")
    cocoa.BrowserView = types.SimpleNamespace(
        instances={"master": types.SimpleNamespace(window=native, webview=webview)}
    )

    webview_pkg = types.ModuleType("webview")
    platforms_pkg = types.ModuleType("webview.platforms")
    platforms_pkg.cocoa = cocoa

    modules = {
        "AppKit": appkit,
        "Foundation": foundation,
        "PyObjCTools": pyobjc_tools,
        "PyObjCTools.AppHelper": apphelper,
        "webview": webview_pkg,
        "webview.platforms": platforms_pkg,
        "webview.platforms.cocoa": cocoa,
    }
    return modules, app, running, apphelper


class FocusOnLaunchTests(unittest.TestCase):
    def test_uses_running_application_activation_and_keys_webview(self) -> None:
        native = FakeNSWindow()
        webview = object()
        modules, app, running, apphelper = fake_focus_modules(
            native=native,
            webview=webview,
            front_pid=os.getpid(),
        )

        with (
            patch.dict(sys.modules, modules),
            patch("beam.gui_focus.time.sleep", lambda _: None),
        ):
            gui.focus_on_launch(FakePywebviewWindow(native))

        self.assertEqual(running.options, [3])
        self.assertEqual(app.policies, [0])
        self.assertEqual(app.unhide_count, 1)
        self.assertGreaterEqual(app.legacy_activate_count, 1)
        self.assertIn("orderFrontRegardless", native.actions)
        self.assertIn("makeKeyAndOrderFront", native.actions)
        self.assertIn(("makeFirstResponder", webview), native.actions)
        self.assertEqual(
            [delay for delay, name in apphelper.later if name == "reengage"],
            [0.15, 0.4, 0.9, 1.6, 2.8],
        )
        self.assertEqual(
            [delay for delay, name in apphelper.later if name == "ensure_frontmost"],
            [0.8, 1.8, 3.0],
        )

    def test_retries_system_events_when_window_is_not_ready(self) -> None:
        native = FakeNSWindow()
        webview = object()
        modules, _, _, apphelper = fake_focus_modules(
            native=native,
            webview=webview,
            front_pid=-1,
        )
        run_calls: list[list[str]] = []

        def call_later_now(delay: float, func: object, *args: object) -> None:
            apphelper.later.append((delay, func.__name__))
            func(*args)

        def record_run(argv: list[str], **kwargs: object) -> object:
            run_calls.append(argv)
            return types.SimpleNamespace(returncode=0)

        modules["PyObjCTools.AppHelper"].callLater = call_later_now

        with (
            patch.dict(sys.modules, modules),
            patch("beam.gui_focus.time.sleep", lambda _: None),
            patch("beam.gui_focus.threading.Thread", ImmediateThread),
            patch("beam.gui_focus.subprocess.run", record_run),
        ):
            gui.focus_on_launch(FakePywebviewWindow(native))

        self.assertEqual(len(run_calls), 3)
        for argv in run_calls:
            self.assertEqual(argv[:2], ["osascript", "-e"])
            self.assertIn(str(os.getpid()), argv[2])


if __name__ == "__main__":
    unittest.main()
