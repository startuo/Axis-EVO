"""The installer publisher and the desktop client share this wire contract."""
from datetime import datetime, timezone
from enum import Enum
import hashlib
import json
import re
from struct import Struct

from .release_meta import (FINAL_RELEASE_NUMBER, RELEASE, RELEASES, installer_name,
                           matches_version_tuple, version_tuple)
from .schemas import ApiError, strict_json


_MAX_FEED_BYTES = 64 * 1024
_TEXT_FIELDS = {'version', 'channel', 'installerName', 'installerUrl', 'sha256', 'releaseNotes', 'publishedAt'}
_FIELDS = _TEXT_FIELDS | {'versionTuple', 'sizeBytes', 'minMemorySchemaVersion'}
_SFX_TRAILER = Struct('<QQ32s8s')
_SFX_MAGIC = b'AXSFX002'


def sfx_trailer(offset, size, digest):
    return _SFX_TRAILER.pack(offset, size, digest, _SFX_MAGIC)


def _valid_sfx(stream, trailer, size):
    if len(trailer) != _SFX_TRAILER.size:
        return False
    offset, length, digest, magic = _SFX_TRAILER.unpack(trailer)
    if magic != _SFX_MAGIC or offset < 2 or length < 4 or offset + length + len(trailer) != size:
        return False
    stream.seek(0)
    if stream.read(2) != b'MZ':
        return False
    stream.seek(offset)
    signature = stream.read(4)
    if signature != b'PK\x03\x04':
        return False
    payload = hashlib.sha256(signature)
    remaining = length - len(signature)
    while remaining:
        block = stream.read(min(1024 * 1024, remaining))
        if not block:
            return False
        remaining -= len(block)
        payload.update(block)
    return payload.digest() == digest


def _channel_allowed(channel, parsed):
    if channel == 'stable':
        return RELEASE['channel'] in ('preview', 'stable') and parsed[3] == FINAL_RELEASE_NUMBER
    return channel == RELEASE['channel']


class UpdateFeed(Enum):
    NSIS = 'latest.json', 128 * 1024**2
    SFX = 'latest-sfx.json', 256 * 1024**2

    def __init__(self, filename, max_bytes):
        self.filename = filename
        self.max_bytes = max_bytes

    def _valid(self, value):
        if type(value) is not dict:
            return False
        fields = _FIELDS
        if self is UpdateFeed.SFX:
            fields = fields | {'installerFormat'}
            if value.get('installerFormat') != 'sfx':
                return False
        if value.keys() != fields or any(type(value[key]) is not str for key in _TEXT_FIELDS):
            return False
        parsed = version_tuple(value['version'])
        return (parsed is not None and _channel_allowed(value['channel'], parsed)
                and matches_version_tuple(value['versionTuple'], parsed)
                and value['installerName'] == installer_name(value['version'])
                and re.fullmatch('[a-f0-9]{64}', value['sha256'])
                and type(value['sizeBytes']) is int and 0 < value['sizeBytes'] <= self.max_bytes
                and type(value['minMemorySchemaVersion']) is int and 1 <= value['minMemorySchemaVersion'] <= 65535
                and len(value['releaseNotes']) <= 8192 and len(value['publishedAt']) <= 40
                and datetime.fromisoformat(value['publishedAt']).tzinfo is not None)

    def read(self, stream):
        raw = stream.read(_MAX_FEED_BYTES + 1)
        try:
            value = strict_json(raw, _MAX_FEED_BYTES)
            if self._valid(value):
                return value
        except (ValueError, RecursionError):
            pass
        raise ApiError('UPDATER_MANIFEST_INVALID', '更新清单无效。', 422)

    def publish(self, installer, checksum):
        from .memory.schema import TARGET_SCHEMA_VERSION

        value = {
            'version': RELEASE['version'], 'versionTuple': RELEASE['versionTuple'], 'channel': RELEASE['channel'],
            'installerName': installer.name, 'installerUrl': f'{RELEASES}download/{RELEASE["tag"]}/{installer.name}',
            'sha256': checksum, 'sizeBytes': installer.stat().st_size, 'minMemorySchemaVersion': TARGET_SCHEMA_VERSION,
            'releaseNotes': RELEASE['releaseNotes'], 'publishedAt': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        }
        if self is UpdateFeed.SFX:
            value['installerFormat'] = 'sfx'
        content = (json.dumps(value, indent=2, ensure_ascii=False) + '\n').encode('utf-8')
        if len(content) > _MAX_FEED_BYTES or not self._valid(value):
            raise ValueError(f'{installer.name} cannot be published in {self.filename} (limit {self.max_bytes} bytes)')
        self.verify_format(installer, value['sizeBytes'])
        target = installer.with_name(self.filename)
        target.write_bytes(content)
        return target

    def verify_format(self, path, size):
        """Reject a mislabeled SFX even if the feed has a matching outer digest."""
        with path.open('rb') as stream:
            if size >= _SFX_TRAILER.size:
                stream.seek(-_SFX_TRAILER.size, 2)
            trailer = stream.read(_SFX_TRAILER.size)
            valid = (not trailer.endswith(_SFX_MAGIC) if self is UpdateFeed.NSIS
                     else _valid_sfx(stream, trailer, size))
        if not valid:
            raise ApiError('UPDATER_INTEGRITY_FAILED', '安装包格式或载荷校验失败。', 422)
