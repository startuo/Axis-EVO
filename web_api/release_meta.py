"""Build and runtime metadata shared by the desktop artifacts."""
import json
from pathlib import Path
import re


FINAL_RELEASE_NUMBER = 65535
_LEGACY_VERSIONS = {
    '0.1.0 Preview M9.5': (0, 1, 0, 95),
    '0.1.0 Preview M10': (0, 1, 0, 100),
    '0.1.0 Preview M10.1': (0, 1, 0, 101),
    '0.1.0 Preview M11': (0, 1, 0, 110),
    '0.1.0 Preview M12': (0, 1, 0, 120),
}
_NUMBER = r'(?:0|[1-9][0-9]{0,4})'
_BASE = rf'({_NUMBER})\.({_NUMBER})\.({_NUMBER})'
_VERSION = re.compile(rf'{_BASE}(?: Preview M[0-9]+(?:\.[0-9]+)?| Preview ({_NUMBER})|-preview\.({_NUMBER}))?\Z')


def version_tuple(value):
    if not isinstance(value, str) or not (match := _VERSION.fullmatch(value)):
        return None
    if value in _LEGACY_VERSIONS:
        return _LEGACY_VERSIONS[value]
    if ' Preview M' in value:
        return None
    base = tuple(map(int, match.groups()[:3]))
    serial = match[4] or match[5]
    if (any(part > FINAL_RELEASE_NUMBER for part in base)
            or serial is not None and not 1 <= int(serial) < FINAL_RELEASE_NUMBER):
        return None
    return (*base, FINAL_RELEASE_NUMBER if serial is None else int(serial))


def matches_version_tuple(parts, expected):
    return type(parts) is list and len(parts) == 4 and all(type(part) is int for part in parts) and tuple(parts) == expected


def installer_name(version):
    return f"Axis-Evo-{version.replace(' ', '-')}-Setup.exe"


RELEASE_META_PATH = Path(__file__).with_name('release-meta.json')
RELEASE = json.loads(RELEASE_META_PATH.read_text(encoding='utf-8'))
if not matches_version_tuple(RELEASE['versionTuple'], version_tuple(RELEASE['version'])):
    raise ValueError('Invalid version or versionTuple in web_api/release-meta.json')
RELEASES = 'https://github.com/startuo/Axis-EVO/releases/'
CONTAINER_VERSION = RELEASE['version'].replace(' ', '-')
INSTALLER_NAME = installer_name(RELEASE['version'])
MEMORY_ZIP_NAME = f'Axis-Memory-{CONTAINER_VERSION}-win-x64.zip'
