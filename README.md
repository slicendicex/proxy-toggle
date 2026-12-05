# ProxyToggle

**Simple control over your Windows proxy.**

A lightweight, portable Windows tray utility for enabling or disabling your existing manual system proxy and checking whether the proxy server responds.

[![Version](https://img.shields.io/badge/version-0.9.1-blue)](https://github.com/slicendicex/proxy-toggle/releases/tag/v0.9.1)
![Status](https://img.shields.io/badge/status-public%20beta-orange)
![Platform](https://img.shields.io/badge/Windows-10%20%2F%2011%20x64-0078D4)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**[v0.9.1 release notes](https://github.com/slicendicex/proxy-toggle/releases/tag/v0.9.1)** · [All releases](https://github.com/slicendicex/proxy-toggle/releases) · [Report an issue](https://github.com/slicendicex/proxy-toggle/issues)

[![Download for Windows](https://img.shields.io/badge/Download%20for%20Windows-v0.9.1-0078D4?style=for-the-badge&logo=windows&logoColor=white)](https://github.com/slicendicex/proxy-toggle/releases/download/v0.9.1/ProxyToggle.exe)

[SHA-256](https://github.com/slicendicex/proxy-toggle/releases/download/v0.9.1/ProxyToggle.exe.sha256)

## Features

- **Quick proxy toggle** — enable or disable the Windows manual proxy from the system tray.
- **Live status** — see the current proxy state, including changes made outside ProxyToggle.
- **Connection checks** — check proxy reachability, response time and the time of the last check.
- **Optional automatic checks** — choose whether and how often to check the connection.
- **Dark and light themes** — choose the appearance that suits you.
- **Optional Windows startup** — launch ProxyToggle when you sign in.
- **Portable** — a single Windows x64 executable with the Python runtime included.

## Screenshots

<table>
  <thead>
    <tr>
      <th>Main menu</th>
      <th>Settings</th>
      <th>About</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td align="center" valign="top"><img src="docs/screenshots/main-menu-dark.png" alt="ProxyToggle dark tray menu with proxy enabled and reachable" width="273"></td>
      <td align="center" valign="top"><img src="docs/screenshots/settings-dark.png" alt="ProxyToggle appearance, diagnostics and startup settings" width="273"></td>
      <td align="center" valign="top"><img src="docs/screenshots/about-dark.png" alt="ProxyToggle About dialog showing version 0.9.1, platform, license and project links" width="273"></td>
    </tr>
  </tbody>
</table>

Both dark and light themes use the same rectangular popup layout. The screenshots show the dark theme in v0.9.1.

## Getting started

1. Download [`ProxyToggle.exe` for v0.9.1](https://github.com/slicendicex/proxy-toggle/releases/download/v0.9.1/ProxyToggle.exe).
2. Save the executable in a permanent folder and run it.
3. Find the ProxyToggle icon in the Windows notification area (it may be in the overflow menu).
4. Left-click or right-click the icon to open the menu, then select **Enable proxy** or **Disable proxy**.

Configure your proxy address and port in Windows proxy settings first. ProxyToggle switches only the existing manual proxy flag, preserving the configured address, bypass rules, and automatic proxy settings.

Use **Check connection** to verify that the configured proxy responds. Open **Settings** to change the theme, enable automatic checks or configure Windows startup. Automatic checks and startup are disabled by default.

### Tray status indicators

| Icon | Status | Meaning |
| :---: | --- | --- |
| <img src="docs/icons/off.svg" width="32" height="32" alt="Gray minus"> | **Off** | Manual proxy disabled |
| <img src="docs/icons/enabled.svg" width="32" height="32" alt="Blue dot"> | **Not checked** | Manual proxy enabled; no current check result |
| <img src="docs/icons/reachable.svg" width="32" height="32" alt="Green checkmark"> | **Reachable** | Proxy reachable |
| <img src="docs/icons/warning.svg" width="32" height="32" alt="Amber exclamation mark"> | **Warning** | Configuration warning, unverified proxy certificate or unexpected response |
| <img src="docs/icons/error.svg" width="32" height="32" alt="Red cross"> | **Unreachable / failed** | Proxy unreachable or check failed |

Hover over the tray icon to see the current state and latest check.

### Verify the download (optional)

Download `ProxyToggle.exe.sha256` from the same release. From the folder containing the EXE, run:

```powershell
Get-FileHash .\ProxyToggle.exe -Algorithm SHA256
```

Compare the resulting hash with the first field in `ProxyToggle.exe.sha256`.

Use **Exit** from the tray before replacing or moving the executable. If Windows startup is enabled, open Settings after moving the file and explicitly update the startup entry.

## How connection checks work

ProxyToggle sends a credential-free `CONNECT example.com:443` request to the configured manual proxy. A successful CONNECT response or a valid HTTP 407 response with a proxy challenge indicates that the proxy is reachable. When the proxy endpoint uses HTTPS, its certificate is verified.

- **Response time:** time between sending CONNECT and receiving the complete proxy response headers.
- **Last check:** local time when the current result was recorded.

A green indicator confirms proxy reachability, not end-to-end internet connectivity. HTTP 407 means that the proxy responds but requires authentication. ProxyToggle does not test the origin server or authenticate other applications. See [HTTP 407 in RFC 9110](https://www.rfc-editor.org/rfc/rfc9110.html#section-15.5.8).

## Privacy and scope

- No telemetry.
- Connection checks run only on demand or when automatic checks are explicitly enabled.
- Checks use the configured proxy without a direct connection fallback.
- No proxy credentials are requested or sent by the release application; existing Windows Credential Manager entries are left untouched.
- Theme and diagnostic preferences are stored locally under `%LOCALAPPDATA%\ProxyToggle`.

ProxyToggle is not a VPN, a local proxy gateway or a centralized authentication service. It controls the Windows manual proxy setting; applications that ignore this setting may use a different network route.

## Public Beta limitations

The executable is unsigned, so Windows may show a security warning. Verification on clean Windows without an installed Python runtime, startup after Windows sign-in, physical mixed-DPI displays and long-running memory stability remains pending.

Feedback and reproducible bug reports are welcome via [GitHub Issues](https://github.com/slicendicex/proxy-toggle/issues). When reporting a problem, include the Windows version, ProxyToggle version and steps to reproduce it. Do not include proxy credentials or other sensitive information.

## License

ProxyToggle source code is released under the [MIT License](LICENSE). Bundled third-party license notices are available offline from the About dialog. See [redistribution notes](packaging/REDISTRIBUTION.md) before distributing binaries.

See the [changelog](CHANGELOG.md) for release history.
