"""Build and verify the portable Windows release candidate."""

import argparse
import hashlib
import marshal
import struct
import subprocess
import sys
import tomllib
from importlib.metadata import distribution, version
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile

import pefile
from PyInstaller.archive.readers import CArchiveReader
from PyInstaller.utils.win32 import versioninfo as vi

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "src/proxy_toggle/ui/assets"
OPENSSL_SOURCE = (
    "https://raw.githubusercontent.com/python/cpython-bin-deps/"
    "ef8a8d56d8eb5285bef39a1c6c9887f48b9b9d58/amd64/"
)
OPENSSL_HASHES = {
    "libcrypto-3.dll": "2e9c9fc7863e9eeb8bc5a75b6e149425fe89e55bd6215928daeedba495baa01a",
    "libssl-3.dll": "bb341d208efc9bd568ee39200c7fe590057a4ffc08f1553978e11cd740e0caa9",
}
EXCLUDES = (
    "proxy_toggle.diagnostics.auth",
    "proxy_toggle.diagnostics.auth_retry",
    "proxy_toggle.windows.credentials",
    "proxy_toggle.ui.preview",
    "pyexpat",
    "_zstd",
    "compression.zstd",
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
    pyz = archive.open_embedded_archive("PYZ.pyz")
    modules = pyz.toc
    assert set(EXCLUDES).isdisjoint(modules)
    assert "proxy_toggle.diagnostics.challenges" in modules
    for name in (*archive.toc, *modules):
        assert not any(
            item in name.lower()
            for item in (
                "profile_hook",
                ".project-local",
                "agents.md",
                "direct_url.json",
            )
        )
        assert Path(name).stem.lower() not in {"pyexpat", "_zstd"}
    for name, expected in OPENSSL_HASHES.items():
        assert hashlib.sha256(archive.extract(name)).hexdigest() == expected
    for name in ("python314.dll", "VCRUNTIME140.dll", "VCRUNTIME140_1.dll"):
        assert archive.extract(name) == (Path(sys.base_prefix) / name).read_bytes()
    forbidden = ["--preview-gui", ".project-local"]
    for path in (ROOT, Path.home()):
        forbidden.extend((str(path), path.as_posix()))
    markers = tuple(value.lower().encode() for value in forbidden)
    code = [(name, marshal.dumps(pyz.extract(name))) for name in modules]
    code.append(("release_entry", archive.extract("release_entry")))
    for name, data in code:
        assert not any(marker in data.lower() for marker in markers), name
    metadata = archive.extract(f"proxy_toggle-{release}.dist-info\\METADATA")
    assert not any(marker in metadata.lower() for marker in markers)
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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--distpath", type=Path, default=ROOT / "dist")
    options = parser.parse_args()
    if (
        sys.platform != "win32"
        or struct.calcsize("P") != 8
        or sys.version_info[:3] != (3, 14, 10)
    ):
        raise SystemExit("Use native Windows x64 CPython 3.14.10.")
    for pin in (ROOT / "packaging/requirements-build.txt").read_text().splitlines():
        name, expected = pin.split("==")
        if version(name) != expected:
            raise SystemExit(f"Install {pin} in the build environment.")
    release = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    if version("proxy-toggle") != release:
        raise SystemExit("Install the current project in the build environment.")

    work = ROOT / "build/release"
    dist = options.distpath.resolve()
    work.mkdir(parents=True, exist_ok=True)
    openssl = work / "openssl"
    openssl.mkdir(exist_ok=True)
    for name, expected in OPENSSL_HASHES.items():
        path = openssl / name
        if not path.exists():
            with urlopen(OPENSSL_SOURCE + name, timeout=30) as response:
                path.write_bytes(response.read())
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise SystemExit(f"OpenSSL checksum mismatch: {path}")
    resource = work / "version.txt"
    resource.write_text(str(version_resource(release)), encoding="utf-8")
    metadata = work / "METADATA"
    metadata.write_text(
        f"Metadata-Version: 2.4\nName: proxy-toggle\nVersion: {release}\n"
        "License-Expression: MIT\n\n",
        encoding="utf-8",
    )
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
        ROOT / "packaging/REDISTRIBUTION.md",
        *sorted((ROOT / "packaging/notices").glob("*.txt")),
    ]
    sections = [
        f"===== {source.parent.name}/{source.name} =====\n"
        + source.read_text(encoding="utf-8-sig")
        for source in sources
    ]
    for component in ("tcl", "tk"):
        with ZipFile(base / "tcl" / f"lib{component}9.0.4.zip") as library:
            license_text = library.read(f"{component}_library/license.terms").decode(
                "utf-8"
            )
        sections.append(f"===== {component.upper()} 9.0.4 =====\n{license_text}")
    notices.write_text("\n\n".join(sections), encoding="utf-8")
    args = [
        sys.executable,
        "-c",
        "from PyInstaller.utils.cliutils.makespec import run; run()",
        "--windowed",
        "--onefile",
        "--noupx",
        "--name",
        "ProxyToggle",
        "--specpath",
        str(work),
        "--version-file",
        str(resource),
        "--icon",
        str(ASSETS / "tray/dark/off.ico"),
        "--collect-data",
        "customtkinter",
    ]
    for component in ("png", "tray"):
        args += [
            "--add-data",
            f"{ASSETS / component}:proxy_toggle/ui/assets/{component}",
        ]
    args += ["--add-data", f"{notices}:proxy_toggle/ui/assets"]
    for name in OPENSSL_HASHES:
        args += ["--add-binary", f"{openssl / name}:."]
    for module in EXCLUDES:
        args += ["--exclude-module", module]
    subprocess.run(
        [*args, str(ROOT / "src/proxy_toggle/release_entry.py")], cwd=ROOT, check=True
    )
    spec = work / "ProxyToggle.spec"
    generated = spec.read_text(encoding="utf-8")
    before, marker, after = generated.partition("pyz = PYZ(a.pure)")
    if not marker:
        raise SystemExit("Unexpected PyInstaller spec layout.")
    # PyInstaller's metadata scanner can add the entire installed dist-info.
    # Runtime version lookup only needs the explicit METADATA entry.
    data_filter = (
        "a.datas = [item for item in a.datas if "
        "not item[0].lower().endswith('direct_url.json') and "
        f"not item[0].startswith('proxy_toggle-{release}.dist-info')]\n"
        f"a.datas.append(({f'proxy_toggle-{release}.dist-info/METADATA'!r}, "
        f"{str(metadata)!r}, 'DATA'))\n"
    )
    spec.write_text(before + data_filter + marker + after, encoding="utf-8")
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--workpath",
            str(work / "work"),
            "--distpath",
            str(work / "candidate"),
            str(spec),
        ],
        cwd=ROOT,
        check=True,
    )
    candidate = work / "candidate/ProxyToggle.exe"
    inspect(candidate, release)
    digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
    dist.mkdir(parents=True, exist_ok=True)
    exe = dist / candidate.name
    candidate.replace(exe)
    exe.with_suffix(".exe.sha256").write_text(
        f"{digest}  {exe.name}\n", encoding="ascii"
    )
    print(f"{exe} ({exe.stat().st_size} bytes) SHA-256 {digest}")


if __name__ == "__main__":
    main()
