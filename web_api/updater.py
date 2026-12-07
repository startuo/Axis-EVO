"""Manual desktop update checks, verified transfer and local SQLite backups."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from tempfile import mkdtemp
from threading import RLock
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .release_meta import RELEASE, RELEASES
from .schemas import ApiError, no_redirected_parents, strict_json


MAX_INSTALLER_BYTES = 128 * 1024 * 1024
_MAX_FEED_BYTES = 64 * 1024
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
_INSTALLER = re.compile(
    rf'Axis-Evo-{_BASE}(?:-Preview-M[0-9]+(?:\.[0-9]+)?|-Preview-{_NUMBER}|-preview\.{_NUMBER})?-Setup\.exe\Z')
_FINAL = 65535


def _version_tuple(value):
    if not isinstance(value, str) or not (match := _VERSION.fullmatch(value)):
        return None
    if value in _LEGACY_VERSIONS:
        return _LEGACY_VERSIONS[value]
    if ' Preview M' in value:
        return None
    base = tuple(map(int, match.groups()[:3]))
    serial = match[4] or match[5]
    if any(part > _FINAL for part in base) or serial is not None and not 1 <= int(serial) < _FINAL:
        return None
    return (*base, _FINAL if serial is None else int(serial))


_HASH = re.compile(r'[a-f0-9]{64}\Z')
_FIELDS = {'version','versionTuple','channel','installerName','installerUrl','sha256','sizeBytes',
    'minMemorySchemaVersion','releaseNotes','publishedAt'}


def _fault(code, message, status=409):
    return ApiError('UPDATER_' + code, message, status)


def _checked(path):
    try:
        no_redirected_parents(path)
    except ValueError as error:
        raise _fault('PATH_REJECTED','更新路径包含重定向。') from error
    return path


def _url(url):
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except (TypeError, ValueError) as error:
        raise _fault('URL_REJECTED','更新地址不在允许范围内。') from error
    if (not parsed.hostname or parsed.username is not None or parsed.password is not None or parsed.fragment
            or any(ord(c) < 33 for c in url) or '\\' in url):
        raise _fault('URL_REJECTED','更新地址不在允许范围内。')
    return parsed, port


def _release_url(url, name, *, redirect=False):
    parsed, port = _url(url)
    repository = re.fullmatch(r'/startuo/Axis-EVO/releases/(?:latest/download|download/[A-Za-z0-9_.-]+)/' +
                              re.escape(name),parsed.path)
    if any(part in ('.','..') for part in parsed.path.split('/')):
        repository = None
    # An official download URL may redirect to GitHub's signed asset transport.
    asset = (redirect and parsed.hostname == 'release-assets.githubusercontent.com'
             and re.fullmatch(r'/github-production-release-asset/\d+/[A-Za-z0-9-]+',parsed.path)
             and bool(parsed.query))
    if (parsed.scheme != 'https' or port not in (None,443)
            or not (parsed.hostname == 'github.com' and repository and not parsed.query or asset)):
        raise _fault('URL_REJECTED','更新地址不在允许范围内。')


class _Redirect(HTTPRedirectHandler):
    def __init__(self, validate):
        self.validate = validate

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.validate(newurl)
        return super().redirect_request(req,fp,code,msg,headers,newurl)


def _channel_allowed(channel, version_tuple):
    if type(channel) is not str or version_tuple is None:
        return False
    if channel == 'stable':
        return RELEASE['channel'] in ('preview', 'stable') and version_tuple[3] == _FINAL
    return channel == RELEASE['channel']


def _manifest(raw):
    try:
        value = strict_json(raw, _MAX_FEED_BYTES)
        parsed = _version_tuple(value.get('version')) if type(value) is dict else None
        valid = (type(value) is dict and value.keys() == _FIELDS and
                 all(type(value[key]) is str for key in ('version','channel','installerName','installerUrl','sha256','releaseNotes','publishedAt')) and
                 _VERSION.fullmatch(value['version']) and _INSTALLER.fullmatch(value['installerName']) and
                 value['installerName'] == 'Axis-Evo-' + value['version'].replace(' ','-') + '-Setup.exe' and
                 _channel_allowed(value['channel'], parsed) and _HASH.fullmatch(value['sha256']) and
                 type(value['versionTuple']) is list and len(value['versionTuple']) == 4 and
                 all(type(part) is int and 0 <= part <= 65535 for part in value['versionTuple']) and
                 tuple(value['versionTuple']) == parsed and
                 type(value['sizeBytes']) is int and 0 < value['sizeBytes'] <= MAX_INSTALLER_BYTES and
                 type(value['minMemorySchemaVersion']) is int and 1 <= value['minMemorySchemaVersion'] <= 65535 and
                 len(value['releaseNotes']) <= 8192 and len(value['publishedAt']) <= 40)
        if valid and datetime.fromisoformat(value['publishedAt']).tzinfo is not None:
            return value
    except (ApiError, ValueError, TypeError):
        pass
    raise _fault('MANIFEST_INVALID','更新清单无效。',422)


def _verify(path, manifest):
    path = _checked(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size != manifest['sizeBytes']:
        raise _fault('INTEGRITY_FAILED','安装包大小或 SHA-256 校验失败。',422)
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream,'sha256').hexdigest()
    if digest != manifest['sha256']:
        raise _fault('INTEGRITY_FAILED','安装包大小或 SHA-256 校验失败。',422)


def _backup_databases(state, version_tuple):
    data = state / 'data'
    paths = [_checked(data / name) for name in ('agent.sqlite3', 'memory.sqlite3', 'runtime.sqlite3')]
    root = _checked(data / 'backups')
    root.mkdir(parents=True,exist_ok=True)
    suffix = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    name = 'pre-update-' + '.'.join(map(str,version_tuple)) + '-' + suffix
    temporary = Path(mkdtemp(prefix='.pre-update-', dir=_checked(root)))
    try:
        for path in paths:
            if not path.exists():
                continue
            for extension in ('-wal','-shm','-journal'):
                _checked(path.with_name(path.name + extension))
            with closing(sqlite3.connect(path.as_uri() + '?mode=ro',uri=True,timeout=5)) as source:
                with closing(sqlite3.connect(temporary / path.name)) as target:
                    source.backup(target)
                    if target.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                        raise _fault('BACKUP_FAILED','升级前数据库热备校验失败。')
        names = sorted(item.name for item in temporary.iterdir())
        if names:
            temporary.rename(_checked(root / name))
        return {'backupDirectory':name if names else None,'databases':names}
    except (OSError,sqlite3.Error) as error:
        raise _fault('BACKUP_FAILED','升级前数据库热备失败。') from error
    finally:
        if temporary.exists():
            for path in temporary.iterdir():
                _checked(path).unlink()
            temporary.rmdir()


class DesktopUpdater:
    def __init__(self, state, launch_update, *, feed_url=None, installed_version=None):
        self.state = _checked(Path(state).absolute())
        self.updates = self.state / 'updates'
        self.signal = launch_update
        installed_tuple = _version_tuple(installed_version)
        self.installed_version = installed_version if installed_tuple is not None else RELEASE['version']
        self.installed_tuple = installed_tuple or tuple(RELEASE['versionTuple'])
        self.feed_dir = None
        self.feed_url = RELEASES + 'latest/download/latest.json'
        self.local_origin = None
        self.local_directory = None
        if feed_url:
            if feed_url.startswith(('http://','https://')):
                url, port = _url(feed_url)
                try:
                    loopback = ipaddress.ip_address(url.hostname).is_loopback
                except ValueError:
                    loopback = False
                if not loopback or url.query or not url.path.endswith('/latest.json'):
                    raise _fault('URL_REJECTED','离线 Feed 必须是回路地址或本地目录。')
                self.local_origin = (url.scheme,url.hostname,port)
                self.local_directory = url.path.rsplit('/',1)[0]
                self.feed_url = feed_url
            else:
                folder = Path(feed_url)
                if not folder.is_absolute() or str(folder).startswith(('//','\\\\')):
                    raise _fault('URL_REJECTED','离线 Feed 必须是回路地址或本地目录。')
                self.feed_dir = _checked(folder)
                if not self.feed_dir.is_dir():
                    raise _fault('URL_REJECTED','离线 Feed 目录不存在。')
        self._lock = RLock()
        self.offer = None
        self.downloaded = False
        self.pending = False

    def _validate_url(self, url, name, *, redirect=False):
        if self.local_origin:
            parsed, port = _url(url)
            if ((parsed.scheme,parsed.hostname,port) != self.local_origin or parsed.query
                    or parsed.path != self.local_directory + '/' + name):
                raise _fault('URL_REJECTED','更新地址超出本地 Feed 边界。')
        else:
            _release_url(url,name,redirect=redirect)

    @contextmanager
    def _open(self, url, name):
        try:
            if self.feed_dir:
                with _checked(self.feed_dir / name).open('rb') as stream:
                    yield stream
            else:
                self._validate_url(url,name)
                redirect = _Redirect(lambda next_url:self._validate_url(next_url,name,redirect=True))
                opener = build_opener(ProxyHandler({}), redirect) if self.local_origin else build_opener(redirect)
                with opener.open(Request(url,headers={'User-Agent':'Axis-Evo-Updater/1','Accept-Encoding':'identity'}),timeout=15) as stream:
                    yield stream
        except (OSError, URLError) as error:
            raise _fault('FETCH_FAILED','无法读取更新源或安装包。',502) from error

    def status(self):
        return {'enabled':True,'currentVersion':self.installed_version,'currentVersionTuple':list(self.installed_tuple),
                'available':self.offer is not None,'downloaded':self.downloaded,'pending':self.pending,
                'release':({key:self.offer[key] for key in ('version','sizeBytes','releaseNotes','publishedAt')}
                           if self.offer else None)}

    def perform(self, action):
        with self._lock:
            if self.pending:
                raise _fault('APPLY_PENDING','更新已准备重启。')
            if action == 'check':
                self.offer = None
                self.downloaded = False
                with self._open(self.feed_url,'latest.json') as stream:
                    offer = _manifest(stream.read(_MAX_FEED_BYTES + 1))
                if not self.feed_dir:
                    self._validate_url(offer['installerUrl'],offer['installerName'])
                if tuple(offer['versionTuple']) > self.installed_tuple:
                    self.offer = offer
                return self.status()
            if not self.offer:
                raise _fault('CHECK_REQUIRED','请先检查可用更新。')
            offer = self.offer
            target = _checked(self.updates / offer['installerName'])
            if action == 'download':
                self.downloaded = False
                _checked(self.updates).mkdir(exist_ok=True)
                partial = _checked(target.with_suffix('.exe.part'))
                partial.unlink(missing_ok=True)
                digest = hashlib.sha256()
                count = 0
                try:
                    with self._open(offer['installerUrl'],offer['installerName']) as incoming, partial.open('xb') as output:
                        while payload := incoming.read(256 * 1024):
                            count += len(payload)
                            if count > offer['sizeBytes']:
                                raise _fault('INTEGRITY_FAILED','安装包大小或 SHA-256 校验失败。',422)
                            digest.update(payload)
                            output.write(payload)
                        output.flush()
                        os.fsync(output.fileno())
                    if count != offer['sizeBytes'] or digest.hexdigest() != offer['sha256']:
                        raise _fault('INTEGRITY_FAILED','安装包大小或 SHA-256 校验失败。',422)
                    _checked(partial).replace(target)
                finally:
                    partial.unlink(missing_ok=True)
                self.downloaded = True
                return self.status()
            if action != 'apply' or not self.downloaded:
                raise _fault('DOWNLOAD_REQUIRED','请先下载并校验安装包。')
            try:
                _verify(target,offer)
            except FileNotFoundError as error:
                raise _fault('INTEGRITY_FAILED','已校验的安装包不存在。',422) from error
            backup = _backup_databases(self.state,offer['versionTuple'])
            self.pending = True
            return self.status() | backup

    def handoff(self):
        self.signal(self.offer['installerName'],self.offer['sha256'])
