# ProxyToggle

ProxyToggle is a lightweight Windows 10/11 tray utility for switching the existing per-user manual system proxy and checking whether that proxy responds. The first public release target is **v0.9.0 Public Beta**.

Click the tray icon with either mouse button to open the menu. Choose **Enable proxy** or **Disable proxy** to change the Windows manual proxy flag. Hover over the icon to see the proxy state and latest check. Windows may place the icon in the notification area overflow.

| Tray icon | Meaning |
| --- | --- |
| Gray minus | Manual proxy disabled |
| Blue dot | Manual proxy enabled and no current result |
| Green checkmark | Proxy reachable |
| Amber exclamation mark | Configuration warning, unverified proxy certificate, or unexpected response |
| Red cross | Proxy unreachable or check failed |

## Install and run

Download `ProxyToggle.exe` and `ProxyToggle.exe.sha256` from the approved [release](https://github.com/slicendicex/proxy-toggle/releases). Keep the EXE in a permanent folder on Windows 10 or 11 x64. The portable build includes the Python runtime.

In PowerShell, run `Get-FileHash .\ProxyToggle.exe -Algorithm SHA256` and compare the result with the first field in `ProxyToggle.exe.sha256`. Start the EXE and look in the notification area. Use **Exit** from the tray before replacing or moving it. If you enabled Windows startup, open Settings after moving the EXE and explicitly update the startup entry.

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

Run the legacy native tray from the development environment.

```powershell
& .\.venv\Scripts\python.exe -m proxy_toggle
```

Install the optional dependencies and run the CustomTkinter tray UI. Both tray clicks open the same menu. The GUI reads the Windows manual proxy state and changes it through the existing proxy manager when you choose **Enable proxy** or **Disable proxy**.

```powershell
& .\.venv\Scripts\python.exe -m pip install -e '.[gui]'
& .\.venv\Scripts\python.exe -m proxy_toggle --gui
```

Use `--preview-gui` to exercise the sample UI with in-memory data.

**Check connection** sends a credential-free `CONNECT example.com:443` request to the configured manual proxy. A successful CONNECT response or a valid HTTP 407 with a proxy challenge means the proxy is reachable. The check stops at the proxy response and verifies the proxy certificate when the endpoint uses HTTPS. **Response time** is the time from sending CONNECT to receiving the complete response headers. **Last check** shows the local time when the current result was recorded. [HTTP 407 definition](https://www.rfc-editor.org/rfc/rfc9110.html#section-15.5.8)

The application uses the configured proxy for every check and leaves Credential Manager entries untouched. Checks run on demand or after the selected interval when automatic checks are enabled. The Public Beta scope excludes credential management, authenticated diagnostics, direct fallback, external IP probes, and a local gateway.

**Settings** saves theme and diagnostic preferences under `%LOCALAPPDATA%\ProxyToggle`. Automatic checks and Windows startup are off by default. Startup registration is available from the portable EXE.

## Build the portable EXE

Use an isolated environment created with native Windows x64 CPython 3.14.10.

```powershell
py -3.14-64 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r packaging/requirements-build.txt
& .\.venv\Scripts\python.exe -m pip install --no-build-isolation --no-deps -e .
& .\.venv\Scripts\python.exe scripts/build_release.py
```

The script checks pinned inputs, builds the windowed one-file executable, checks its archive and version resources, and writes `dist/ProxyToggle.exe.sha256`. GitHub Actions runs checks and uploads build artifacts for review. Publication requires Layer 07 acceptance and explicit approval.

## Public Beta limitations

- ProxyToggle controls the Windows manual proxy flag. Applications that ignore that setting can use a different route.
- Reachability checks report the proxy's CONNECT response. A 407 still counts as reachable. Checks do not test the origin or send credentials.
- Clean Windows, Windows sign-in, physical mixed-DPI and a long-run memory plateau remain release verification items.
- The executable is unsigned.

## License

ProxyToggle source is [MIT licensed](LICENSE). About opens bundled third-party notices offline. See [redistribution notes](packaging/REDISTRIBUTION.md) before publishing binaries.
