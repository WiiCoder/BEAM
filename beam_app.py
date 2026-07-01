"""GUI entry point for the packaged beam.app (py2app target).

Kept separate from beam/__main__.py (the CLI entry) so double-clicking the
bundle opens the pywebview panel rather than the argparse CLI.
"""


def prepare_macos_app_activation() -> None:
    """Register the bundled process as a foreground app before pywebview imports.

    LaunchServices grants activation while the bundle is starting. If Python
    spends that window importing modules before NSApplication exists, macOS can
    leave the later pywebview window visible but inactive; subsequent forced
    activation is then treated as focus stealing. Creating the shared app here
    lets the launch activation attach to BEAM immediately.
    """
    try:
        import AppKit

        app = AppKit.NSApplication.sharedApplication()
        app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyRegular)
    except Exception:
        pass


prepare_macos_app_activation()

from beam.gui import main

raise SystemExit(main())
