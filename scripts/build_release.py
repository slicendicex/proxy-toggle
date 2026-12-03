"""Build and verify the portable Windows release candidate."""

import hashlib
import struct
import subprocess
import sys
import tomllib
from importlib.metadata import distribution, version
from pathlib import Path

import pefile
from PyInstaller.archive.readers import CArchiveReader
from PyInstaller.utils.win32 import versioninfo as vi

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "src/proxy_toggle/ui/assets"
EXCLUDES = (
    "proxy_toggle.diagnostics.auth",
    "proxy_toggle.diagnostics.auth_retry",
    "proxy_toggle.windows.credentials",
)


def dependency_license(name, filename):
    dist = distribution(name)
    return next(
        dist.locate_file(file)
        for file in dist.files
        if file.name == filename and "licenses" in file.parts
    )


def version_resource(release):
    numbers = (*map(int, release.split(".")), 0)
    info = vi.FixedFileInfo(
        filevers=numbers,
        prodvers=numbers,
        mask=0x3F,
        flags=0,
        OS=0x40004,
        fileType=1,
        subtype=0,
        date=(0, 0),
    )
    strings = {
        "CompanyName": "slicendicex",
        "FileDescription": "ProxyToggle",
        "FileVersion": release,
        "InternalName": "ProxyToggle",
        "LegalCopyright": "Copyright (c) 2026 slicendicex",
        "OriginalFilename": "ProxyToggle.exe",
        "ProductName": "ProxyToggle",
        "ProductVersion": release,
    }
    table = vi.StringTable(
        "040904B0", [vi.StringStruct(k, v) for k, v in strings.items()]
    )
    return vi.VSVersionInfo(
        info,
        [
            vi.StringFileInfo([table]),
            vi.VarFileInfo(
                [
                    vi.VarStruct("Translation", [1033, 1200]),
                ]
            ),
        ],
    )


def inspect(exe, release):
    archive = CArchiveReader(str(exe))
    modules = archive.open_embedded_archive("PYZ.pyz").toc
    assert set(EXCLUDES).isdisjoint(modules)
    assert "proxy_toggle.diagnostics.challenges" in modules
    for name in (*archive.toc, *modules):
        assert not any(
            item in name.lower()
            for item in ("profile_hook", ".project-local", "agents.md")
        )
    assert any(name.endswith("THIRD-PARTY-NOTICES.txt") for name in archive.toc)
    assert any(name.endswith("python314.dll") for name in archive.toc)
    with pefile.PE(exe) as pe:
        assert pe.FILE_HEADER.Machine == 0x8664
        assert pe.OPTIONAL_HEADER.Subsystem == 2
        fixed = pe.VS_FIXEDFILEINFO[0]
        numbers = (*map(int, release.split(".")), 0)
        expected = numbers[0] << 16 | numbers[1], numbers[2] << 16 | numbers[3]
        assert (fixed.FileVersionMS, fixed.FileVersionLS) == expected
        assert (fixed.ProductVersionMS, fixed.ProductVersionLS) == expected
    print(
        "Verified x64 Windows GUI, version resource, bundled runtime and archive exclusions."
    )


def main():
    if (
        sys.platform != "win32"
        or struct.calcsize("P") != 8
        or sys.version_info[:3] != (3, 14, 3)
    ):
        raise SystemExit("Use native Windows x64 CPython 3.14.3.")
    for pin in (ROOT / "packaging/requirements-build.txt").read_text().splitlines():
        name, expected = pin.split("==")
        if version(name) != expected:
            raise SystemExit(f"Install {pin} in the build environment.")
    release = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    if version("proxy-toggle") != release:
        raise SystemExit("Install the current project in the build environment.")

    work = ROOT / "build/release"
    dist = ROOT / "dist"
    work.mkdir(parents=True, exist_ok=True)
    resource = work / "version.txt"
    resource.write_text(str(version_resource(release)), encoding="utf-8")
    base = Path(sys.base_prefix)
    notices = work / "THIRD-PARTY-NOTICES.txt"
    sources = [
        ASSETS / notices.name,
        ROOT / "LICENSE",
        ASSETS / "lucide/LICENSE",
        dependency_license("customtkinter", "LICENSE"),
        dependency_license("Pillow", "LICENSE"),
        dependency_license("packaging", "LICENSE"),
        dependency_license("packaging", "LICENSE.BSD"),
        dependency_license("packaging", "LICENSE.APACHE"),
        base / "LICENSE.txt",
        base / "tcl/tk8.6/license.terms",
        *sorted((ROOT / "packaging/notices").glob("*.txt")),
    ]
    notices.write_text(
        "\n\n".join(
            f"===== {source.parent.name}/{source.name} =====\n"
            + source.read_text(encoding="utf-8-sig")
            for source in sources
        ),
        encoding="utf-8",
    )
    args = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--onefile",
        "--noupx",
        "--name",
        "ProxyToggle",
        "--workpath",
        str(work / "work"),
        "--specpath",
        str(work),
        "--distpath",
        str(dist),
        "--version-file",
        str(resource),
        "--icon",
        str(ASSETS / "tray/dark/off.ico"),
        "--collect-data",
        "customtkinter",
        "--copy-metadata",
        "proxy-toggle",
    ]
    for component in ("png", "tray"):
        args += [
            "--add-data",
            f"{ASSETS / component}:proxy_toggle/ui/assets/{component}",
        ]
    args += ["--add-data", f"{notices}:proxy_toggle/ui/assets"]
    for module in EXCLUDES:
        args += ["--exclude-module", module]
    subprocess.run(
        [*args, str(ROOT / "src/proxy_toggle/__main__.py")], cwd=ROOT, check=True
    )
    exe = dist / "ProxyToggle.exe"
    inspect(exe, release)
    digest = hashlib.sha256(exe.read_bytes()).hexdigest()
    exe.with_suffix(".exe.sha256").write_text(
        f"{digest}  {exe.name}\n", encoding="ascii"
    )
    print(f"{exe} ({exe.stat().st_size} bytes) SHA-256 {digest}")


if __name__ == "__main__":
    main()
