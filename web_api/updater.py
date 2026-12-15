"""Manual desktop update checks, verified transfer and local SQLite backups."""
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import ipaddress
import os
from pathlib import Path
import re
import sqlite3
import stat
from tempfile import NamedTemporaryFile, mkdtemp
from threading import Lock
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .release_meta import RELEASE, RELEASES, version_tuple
from .schemas import ApiError, no_redirected_parents, strict_json
from .update_feed import UpdateFeed

_RELEASES_API = 'https://api.github.com/repos/startuo/Axis-EVO/releases?per_page=10'
_MAX_API_BYTES = 256 * 1024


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


def _releases_api_url(url):
    parsed, port = _url(url)
    if (parsed.scheme != 'https' or port not in (None, 443)
            or parsed.hostname != 'api.github.com'
            or parsed.path != '/repos/startuo/Axis-EVO/releases'
            or parsed.query != 'per_page=10'):
        raise _fault('URL_REJECTED', '更新地址不在允许范围内。')


class _Redirect(HTTPRedirectHandler):
    def __init__(self, validate):
        self.validate = validate

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.validate(newurl)
        return super().redirect_request(req,fp,code,msg,headers,newurl)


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


@dataclass(frozen=True)
class _UpdateState:
    offer: dict | None = None
    downloaded: bool = False
    pending: bool = False


class DesktopUpdater:
    def __init__(self, state, launch_update, *, feed_url=None, installed_version=None, feed=UpdateFeed.NSIS):
        self.state = _checked(Path(state).absolute())
        self.updates = self.state / 'updates'
        if feed is UpdateFeed.SFX:
            # NSIS reads updates/<name> directly. Both hosts may share the same profile.
            self.updates /= 'sfx'
        self.feed = feed
        self.signal = launch_update
        installed_tuple = version_tuple(installed_version)
        self.installed_version = installed_version if installed_tuple is not None else RELEASE['version']
        self.installed_tuple = installed_tuple or tuple(RELEASE['versionTuple'])
        self.feed_dir = None
        self.feed_url = RELEASES + 'latest/download/' + feed.filename
        self.local_origin = None
        self.local_directory = None
        if feed_url:
            if feed_url.startswith(('http://','https://')):
                url, port = _url(feed_url)
                try:
                    loopback = ipaddress.ip_address(url.hostname).is_loopback
                except ValueError:
                    loopback = False
                if not loopback or url.query or not url.path.endswith(('/' + feed.filename, '/' + UpdateFeed.NSIS.filename)):
                    raise _fault('URL_REJECTED','离线 Feed 必须是回路地址或本地目录。')
                self.local_origin = (url.scheme,url.hostname,port)
                self.local_directory = url.path.rsplit('/',1)[0]
                # Older AXIS_FEED_URL values name latest.json. Only use their directory.
                self.feed_url = feed_url.rsplit('/', 1)[0] + '/' + feed.filename
            else:
                folder = Path(feed_url)
                if not folder.is_absolute() or str(folder).startswith(('//','\\\\')):
                    raise _fault('URL_REJECTED','离线 Feed 必须是回路地址或本地目录。')
                self.feed_dir = _checked(folder)
                if not self.feed_dir.is_dir():
                    raise _fault('URL_REJECTED','离线 Feed 目录不存在。')
        self._lock = Lock()
        self._state = _UpdateState()

    @property
    def pending(self):
        return self._state.pending

    @property
    def apply_supported(self):
        return self.signal is not None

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

    def _discover_remote_feed_url(self):
        # GitHub's /releases/latest skips pre-releases; preview clients discover via the releases list API.
        _releases_api_url(_RELEASES_API)
        redirect = _Redirect(_releases_api_url)
        opener = build_opener(redirect)
        headers = {
            'User-Agent': 'Axis-Evo-Updater/1',
            'Accept': 'application/vnd.github+json',
            'X-GitHub-Api-Version': '2022-11-28',
            'Accept-Encoding': 'identity',
        }
        try:
            with opener.open(Request(_RELEASES_API, headers=headers), timeout=15) as stream:
                raw = stream.read(_MAX_API_BYTES + 1)
            releases = strict_json(raw, _MAX_API_BYTES)
        except (OSError, URLError, ValueError, RecursionError, ApiError):
            return None
        if type(releases) is not list:
            return None
        allow_prerelease = RELEASE['channel'] == 'preview'
        for entry in releases:
            if type(entry) is not dict or entry.get('draft'):
                continue
            if entry.get('prerelease') and not allow_prerelease:
                continue
            assets = entry.get('assets')
            if type(assets) is not list:
                continue
            for asset in assets:
                if (type(asset) is not dict or asset.get('name') != self.feed.filename
                        or asset.get('state') not in (None, 'uploaded')):
                    continue
                url = asset.get('browser_download_url')
                if type(url) is not str:
                    continue
                try:
                    _release_url(url, self.feed.filename)
                except ApiError:
                    continue
                return url
        return None

    def _resolve_check_url(self):
        if self.feed_dir or self.local_origin:
            return self.feed_url
        if RELEASE['channel'] == 'preview':
            return self._discover_remote_feed_url() or self.feed_url
        return self.feed_url

    def status(self):
        # A status poll must not wait on the network or mix two different offers.
        state = self._state
        offer = state.offer
        result = {'enabled': True, 'currentVersion': self.installed_version, 'currentVersionTuple': list(self.installed_tuple),
                  'applySupported': self.apply_supported, 'available': offer is not None,
                  'downloaded': state.downloaded, 'pending': state.pending,
                  'release': ({key: offer[key] for key in ('version', 'sizeBytes', 'releaseNotes', 'publishedAt')}
                              if offer else None)}
        if state.downloaded and not self.apply_supported:
            result['installerPath'] = str(self.updates / offer['installerName'])
        return result

    def _download(self, offer, target):
        _checked(self.updates).mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        count = 0
        output = NamedTemporaryFile('wb', dir=self.updates, suffix='.part', delete=False)
        partial = Path(output.name)
        try:
            with output, self._open(offer['installerUrl'], offer['installerName']) as incoming:
                while payload := incoming.read(256 * 1024):
                    count += len(payload)
                    if count > offer['sizeBytes']:
                        raise _fault('INTEGRITY_FAILED', '安装包大小或 SHA-256 校验失败。', 422)
                    digest.update(payload)
                    output.write(payload)
                output.flush()
                os.fsync(output.fileno())
            if count != offer['sizeBytes'] or digest.hexdigest() != offer['sha256']:
                raise _fault('INTEGRITY_FAILED', '安装包大小或 SHA-256 校验失败。', 422)
            self.feed.verify_format(_checked(partial), count)
            _checked(partial).replace(_checked(target))
        finally:
            partial.unlink(missing_ok=True)

    def perform(self, action):
        if action == 'apply' and not self.apply_supported:
            raise _fault('HOST_UNAVAILABLE', '当前桌面端不支持自动安装。')
        with self._lock:
            if self.pending:
                raise _fault('APPLY_PENDING','更新已准备重启。')
            if action == 'check':
                self._state = _UpdateState()
                check_url = self._resolve_check_url()
                with self._open(check_url, self.feed.filename) as stream:
                    offer = self.feed.read(stream)
                if not self.feed_dir:
                    self._validate_url(offer['installerUrl'],offer['installerName'])
                if tuple(offer['versionTuple']) > self.installed_tuple:
                    self._state = _UpdateState(offer)
                return self.status()
            offer = self._state.offer
            if not offer:
                raise _fault('CHECK_REQUIRED','请先检查可用更新。')
            target = _checked(self.updates / offer['installerName'])
            if action == 'download':
                self._state = _UpdateState(offer)
                self._download(offer, target)
                self._state = _UpdateState(offer, downloaded=True)
                return self.status()
            if action != 'apply' or not self._state.downloaded:
                raise _fault('DOWNLOAD_REQUIRED','请先下载并校验安装包。')
            try:
                _verify(target,offer)
            except FileNotFoundError as error:
                raise _fault('INTEGRITY_FAILED','已校验的安装包不存在。',422) from error
            backup = _backup_databases(self.state,offer['versionTuple'])
            self._state = _UpdateState(offer, downloaded=True, pending=True)
            return self.status() | backup

    def handoff(self):
        offer = self._state.offer
        self.signal(offer['installerName'], offer['sha256'])
