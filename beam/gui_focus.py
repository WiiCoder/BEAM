from __future__ import annotations

import os
import subprocess
import threading
import time
from datetime import datetime
from typing import Any


def _focus_log(message: str) -> None:
    path = os.environ.get("BEAM_FOCUS_LOG")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now().isoformat(timespec='milliseconds')} {message}\n")
    except Exception:
        pass


def focus_on_launch(window: Any) -> None:
    """Work around the macOS bug where a terminal-launched window opens behind
    the terminal: its title bar is gray and its WKWebView swallows every click
    until you switch apps and back.

    Root cause is app *activation*, not just the window. Since macOS 14 Sonoma
    the activation model is cooperative: the no-arg ``NSApplication.activate()``
    is "polite" and a process launched from the terminal will NOT win it — the
    terminal stays frontmost, so our app never comes forward and the only window
    never becomes key (hence the gray traffic lights). The previous fix called
    that polite ``activate()`` and additionally did ``orderOut_`` -> bring back,
    which could momentarily leave the app window-less and drop it to the
    background again.

    The fix has two layers. First, in-process: force activation with the
    deprecated-but-sometimes-functional ``activateIgnoringOtherApps_`` and then
    make the window key (bringing an inactive app to the front naturally fires
    the ``becomeKeyWindow`` transition the WKWebView needs, so the ``orderOut_``
    bounce is unnecessary and harmful). On macOS 26 Tahoe even that forceful
    call is denied to a terminal-launched child, so the second layer is a
    fallback: if we still aren't frontmost, drive ``System Events`` via
    ``osascript`` to set our process frontmost by pid. System Events holds an
    automation privilege that is not subject to the focus-stealing policy, so it
    reliably pulls us forward (costing a one-time "control System Events"
    permission prompt the first time). The fallback runs only when needed and in
    a background thread so the TCC prompt never blocks the UI run loop.

    Runs in the worker thread ``webview.start()`` spawns after the loop starts;
    AppKit calls are marshaled to the main thread.
    """
    try:
        import AppKit
        import Foundation
        from Foundation import YES
        from PyObjCTools import AppHelper
        from webview.platforms import cocoa
    except Exception:
        return
    _focus_log(f"start pid={os.getpid()}")

    # Wait until the window is actually on screen (run loop processing), then a
    # touch longer so the first paint settles before we re-key it.
    shown = getattr(getattr(window, "events", None), "shown", None)
    try:
        shown.wait(15)
    except Exception:
        time.sleep(0.6)
    time.sleep(0.25)
    _focus_log("window shown event passed")

    def browser_windows() -> list[tuple[Any, Any]]:
        pairs: list[tuple[Any, Any]] = []
        for inst in list(getattr(cocoa.BrowserView, "instances", {}).values()):
            pairs.append((getattr(inst, "window", None), getattr(inst, "webview", None)))
        native = getattr(window, "native", None)
        if native is not None:
            pairs.append((native, None))
        return pairs

    def key_the_window() -> None:
        keyed: set[int] = set()
        for ns_window, ns_webview in browser_windows():
            if ns_window is None:
                continue
            try:
                win_id = int(ns_window.windowNumber())
            except Exception:
                win_id = id(ns_window)
            if win_id in keyed:
                continue
            keyed.add(win_id)
            try:
                # App is now active + the run loop is live, so this non-key ->
                # key transition genuinely fires becomeKeyWindow.
                ns_window.orderFrontRegardless()
                ns_window.makeKeyAndOrderFront_(None)
                if ns_webview is not None:
                    ns_window.makeFirstResponder_(ns_webview)
            except Exception:
                pass

    def is_frontmost() -> bool:
        try:
            front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
            return bool(front) and front.processIdentifier() == os.getpid()
        except Exception:
            return False

    def has_key_window() -> bool:
        for ns_window, _ in browser_windows():
            try:
                if ns_window is not None and ns_window.isKeyWindow():
                    return True
            except Exception:
                pass
        return False

    def is_ready() -> bool:
        return is_frontmost() and has_key_window()

    def reengage() -> None:
        app = AppKit.NSApplication.sharedApplication()
        try:
            app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyRegular)
        except Exception:
            pass
        try:
            app.unhide_(None)
        except Exception:
            pass
        # NSRunningApplication is the path pywebview's Cocoa backend uses when it
        # must force native dialogs forward. It is more reliable on recent macOS
        # releases than NSApplication.activateIgnoringOtherApps_ alone.
        try:
            activated = AppKit.NSRunningApplication.currentApplication().activateWithOptions_(
                AppKit.NSApplicationActivateIgnoringOtherApps
                | AppKit.NSApplicationActivateAllWindows
            )
            _focus_log(f"activateWithOptions={activated}")
        except Exception:
            try:
                app.activateIgnoringOtherApps_(YES)
                _focus_log("activateIgnoringOtherApps fallback ok")
            except Exception:
                try:
                    app.activate()
                    _focus_log("activate fallback ok")
                except Exception:
                    pass
        key_the_window()
        try:
            app.activateIgnoringOtherApps_(YES)
        except Exception:
            pass

    fallback_attempts = {"count": 0}
    max_fallback_attempts = 3

    def run_system_events_script(script: str) -> None:
        try:
            apple_script = Foundation.NSAppleScript.alloc().initWithSource_(script)
            _, error = apple_script.executeAndReturnError_(None)
            if error:
                _focus_log(f"NSAppleScript error={error}")
            else:
                _focus_log("NSAppleScript ok")
                return
        except Exception as exc:
            _focus_log(f"NSAppleScript exception={exc!r}")
        try:
            kwargs: dict[str, Any] = {"timeout": 20}
            if os.environ.get("BEAM_FOCUS_LOG"):
                kwargs.update({"text": True, "capture_output": True})
            else:
                kwargs.update({"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL})
            result = subprocess.run(["osascript", "-e", script], **kwargs)
            _focus_log(
                "osascript rc="
                f"{getattr(result, 'returncode', 'unknown')} "
                f"stdout={getattr(result, 'stdout', '')!r} "
                f"stderr={getattr(result, 'stderr', '')!r}"
            )
        except Exception as exc:
            _focus_log(f"osascript exception={exc!r}")

    def ensure_frontmost() -> None:
        # If the in-process activation already won and the native window is key,
        # leave System Events alone so we never trigger the automation-permission
        # prompt unnecessarily.
        ready = is_ready()
        _focus_log(
            f"ensure_frontmost ready={ready} "
            f"frontmost={is_frontmost()} key={has_key_window()} "
            f"attempts={fallback_attempts['count']}"
        )
        if ready or fallback_attempts["count"] >= max_fallback_attempts:
            return
        fallback_attempts["count"] += 1

        def worker() -> None:
            # System Events can set any process frontmost by pid, bypassing the
            # cooperative-activation block that denies terminal-launched apps.
            script = (
                'tell application "System Events" to set frontmost of '
                f"(first process whose unix id is {os.getpid()}) to true"
            )
            run_system_events_script(script)
            # Re-key once we're frontmost so the WKWebView installs mouse handling.
            AppHelper.callAfter(reengage)

        threading.Thread(target=worker, daemon=True).start()

    # Repeated passes cover the launch-time focus race: WebKit may finish loading,
    # LaunchServices may activate the bundle, and TCC may show an Automation prompt
    # in different orders across macOS releases.
    for delay in (0.0, 0.15, 0.4, 0.9, 1.6, 2.8):
        if delay == 0.0:
            AppHelper.callAfter(reengage)
        else:
            AppHelper.callLater(delay, reengage)
    # After the in-process attempts settle, escalate to System Events if we're
    # still stuck behind the launching app or the window never became key.
    for delay in (0.8, 1.8, 3.0):
        AppHelper.callLater(delay, ensure_frontmost)


def close_later(window: Any, auto_close_ms: int) -> None:
    time.sleep(auto_close_ms / 1000)
    try:
        window.destroy()
    except Exception:
        pass
