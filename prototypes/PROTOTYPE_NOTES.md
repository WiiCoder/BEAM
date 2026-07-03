# BEAM Python GUI Prototype

Question: Can a simple Python/Tkinter GUI show multiple running agent tasks from a task-instance state file?

Verdict: feasible when using Homebrew Python 3.13 with `python-tk@3.13`.

The commands below use `python3.13`; substitute the full Homebrew path if it isn't on
your PATH (`/opt/homebrew/...` on Apple Silicon, `/usr/local/...` on Intel).

Run:

```bash
python3.13 prototypes/prototype_beam.py demo
```

Smoke test:

```bash
python3.13 prototypes/prototype_beam.py smoke
```

Notes:

- Default `/usr/bin/python3` has Tkinter, but its Tk 8.5 path failed during GUI startup on this macOS install.
- The previously active Homebrew Python lacked `_tkinter`.
- Installing `python-tk@3.13` made Homebrew's `python3.13` work with Tk 9.0.
- Prototype state lives in `prototypes/.prototype-beam-state.json` and is safe to delete.
