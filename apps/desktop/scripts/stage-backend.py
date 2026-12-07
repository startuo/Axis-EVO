"""Stage the self-contained Python 3.13 runtime and Axis-Evo backend for Electron packaging."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.request import urlopen
from zipfile import ZipFile

PYTHON_URL = 'https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip'
PYTHON_SHA256 = '9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38'

SCRIPT_DIR = Path(__file__).resolve().parent
DESKTOP_ROOT = SCRIPT_DIR.parent
REPO_ROOT = DESKTOP_ROOT.parents[1]
STAGE_DIR = DESKTOP_ROOT / 'stage'


def read_release_version() -> str:
    meta_path = REPO_ROOT / 'web_api/release-meta.json'
    if meta_path.exists():
        meta = json.loads(meta_path.read_text(encoding='utf-8'))
        version = str(meta.get('version', '')).strip()
        if version:
            return version
    return '0.2.0-preview.1'


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def find_or_download_python() -> Path:
    candidates = [
        REPO_ROOT / '.local/downloads/python-3.13.17-embed-amd64.zip',
        REPO_ROOT / '.local/m9.5-build/downloads/python-3.13.17-embed-amd64.zip',
        REPO_ROOT / '.local/m10.1-build/downloads/python-3.13.17-embed-amd64.zip',
    ]
    for path in candidates:
        if path.exists() and sha256_file(path) == PYTHON_SHA256:
            return path
    target = REPO_ROOT / '.local/downloads/python-3.13.17-embed-amd64.zip'
    target.parent.mkdir(parents=True, exist_ok=True)
    with urlopen(PYTHON_URL, timeout=60) as resp:
        data = resp.read(32 * 1024 * 1024 + 1)
    if hashlib.sha256(data).hexdigest() != PYTHON_SHA256:
        raise RuntimeError('Embedded Python download failed SHA-256 verification')
    target.write_bytes(data)
    return target


def main() -> None:
    web_dist = REPO_ROOT / 'web/dist'
    if not (web_dist / 'index.html').exists():
        raise RuntimeError('Missing web/dist/index.html — run npm --prefix web run build first')

    if STAGE_DIR.exists():
        shutil.rmtree(STAGE_DIR)
    runtime_dir = STAGE_DIR / 'runtime'
    backend_dir = STAGE_DIR / 'app-backend'
    runtime_dir.mkdir(parents=True, exist_ok=True)
    backend_dir.mkdir(parents=True, exist_ok=True)

    # 1. 解压官方固定版本嵌入式 CPython 3.13.17
    py_zip = find_or_download_python()
    with ZipFile(py_zip) as zf:
        zf.extractall(runtime_dir)

    (runtime_dir / 'python313._pth').write_text(
        'python313.zip\n.\npackages\n../app-backend\n../app-backend/src\n',
        encoding='ascii',
    )

    # 2. 使用 uv 与固定哈希锁文件安装隔离依赖
    req_lock = REPO_ROOT / 'desktop/windows/requirements.lock'
    uv_bin = shutil.which('uv') or str(Path.home() / '.local/bin/uv.exe')
    subprocess.run(
        [
            uv_bin, 'pip', 'install',
            '--target', str(runtime_dir / 'packages'),
            '--python', str(runtime_dir / 'python.exe'),
            '--python-version', '3.13',
            '--python-platform', 'x86_64-pc-windows-msvc',
            '--only-binary', ':all:',
            '--require-hashes',
            '-r', str(req_lock),
        ],
        check=True,
    )

    # 3. 拷贝后端源码、冻结学术核心、原版 web/dist 与扩展资源
    ignore = shutil.ignore_patterns('tests', '__pycache__', '*.pyc', '*.pyo', '.pytest_cache')
    for rel in ('src/axis_evo', 'web_api', 'examples', 'web/dist', 'browser/edge-extension'):
        src = REPO_ROOT / rel
        if src.exists():
            shutil.copytree(src, backend_dir / rel, ignore=ignore)

    for rel_file in ('THIRD_PARTY_NOTICES.md',):
        src = REPO_ROOT / rel_file
        if src.exists():
            shutil.copy2(src, backend_dir / rel_file)

    frontend = backend_dir / 'web/dist'
    manifest = {
        'product': 'Axis-Evo',
        'version': read_release_version(),
        'frontendFiles': [
            f.relative_to(frontend).as_posix()
            for f in sorted(frontend.rglob('*'))
            if f.is_file()
        ],
    }
    (backend_dir / 'install-manifest.json').write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + '\n',
        encoding='utf-8',
    )

    # 4. 校验打包后的嵌入式解释器能独立导入后端并访问 Windows 凭据管理器
    clean_env = {k: v for k, v in os.environ.items() if k.upper() != 'PYTHONPATH'}
    subprocess.run(
        [
            str(runtime_dir / 'python.exe'), '-B', '-X', 'utf8', '-c',
            'from web_api.provider_credentials import _windows_backend; '
            'from examples import windows_preview; '
            'import axis_evo; '
            'assert _windows_backend() is not None; '
            'print("STAGED_STANDALONE_RUNTIME_OK")',
        ],
        cwd=str(STAGE_DIR),
        env=clean_env,
        check=True,
    )
    print(f'Staged standalone runtime and backend into {STAGE_DIR}')


if __name__ == '__main__':
    main()
