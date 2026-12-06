"""Coordinator-owned OS credential storage (Windows Credential Manager / DPAPI).

Supports both the legacy single-preset DeepSeek enrollment contract (when
flexible_providers=False) and DSH-style free multi-provider API key storage,
rotation, and removal (when flexible_providers=True) without ever persisting
plaintext secrets to SQLite or JSON.
"""
from contextlib import suppress
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import threading
from uuid import uuid4

from .schemas import ApiError, no_redirected_parents, public_text

MANAGED_REF = 'managed_deepseek'
MANAGED_ENV = 'AXIS_EVO_WEB_DEEPSEEK_API_KEY'
LOCAL_NO_AUTH_REF = 'local_no_auth'
DEEPSEEK_ENDPOINT = 'https://api.deepseek.com/chat/completions'
_ALIAS_RE = re.compile(r'[A-Za-z][A-Za-z0-9._-]{0,63}\Z')
_SLUG_RE = re.compile(r'[^a-z0-9]+')
_LOCK = threading.RLock()
_OWNERS = {}


def validate_credential_recipient(alias, config, protocol, endpoint, *, stored=False):
    if getattr(config, 'flexible_providers', False):
        return
    if stored:
        # Immutable historical identity does not grant current network authority.
        if alias == MANAGED_REF and (protocol != 'deepseek-compatible' or endpoint != DEEPSEEK_ENDPOINT):
            raise ValueError('Invalid stored managed credential recipient')
        return
    # Bind the resolved environment too: another alias cannot bypass the rule.
    env = config.credentials.get(alias)
    if alias == MANAGED_REF or type(env) is str and env.upper() == MANAGED_ENV:
        if (alias != MANAGED_REF or config.credentials.get(alias) != MANAGED_ENV
                or protocol != 'deepseek-compatible' or endpoint != DEEPSEEK_ENDPOINT):
            raise ValueError('Managed credential recipient mismatch')


def _key(value):
    if type(value) is not str or not 8 <= len(value) <= 4096 or any(not 33 <= ord(c) <= 126 for c in value):
        raise ApiError('INVALID_API_KEY', 'A bounded nonblank API key is required.', 400)
    return value


def _windows_backend():
    if os.name != 'nt':
        return None
    try:
        from keyring.backends.Windows import WinVaultKeyring
        backend = WinVaultKeyring()
        if backend.priority <= 0:
            return None
        return backend
    except Exception:
        return None


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [('cbData', wintypes.DWORD), ('pbData', ctypes.POINTER(ctypes.c_char))]


class _WindowsDpapiBackend:
    """Per-user Windows DPAPI fallback when WinVaultKeyring is unavailable."""

    def __init__(self, vault_dir: Path):
        self._dir = vault_dir
        self._crypt32 = ctypes.windll.crypt32
        self._kernel32 = ctypes.windll.kernel32
        self._kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        self._kernel32.LocalFree.restype = ctypes.c_void_p

    def _path(self, service: str, username: str) -> Path:
        digest = hashlib.sha256(f'{service}\0{username}'.encode('utf-8')).hexdigest()
        return self._dir / f'{digest}.dpapi'

    def set_password(self, service: str, username: str, password: str) -> None:
        raw = password.encode('utf-8')
        buf = ctypes.create_string_buffer(raw, len(raw))
        blob_in = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        blob_out = _DATA_BLOB()
        ok = self._crypt32.CryptProtectData(
            ctypes.byref(blob_in), None, None, None, None, 0x01, ctypes.byref(blob_out)
        )
        if not ok:
            raise OSError('DPAPI CryptProtectData failed')
        try:
            encrypted = ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            self._kernel32.LocalFree(blob_out.pbData)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._path(service, username).write_bytes(encrypted)

    def get_password(self, service: str, username: str) -> str | None:
        path = self._path(service, username)
        if not path.exists():
            return None
        encrypted = path.read_bytes()
        if not encrypted:
            return None
        buf = ctypes.create_string_buffer(encrypted, len(encrypted))
        blob_in = _DATA_BLOB(len(encrypted), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        blob_out = _DATA_BLOB()
        ok = self._crypt32.CryptUnprotectData(
            ctypes.byref(blob_in), None, None, None, None, 0x01, ctypes.byref(blob_out)
        )
        if not ok:
            raise OSError('DPAPI CryptUnprotectData failed')
        try:
            plain = ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            self._kernel32.LocalFree(blob_out.pbData)
        return plain.decode('utf-8')

    def delete_password(self, service: str, username: str) -> None:
        path = self._path(service, username)
        if path.exists():
            path.unlink()


def _user_env_name(alias: str) -> str:
    digest = hashlib.sha256(alias.encode('utf-8')).hexdigest()[:16].upper()
    return f'AXIS_EVO_USER_KEY_{digest}'


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


@dataclass(frozen=True)
class _PreparedKey:
    alias: str
    env: str
    label: str
    host: str
    value: str = field(repr=False)
    previous: dict | None = field(repr=False)


class BackendCredentials:
    """Only the trusted CLI owns an instance, including construction failure cleanup."""

    def __init__(self, config, *, backend=None):
        self.config = config
        self._flexible = bool(getattr(config, 'flexible_providers', False))
        self._closed = False
        self._owned_value = None
        self._reserved = False
        self._user_refs: dict[str, dict] = {}
        self._owned_user_envs: dict[str, str] = {}
        self._storage_label = 'UNAVAILABLE'

        if backend is not None:
            self._backend = backend
            self._storage_label = 'WINDOWS_CREDENTIAL_MANAGER'
        else:
            win_ring = _windows_backend()
            if win_ring is not None:
                self._backend = win_ring
                self._storage_label = 'WINDOWS_CREDENTIAL_MANAGER'
            elif self._flexible and os.name == 'nt':
                self._backend = _WindowsDpapiBackend(config.data_dir / 'credentials_dpapi')
                self._storage_label = 'WINDOWS_DPAPI'
            else:
                self._backend = None

        no_redirected_parents(config.data_dir)
        scope = os.path.normcase(str(config.data_dir.resolve(strict=False)))
        self._service = 'Axis-Evo Web/' + hashlib.sha256(scope.encode('utf-8')).hexdigest()
        self._index_path = config.data_dir / 'credential_index.json'

        self._eligible = DEEPSEEK_ENDPOINT in config.endpoints
        if any(alias != MANAGED_REF and env.upper() == MANAGED_ENV for alias, env in config.credentials.items()):
            raise ApiError('CREDENTIAL_SCOPE_CONFLICT', 'The managed credential reference conflicts with administrator configuration.', 409)
        if MANAGED_REF in config.credentials and config.credentials[MANAGED_REF] != MANAGED_ENV:
            raise ApiError('CREDENTIAL_SCOPE_CONFLICT', 'The managed credential reference is reserved.', 409)

        if self._eligible and (len(config.credentials) < 16 or MANAGED_REF in config.credentials):
            self.config = replace(config, credentials={**dict(config.credentials), MANAGED_REF: MANAGED_ENV})
            with _LOCK:
                if MANAGED_ENV in _OWNERS or MANAGED_ENV in os.environ:
                    raise ApiError('CREDENTIAL_SCOPE_CONFLICT', 'Another credential owner already occupies this backend process.', 409)
                _OWNERS[MANAGED_ENV] = self
                self._reserved = True
                try:
                    stored = self._read()
                    if stored is not None:
                        self._install(stored)
                except BaseException:
                    self.close()
                    raise
        else:
            self._eligible = False

        if self._flexible:
            self._hydrate_user_refs()

    def _hydrate_user_refs(self):
        with _LOCK:
            if not self._index_path.exists():
                return
            try:
                raw = json.loads(self._index_path.read_text(encoding='utf-8'))
                if type(raw) is not dict:
                    return
            except (OSError, ValueError):
                return
            for alias, meta in raw.items():
                if type(alias) is not str or not _ALIAS_RE.fullmatch(alias) or type(meta) is not dict:
                    continue
                env = _user_env_name(alias)
                self._user_refs[alias] = {
                    'env': env,
                    'label': str(meta.get('label') or alias)[:80],
                    'host': str(meta.get('host') or '')[:120],
                    'updatedAt': str(meta.get('updatedAt') or ''),
                }
                if self._backend is None:
                    continue
                try:
                    secret = self._backend.get_password(self._service, alias)
                except Exception:
                    secret = None
                if secret:
                    os.environ[env] = secret
                    self._owned_user_envs[env] = secret

    def _persist_index(self, refs):
        payload = {
            alias: {
                'label': meta.get('label', alias),
                'host': meta.get('host', ''),
                'updatedAt': meta.get('updatedAt', ''),
            }
            for alias, meta in refs.items()
        }
        temporary = None
        try:
            self._index_path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile('w', encoding='utf-8', dir=self._index_path.parent,
                                    prefix='.credential-index-', delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(payload, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(self._index_path)
        except OSError as error:
            raise ApiError('CREDENTIAL_STORE_UNAVAILABLE', 'Credential metadata could not be saved.', 503) from error
        finally:
            if temporary is not None:
                with suppress(OSError):
                    temporary.unlink(missing_ok=True)

    def live_credentials(self) -> dict[str, str]:
        with _LOCK:
            merged = dict(self.config.credentials)
            for alias, meta in self._user_refs.items():
                merged[alias] = meta['env']
            return merged

    def resolve_secret(self, alias: str) -> str | None:
        with _LOCK:
            env = self.live_credentials().get(alias)
            return os.environ.get(env) if env else None

    def list_user_refs(self) -> list[dict]:
        with _LOCK:
            items = []
            for alias, meta in self._user_refs.items():
                env = meta['env']
                val = os.environ.get(env)
                configured = bool(val and val.strip() and all(33 <= ord(c) <= 126 for c in val))
                items.append({
                    'id': alias,
                    'configured': configured,
                    'label': meta.get('label', alias),
                    'host': meta.get('host', ''),
                })
            return items

    def _require_user_vault(self):
        if not self._flexible:
            raise ApiError('CREDENTIAL_POLICY', 'Flexible credential storage is disabled.', 403)
        if self._closed or self._backend is None:
            raise ApiError('CREDENTIAL_STORE_UNAVAILABLE', 'Secure credential storage is unavailable.', 503)

    def _require_available_alias(self, alias):
        if type(alias) is not str or not _ALIAS_RE.fullmatch(alias):
            raise ApiError('INVALID_CREDENTIAL_REF', 'Invalid credential reference name.', 400)
        identity = alias.lower()  # Windows credential targets are case-insensitive.
        reserved = (LOCAL_NO_AUTH_REF, MANAGED_REF, *self.config.credentials)
        if (any(ref.lower() == identity for ref in reserved)
                or any(ref != alias and ref.lower() == identity for ref in self._user_refs)):
            raise ApiError('INVALID_CREDENTIAL_REF', 'Credential reference name is reserved or already in use.', 400)

    def _prepare_key(self, api_key, alias, label, host):
        self._require_user_vault()
        value = _key(api_key)
        if alias is None:
            slug = _SLUG_RE.sub('_', (host or label or 'custom').lower()).strip('_')[:24] or 'custom'
            alias = f'key_{slug}_{uuid4().hex[:8]}'
            if alias in self._user_refs:
                raise ApiError('CREDENTIAL_REF_CHANGED', 'Credential reference is already in use. Retry.', 409)
        self._require_available_alias(alias)
        safe_label = public_text(label.strip(), 80) if label and label.strip() else alias
        safe_host = public_text(host.strip(), 120) if host and host.strip() else ''
        metadata = (label, host, alias, safe_label, safe_host)
        known = [value, *(os.environ.get(env) for env in self.live_credentials().values())]
        if any(secret and any(secret in item for item in metadata) for secret in known):
            raise ApiError('SENSITIVE_INPUT', 'Credential metadata contains a configured API key.', 400)
        return _PreparedKey(alias, _user_env_name(alias), safe_label, safe_host, value, self._user_refs.get(alias))

    def prepare_inline_key(self, api_key, *, preferred_alias, label, host):
        """Resolve the intended reference for profile validation without writing the vault."""
        with _LOCK:
            existing = preferred_alias if type(preferred_alias) is str and preferred_alias in self._user_refs else None
            return self._prepare_key(api_key, existing, label, host)

    def save_prepared_key(self, pending: _PreparedKey) -> dict:
        with _LOCK:
            self._require_user_vault()
            if self._user_refs.get(pending.alias) is not pending.previous:
                raise ApiError('CREDENTIAL_REF_CHANGED', 'The credential reference changed. Retry with the current reference.', 409)
            self._require_available_alias(pending.alias)
            try:
                self._backend.set_password(self._service, pending.alias, pending.value)
                verified = self._backend.get_password(self._service, pending.alias)
                if verified is None or not hmac.compare_digest(verified, pending.value):
                    raise ValueError('Storage verification failed')
            except Exception:
                raise ApiError('CREDENTIAL_STORE_UNAVAILABLE', 'Credential storage could not be confirmed.', 503) from None
            os.environ[pending.env] = pending.value
            self._owned_user_envs[pending.env] = pending.value
            self._user_refs[pending.alias] = {
                'env': pending.env,
                'label': pending.label,
                'host': pending.host,
                'updatedAt': _now_iso(),
            }
            self._persist_index(self._user_refs)
            return {
                'credentialRef': pending.alias,
                'configured': True,
                'storage': self._storage_label,
            }

    def save_key(self, api_key: str, *, alias: str | None = None, label: str = '', host: str = '') -> dict:
        with _LOCK:
            return self.save_prepared_key(self._prepare_key(api_key, alias, label, host))

    def save_user_credential(self, body: dict) -> dict:
        if type(body) is not dict or 'apiKey' not in body:
            raise ApiError('INVALID_CREDENTIAL_ENROLLMENT', 'An API key is required.', 400)
        allowed = {'apiKey', 'credentialRef', 'label', 'host'}
        if not body.keys() <= allowed:
            raise ApiError('INVALID_CREDENTIAL_ENROLLMENT', 'Unexpected credential fields.', 400)
        return self.save_key(
            body['apiKey'],
            alias=body.get('credentialRef') or None,
            label=str(body.get('label') or ''),
            host=str(body.get('host') or ''),
        )

    def delete_user_credential(self, body: dict) -> dict:
        if not self._flexible:
            raise ApiError('CREDENTIAL_POLICY', 'Flexible credential storage is disabled.', 403)
        if type(body) is not dict or body.keys() != {'credentialRef'}:
            raise ApiError('INVALID_CREDENTIAL_REF', 'Specify the credentialRef to clear.', 400)
        alias = body['credentialRef']
        if type(alias) is not str or not _ALIAS_RE.fullmatch(alias):
            raise ApiError('INVALID_CREDENTIAL_REF', 'Invalid credential reference name.', 400)
        with _LOCK:
            meta = self._user_refs.get(alias)
            if meta is None:
                return {'credentialRef': alias, 'deleted': False}
            if self._closed or self._backend is None:
                raise ApiError('CREDENTIAL_STORE_UNAVAILABLE', 'Secure credential storage is unavailable.', 503)
            try:
                if self._backend.get_password(self._service, alias) is not None:
                    self._backend.delete_password(self._service, alias)
                if self._backend.get_password(self._service, alias) is not None:
                    raise ValueError('Credential deletion was not confirmed')
            except Exception as error:
                raise ApiError('CREDENTIAL_STORE_UNAVAILABLE', 'Credential deletion could not be confirmed.', 503) from error
            env = meta['env']
            if os.environ.get(env) == self._owned_user_envs.pop(env, None):
                os.environ.pop(env, None)
            # Fence prepared rotations even when the index update needs a retry.
            self._user_refs[alias] = dict(meta)
            remaining = {ref: info for ref, info in self._user_refs.items() if ref != alias}
            self._persist_index(remaining)
            self._user_refs = remaining
            return {'credentialRef': alias, 'deleted': True}

    def _read(self):
        if self._backend is None:
            return None
        try:
            value = self._backend.get_password(self._service, MANAGED_REF)
            return _key(value) if value is not None else None
        except Exception:
            raise ApiError('CREDENTIAL_STORE_UNAVAILABLE', 'The operating-system credential store is unavailable.', 503) from None

    def _install(self, value):
        if MANAGED_ENV in os.environ and os.environ[MANAGED_ENV] != self._owned_value:
            raise ApiError('CREDENTIAL_SCOPE_CONFLICT', 'The backend environment changed outside its credential owner.', 409)
        os.environ[MANAGED_ENV] = value
        self._owned_value = value

    def describe(self):
        with _LOCK:
            enabled = (self._eligible or self._flexible) and self._backend is not None and not self._closed
            return {
                'available': enabled,
                'storage': self._storage_label if enabled else 'UNAVAILABLE',
                'flexible': self._flexible,
                'presets': [{
                    'id': 'deepseek',
                    'name': 'DeepSeek',
                    'protocol': 'deepseek-compatible',
                    'endpoint': DEEPSEEK_ENDPOINT,
                    'credentialRef': MANAGED_REF,
                    'models': ['deepseek-flash', 'deepseek-v4-pro'],
                }] if self._eligible else [],
            }

    def enroll(self, body):
        if type(body) is not dict or body.keys() != {'presetId', 'apiKey'} or body.get('presetId') != 'deepseek':
            raise ApiError('INVALID_CREDENTIAL_ENROLLMENT', 'Choose an explicitly supported provider.', 400)
        value = _key(body['apiKey'])
        with _LOCK:
            if self._closed or not self._eligible or self._backend is None:
                raise ApiError('CREDENTIAL_STORE_UNAVAILABLE', 'Secure credential enrollment is unavailable.', 503)
            stored = self._read()
            if not self._flexible:
                if stored is not None and not hmac.compare_digest(stored, value):
                    raise ApiError('CREDENTIAL_REPLACEMENT_REJECTED', 'A different key is already configured; no credential was replaced.', 409)
                if self._owned_value is not None and not hmac.compare_digest(self._owned_value, value):
                    raise ApiError('CREDENTIAL_REPLACEMENT_REJECTED', 'A different key is already configured.', 409)
            try:
                if stored is None or not hmac.compare_digest(stored, value):
                    self._backend.set_password(self._service, MANAGED_REF, value)
                verified = self._read()
                if verified is None or not hmac.compare_digest(verified, value):
                    raise ValueError('Storage verification failed')
                self._install(value)
            except Exception:
                # OS storage and RAM are distinct resources, not a SQLite transaction.
                raise ApiError('CREDENTIAL_STORE_UNAVAILABLE', 'Credential storage could not be confirmed.', 503) from None
            return {'presetId': 'deepseek', 'configured': True, 'storage': self._storage_label}

    def close(self):
        with _LOCK:
            self._closed = True
            if self._reserved and _OWNERS.get(MANAGED_ENV) is self:
                if self._owned_value is not None and os.environ.get(MANAGED_ENV) == self._owned_value:
                    del os.environ[MANAGED_ENV]
                del _OWNERS[MANAGED_ENV]
            for env, owned in list(self._owned_user_envs.items()):
                if os.environ.get(env) == owned:
                    os.environ.pop(env, None)
            self._owned_user_envs.clear()
            self._reserved = False
            self._owned_value = None
