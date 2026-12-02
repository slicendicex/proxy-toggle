# ProxyToggle

ProxyToggle is a planned lightweight Windows 10/11 utility for controlling the existing per-user manual system proxy. The system tray is the primary interface, with an optional floating widget.

The Python package provides a proxy manager and a Windows adapter for the current user's default LAN manual proxy. The tray, widget, and CLI are planned.

## Windows development

Run these commands from the project root in PowerShell with native Python 3.14 or later.

```powershell
python -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -e '.[dev]'
& .\.venv\Scripts\python.exe -m pytest
& .\.venv\Scripts\ruff.exe check src tests
& .\.venv\Scripts\ruff.exe format --check src tests
& .\.venv\Scripts\python.exe -m build
```

The build produces a Python source distribution and wheel in `dist/`.
