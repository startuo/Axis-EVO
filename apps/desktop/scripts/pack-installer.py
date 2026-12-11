"""Build Axis-Evo Setup.exe (modern branded SFX installer) + portable ZIP + SHA256SUMS.txt."""
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

TRAILER_MAGIC = b'AXSFX002'

SCRIPT_DIR = Path(__file__).resolve().parent
DESKTOP_ROOT = SCRIPT_DIR.parent
REPO_ROOT = DESKTOP_ROOT.parents[1]
UNPACKED_DIR = DESKTOP_ROOT / 'release/win-unpacked'
OUT_DIR = DESKTOP_ROOT / 'release/installer'

sys.path.insert(0, str(REPO_ROOT))
from web_api.release_meta import CONTAINER_VERSION, INSTALLER_NAME, RELEASE, RELEASE_META_PATH

VERSION = RELEASE['version']
PE_VERSION = '.'.join(map(str, RELEASE['versionTuple']))
PORTABLE_NAME = f'Axis-Evo-{CONTAINER_VERSION}-win-x64-portable.zip'


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def build_zip(src_dir: Path, dst_zip: Path, *, root_prefix: str = '') -> None:
    with ZipFile(dst_zip, 'w', compression=ZIP_DEFLATED, compresslevel=6) as zf:
        for item in sorted(src_dir.rglob('*')):
            if not item.is_file():
                continue
            rel = item.relative_to(src_dir).as_posix()
            arcname = f'{root_prefix}/{rel}' if root_prefix else rel
            zf.write(item, arcname)
    with ZipFile(dst_zip) as zf:
        bad = zf.testzip()
        if bad is not None:
            raise RuntimeError(f'Corrupt zip entry: {bad}')


def compile_stub(stub_exe: Path, version_cs: Path) -> None:
    csc = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
    if not csc.exists():
        raise RuntimeError(f'Missing .NET Framework 4.8 C# compiler at {csc}')
    sources = (DESKTOP_ROOT / 'installer/AxisSetup.cs', DESKTOP_ROOT / 'installer/InstallOwnership.cs',
               REPO_ROOT / 'desktop/windows/InstallPaths.cs')
    icon = DESKTOP_ROOT / 'dist/axis.ico'
    mark = REPO_ROOT / 'web/public/axis-mark-light.png'
    wordmark = REPO_ROOT / 'web/public/axis-wordmark.png'
    for req in (*sources, icon, mark, wordmark):
        if not req.exists():
            raise RuntimeError(f'Missing installer build asset: {req}')

    version_cs.write_text(
        'using System.Reflection;\n'
        '[assembly: AssemblyTitle("Axis-Evo Setup")]\n'
        '[assembly: AssemblyProduct("Axis-Evo")]\n'
        '[assembly: AssemblyCompany("Axis-Evo")]\n'
        f'[assembly: AssemblyVersion("{PE_VERSION}")]\n'
        f'[assembly: AssemblyFileVersion("{PE_VERSION}")]\n'
        f'[assembly: AssemblyInformationalVersion({json.dumps(VERSION)})]\n',
        encoding='utf-8',
    )

    cmd = [
        str(csc),
        '/nologo',
        '/optimize+',
        '/target:winexe',
        '/platform:x64',
        f'/win32icon:{icon}',
        f'/out:{stub_exe}',
        '/r:System.dll',
        '/r:System.Core.dll',
        '/r:System.Drawing.dll',
        '/r:System.Windows.Forms.dll',
        '/r:System.IO.Compression.dll',
        '/r:System.IO.Compression.FileSystem.dll',
        '/r:Microsoft.CSharp.dll',
        f'/resource:{mark},axis-mark-light.png',
        f'/resource:{wordmark},axis-wordmark.png',
        *map(str, sources),
        str(version_cs),
    ]
    subprocess.run(cmd, check=True)


def main() -> None:
    if not (UNPACKED_DIR / 'Axis-Evo.exe').exists():
        raise RuntimeError(f'Missing unpacked Electron app at {UNPACKED_DIR}; run pnpm --filter @axis/desktop pack:win first')
    bundled_backend = UNPACKED_DIR / 'resources/app-backend'
    bundled_release = bundled_backend / 'web_api/release-meta.json'
    if not bundled_release.is_file() or bundled_release.read_bytes() != RELEASE_META_PATH.read_bytes():
        raise RuntimeError('The unpacked app uses different release metadata. Run pack:win again.')
    manifest = json.loads((bundled_backend / 'install-manifest.json').read_text(encoding='utf-8'))
    if manifest.get('version') != VERSION or manifest.get('electronAppSha256') != sha256_file(UNPACKED_DIR / 'resources/app.asar'):
        raise RuntimeError('The unpacked app failed release verification. Run pack:win again.')

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    setup_path = OUT_DIR / INSTALLER_NAME
    portable_path = OUT_DIR / PORTABLE_NAME

    with tempfile.TemporaryDirectory(prefix='axis-setup-build-') as tmp:
        tmp_dir = Path(tmp)
        stub_exe = tmp_dir / 'AxisSetupStub.exe'
        version_cs = tmp_dir / 'AssemblyVersion.g.cs'
        payload_zip = tmp_dir / 'payload.zip'

        print(f'1/4 Compiling modern Axis-Evo {VERSION} Setup stub (.NET 4.8 x64, official Axis icon & brand assets)...', flush=True)
        compile_stub(stub_exe, version_cs)
        stub_bytes = stub_exe.read_bytes()
        print(f'    Stub size: {len(stub_bytes) / 1024:.1f} KB', flush=True)

        print('2/4 Compressing standalone Electron + Python 3.13 + original web/dist payload...', flush=True)
        build_zip(UNPACKED_DIR, payload_zip)
        payload_len = payload_zip.stat().st_size
        payload_sha = hashlib.sha256()
        with payload_zip.open('rb') as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                payload_sha.update(chunk)
        print(f'    Payload ZIP size: {payload_len / 1024 / 1024:.2f} MB', flush=True)

        print(f'3/4 Assembling self-verifying {INSTALLER_NAME}...', flush=True)
        offset = len(stub_bytes)
        trailer = struct.pack('<QQ', offset, payload_len) + payload_sha.digest() + TRAILER_MAGIC
        assert len(trailer) == 56
        with setup_path.open('wb') as out:
            out.write(stub_bytes)
            with payload_zip.open('rb') as src:
                for chunk in iter(lambda: src.read(1024 * 1024), b''):
                    out.write(chunk)
            out.write(trailer)

        print(f'4/4 Building portable archive {PORTABLE_NAME} and SHA256SUMS.txt...', flush=True)
        build_zip(UNPACKED_DIR, portable_path, root_prefix=f'Axis-Evo-{CONTAINER_VERSION}')

    lines = []
    for artifact in (setup_path, portable_path):
        digest = sha256_file(artifact)
        lines.append(f'{digest}  {artifact.name}')
        print(f'    {artifact.name}: {artifact.stat().st_size / 1024 / 1024:.2f} MB  sha256={digest}', flush=True)

    (OUT_DIR / 'SHA256SUMS.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print(f'Installer deliverables ready at: {OUT_DIR}', flush=True)


if __name__ == '__main__':
    main()
