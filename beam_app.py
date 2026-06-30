"""GUI entry point for the packaged beam.app (py2app target).

Kept separate from beam/__main__.py (the CLI entry) so double-clicking the
bundle opens the pywebview panel rather than the argparse CLI.
"""

from beam.gui import main

raise SystemExit(main())
