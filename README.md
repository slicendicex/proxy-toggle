# ProxyToggle

ProxyToggle is a planned lightweight Windows 10/11 utility for controlling the existing per-user manual system proxy. The system tray is the primary interface, with an optional floating widget.

ProxyToggle runs in the Windows notification area. Hover over its icon to see the configured manual proxy state. Right-click and choose **Enable manual proxy**, **Disable manual proxy**, or **Exit**. Left-click and double-click leave the proxy setting unchanged. Windows may place the icon in the notification area overflow.

Use **Save or replace proxy credentials** or **Delete proxy credentials** in the tray menu to manage Basic credentials for the configured proxy in Windows Credential Manager. Saving credentials makes no network request. Their use is opt-in through the diagnostics API.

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

Run the tray from the development environment.

```powershell
& .\.venv\Scripts\python.exe -m proxy_toggle
```
