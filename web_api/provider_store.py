"""Immutable nonsecret provider revisions and restricted Core adapter reuse."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import hashlib
import http.client
import os
import re
import sqlite3
import time
from urllib.parse import urlsplit
from uuid import uuid4

from axis_evo.hashing import canonical_json_bytes
from axis_evo.planning_adapter import (OpenAICompatiblePlanningAdapter, PlanningTransportError)

from .runtime_config import (is_loopback_host, normalize_flexible_endpoint, provider_route_from_dict,
                             validate_endpoint, validate_flexible_proxy, validate_gateway_endpoint,
                             validate_gateway_model)
from .local_gateway import LocalGatewayPlanningAdapter
from .provider_network import (FlexibleHTTPPlanningAdapter, MAX_DISCOVERY_RESPONSE_BYTES, RoutedPlanningAdapter,
                               connection_diagnostic, request_provider_json,
                               SENSITIVE_PATTERN, RestrictedPlanningAdapter,
                               configured_credential, sensitive_input, require_public_addresses)
from .schemas import ApiError, no_redirected_parents, public_text
from .sqlite_schema import SchemaContract, existing_database
from .provider_credentials import LOCAL_NO_AUTH_REF, validate_credential_recipient


MAX_PROFILES = 32
MAX_ARCHIVED_PROFILES = 128
MAX_PROFILE_REVISIONS = 100
MAX_FLEXIBLE_DISCOVERY_MODELS = 1024
_OFM_CHANNELS = (
    ('dsh-free', 18899, 'http://127.0.0.1:18899/v1'),
    ('dsh-channels', 8326, 'http://127.0.0.1:8326/v1'),
    ('dsh-relay', 18326, 'http://127.0.0.1:18326/v1'),
    ('standalone', 18900, 'http://127.0.0.1:18900/v1'),
)
_OFM_PRIORITY = ('dsh-free', 'standalone', 'dsh-channels', 'dsh-relay')
_FIELDS = {"name", "protocol", "endpoint", "modelId", "credentialRef", "timeout"}
_PROFILE_OPTIONS = {"contextWindow", "reasoningEffort", "maxOutputTokens", "promptCache", "proxy"}
_PROXY = re.compile(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})\Z")
_ANTHROPIC_PATH = "/apps/anthropic/v1/messages"
_ARCHIVE_SCHEMA = """CREATE TABLE provider_archived_profiles(
    profile_id TEXT PRIMARY KEY NOT NULL REFERENCES provider_profiles(id),
    archived_at TEXT NOT NULL
)"""
_IDENTITY = re.compile(r"provider_[0-9a-f]{32}\Z")
_ATTEMPT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")



_SCHEMA = """
CREATE TABLE IF NOT EXISTS provider_profiles (
    id TEXT PRIMARY KEY NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS provider_profile_revisions (
    profile_id TEXT NOT NULL REFERENCES provider_profiles(id),
    revision INTEGER NOT NULL CHECK(typeof(revision)='integer' AND revision>0),
    config_json TEXT NOT NULL,
    config_sha256 TEXT NOT NULL CHECK(length(config_sha256)=64),
    created_at TEXT NOT NULL,
    PRIMARY KEY(profile_id,revision)
);
CREATE TABLE IF NOT EXISTS provider_active_profile (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    profile_id TEXT NOT NULL REFERENCES provider_profiles(id)
);
CREATE TABLE IF NOT EXISTS provider_connection_tests (
    id TEXT PRIMARY KEY NOT NULL,
    profile_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    tested_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('CONNECTED','FAILED')),
    category TEXT NOT NULL,
    http_status INTEGER,
    FOREIGN KEY(profile_id,revision) REFERENCES provider_profile_revisions(profile_id,revision)
);
"""
for _table, _keys in (("provider_profiles", ("id",)),
                       ("provider_profile_revisions", ("profile_id", "revision")),
                       ("provider_connection_tests", ("id",))):
    _same = " AND ".join(f"{key}=NEW.{key}" for key in _keys)
    _SCHEMA += f"""
CREATE TRIGGER IF NOT EXISTS {_table}_no_update BEFORE UPDATE ON {_table}
BEGIN SELECT RAISE(ABORT,'Immutable Web provider fact'); END;
CREATE TRIGGER IF NOT EXISTS {_table}_no_delete BEFORE DELETE ON {_table}
BEGIN SELECT RAISE(ABORT,'Immutable Web provider fact'); END;
CREATE TRIGGER IF NOT EXISTS {_table}_no_replace BEFORE INSERT ON {_table}
WHEN EXISTS(SELECT 1 FROM {_table} WHERE {_same})
BEGIN SELECT RAISE(ABORT,'Immutable Web provider identity'); END;
"""


PROVIDER_SCHEMA = SchemaContract((
    "provider_profiles", "provider_profile_revisions",
    "provider_active_profile", "provider_connection_tests",
), _SCHEMA)


def require_provider_schema(c):
    if not PROVIDER_SCHEMA.matches(c):
        raise ValueError('Provider schema is missing or unexpected; explicit setup is required')


def _insert_one(connection, statement, values):
    if connection.execute(statement, values).rowcount != 1:
        raise ApiError("PROVIDER_WRITE_REJECTED", "The provider fact was not committed.", 409)


def _archive_catalog(connection, *, create=False):
    objects = [tuple(row) for row in connection.execute("""SELECT type,name,sql FROM sqlite_master
        WHERE tbl_name='provider_archived_profiles' AND name NOT LIKE 'sqlite_%' ORDER BY type,name""")]
    if not objects:
        if create:
            connection.execute(_ARCHIVE_SCHEMA)
        return create
    if objects != [('table', 'provider_archived_profiles', _ARCHIVE_SCHEMA)]:
        raise ApiError("PROVIDER_INTEGRITY", "The local provider archive cannot be verified.", 409)
    return True


def _available_profiles_query(connection):
    if _archive_catalog(connection):
        return """SELECT id FROM provider_profiles
            WHERE id NOT IN (SELECT profile_id FROM provider_archived_profiles)"""
    return 'SELECT id FROM provider_profiles'


def _is_archived(connection, profile_id):
    return _archive_catalog(connection) and connection.execute(
        'SELECT 1 FROM provider_archived_profiles WHERE profile_id=?', (profile_id,),
    ).fetchone() is not None


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _safe_text(value, limit):
    if (type(value) is not str or not value.strip() or len(value) > limit
            or public_text(value, limit) != value or SENSITIVE_PATTERN.search(value)
            or any(ord(c) < 32 for c in value)):
        raise ValueError("Invalid profile text")
    value.encode("utf-8", errors="strict")
    return value


def _configuration(body, config, *, stored=False, credential_map=None):
    creds = credential_map if credential_map is not None else config.credentials
    flexible = bool(getattr(config, 'flexible_providers', False))
    permitted = _FIELDS | _PROFILE_OPTIONS | ({'networkRoute'} if stored else set())
    if type(body) is not dict or not _FIELDS <= body.keys() <= permitted:
        raise ValueError("Unexpected provider profile fields")
    protocol = body["protocol"]
    validate_credential_recipient(body['credentialRef'], config, protocol, body['endpoint'], stored=stored)
    name, model = _safe_text(body["name"], 80), _safe_text(body["modelId"], 128)
    if protocol not in ("openai-compatible", "deepseek-compatible", "anthropic-compatible", "local-gateway"):
        raise ValueError("Unsupported planning protocol")
    if flexible:
        endpoint = normalize_flexible_endpoint(body["endpoint"], protocol)
        if stored and endpoint != body["endpoint"]:
            # 保留已落盘的历史端点格式（避免破坏已有快照哈希）
            endpoint = validate_endpoint(body["endpoint"]) if protocol != 'local-gateway' else validate_gateway_endpoint(body["endpoint"])
    elif protocol == 'local-gateway':
        endpoint = validate_gateway_endpoint(body['endpoint'])
        gateway = next((item for item in config.local_gateways if item.endpoint == endpoint), None)
        validate_gateway_model(model)
        if not stored and (gateway is None or model not in gateway.model_ids):
            raise ValueError('Unconfigured local gateway or model')
    else:
        endpoint = validate_endpoint(body["endpoint"])
        if (urlsplit(endpoint).path == _ANTHROPIC_PATH) != (protocol == "anthropic-compatible"):
            raise ValueError('Endpoint path does not match the selected protocol')
        if not stored and endpoint not in config.endpoints:
            raise ValueError("Unconfigured provider endpoint")
    alias = body["credentialRef"]
    allow_local_no_auth = flexible and alias == LOCAL_NO_AUTH_REF
    if (type(alias) is not str or not re.fullmatch(r'[A-Za-z][A-Za-z0-9._-]{0,63}', alias)
            or (not stored and not allow_local_no_auth and alias not in creds)):
        raise ValueError("Unconfigured credential alias")
    timeout = body["timeout"]
    if type(timeout) is not int or not 1 <= timeout <= 300:
        raise ValueError("Invalid provider timeout")
    value = {"name": name, "protocol": protocol, "endpoint": endpoint,
             "modelId": model, "credentialRef": alias, "timeout": timeout}
    for field, minimum, maximum in (("contextWindow", 256, 16_000_000), ("maxOutputTokens", 1, 1_000_000)):
        if field in body:
            number = body[field]
            if type(number) is not int or not minimum <= number <= maximum:
                raise ValueError("Invalid model token limit")
            value[field] = number
    if "contextWindow" in value and "maxOutputTokens" in value and value["maxOutputTokens"] >= value["contextWindow"]:
        raise ValueError("Output must leave room in the model context")
    if "reasoningEffort" in body:
        if body["reasoningEffort"] not in ("off", "low", "medium", "high"):
            raise ValueError("Invalid reasoning effort")
        value["reasoningEffort"] = body["reasoningEffort"]
    if "promptCache" in body:
        if body["promptCache"] not in ("auto", "ephemeral", "ephemeral_1h", "off"):
            raise ValueError("Invalid prompt cache strategy")
        value["promptCache"] = body["promptCache"]
    if "proxy" in body:
        proxy = body["proxy"]
        if flexible:
            value["proxy"] = validate_flexible_proxy(proxy)
        else:
            if proxy is not None:
                match = _PROXY.fullmatch(proxy) if type(proxy) is str else None
                if not match or int(match[1]) > 65535 or protocol == "local-gateway":
                    raise ValueError("An explicit literal loopback HTTP proxy is required")
            value["proxy"] = proxy
    if stored and 'networkRoute' in body:
        route = provider_route_from_dict(body['networkRoute'])
        if route.endpoint != endpoint or protocol == 'local-gateway' or body.get('proxy', route.proxy) != route.proxy:
            raise ValueError('Provider route identity mismatch')
        value['networkRoute'] = route.to_dict()
    elif not stored and not flexible and protocol != 'local-gateway':
        route = next((r for r in config.provider_routes
                      if r.endpoint == endpoint and body.get('proxy', r.proxy) == r.proxy), None)
        if body.get("proxy") is not None and route is None:
            raise ValueError("An exact administrator proxy grant is required")
        if route is not None:
            if time.time() >= route.expires_at:
                raise ValueError('Configured provider route expired')
            value['networkRoute'] = route.to_dict()
    if not flexible and value.get("proxy") is not None and "networkRoute" not in value:
        raise ValueError("Invalid stored proxy authority")
    return value


def _provider_headers(adapter):
    if adapter.credential_env == '':
        return {}
    key = os.environ.get(adapter.credential_env)
    if not key or any(not 33 <= ord(char) <= 126 for char in key):
        raise PlanningTransportError("credentials")
    if type(adapter.delegate) not in (RoutedPlanningAdapter, FlexibleHTTPPlanningAdapter):
        require_public_addresses(adapter.delegate.endpoint)
    if adapter.protocol == 'anthropic-compatible':
        return {'x-api-key': key, 'anthropic-version': '2023-06-01'}
    return {'Authorization': 'Bearer ' + key}


def _model_metadata(model, *, flexible=False):
    raw_id = model.get('id')
    if flexible:
        if type(raw_id) is not str:
            raise ValueError('Invalid model identity')
        cleaned_id = raw_id.strip()
        if not cleaned_id or any(c.isspace() for c in cleaned_id):
            raise ValueError('Invalid model identity')
        model_id = _safe_text(cleaned_id, 128)
    else:
        model_id = validate_gateway_model(raw_id)
    info = {'id': model_id}
    for remote, local, lower, upper in (
        ('context_window', 'contextWindow', 256, 16_000_000),
        ('max_output_tokens', 'maxOutputTokens', 1, 1_000_000),
        ('max_tokens', 'maxOutputTokens', 1, 1_000_000),
    ):
        if local in info:
            continue
        value = model.get(remote)
        if type(value) is int and lower <= value <= upper:
            info[local] = value
    if flexible:
        owned_by = model.get('owned_by')
        if type(owned_by) is str and owned_by.strip():
            try:
                info['ownedBy'] = _safe_text(owned_by.strip(), 64)
            except ValueError:
                pass
        display_name = model.get('name')
        if type(display_name) is str and display_name.strip():
            try:
                info['displayName'] = _safe_text(display_name.strip(), 120)
            except ValueError:
                pass
        modalities = model.get('input')
        if type(modalities) is list:
            clean_mods = []
            for item in modalities[:6]:
                if type(item) is str and item.strip() and len(item.strip()) <= 16:
                    clean_mods.append(item.strip().lower())
            if clean_mods:
                info['inputModalities'] = clean_mods
    return info


_CONNECTION_PROMPT = 'This is a connectivity check. Return the text connection-ok. Do not execute any action.'


def _probe_provider(adapter, snapshot, *, flexible=False):
    if snapshot['protocol'] == 'local-gateway' and not flexible:
        adapter.plan(canonical_json_bytes({"schema_version": 1, "core_policy": _CONNECTION_PROMPT,
                                          "purpose": "connection-test"}).decode('utf-8'))
        return None
    anthropic = snapshot['protocol'] == 'anthropic-compatible'
    native_openai = urlsplit(snapshot['endpoint']).hostname == 'api.openai.com' and not anthropic
    cap_field = 'max_completion_tokens' if native_openai else 'max_tokens'
    body = {'model': snapshot['modelId'], 'stream': False, cap_field: 32,
            'messages': [{'role': 'user', 'content': _CONNECTION_PROMPT}]}
    if anthropic or snapshot['protocol'] == 'deepseek-compatible':
        body['thinking'] = {'type': 'disabled'}
    if native_openai:
        from .agent_provider import openai_effort
        if (effective := openai_effort(snapshot['modelId'], 'off')) is not None:
            body.update(reasoning_effort=effective, max_completion_tokens=256 if effective=='low' else 32)
    elif not anthropic and not flexible:
        body['n'] = 1
    result = request_provider_json(
        adapter.delegate, 'POST', urlsplit(snapshot['endpoint']).path or '/',
        {**_provider_headers(adapter), 'Content-Type': 'application/json'}, canonical_json_bytes(body),
    )
    if anthropic:
        from .agent_provider import _anthropic_assistant
        if flexible and type(result) is dict and 'content' in result and not result.get('error'):
            return result
        # Reuse the Messages validator, including advisory thinking blocks.
        # The connection probe has no tools, so the admitted tool set is empty.
        _anthropic_assistant(result, set(), set())
        return result
    try:
        choices = result['choices']
        valid = type(choices) is list and len(choices) >= 1 and (flexible or len(choices) == 1)
        if valid:
            choice, message = choices[0], choices[0]['message']
            text_val = message.get('content')
            reasoning_val = message.get('reasoning_content') or message.get('reasoning')
            has_text = (type(text_val) is str and bool(text_val.strip())) or (
                flexible and type(reasoning_val) is str and bool(reasoning_val.strip())
            )
            valid = (message.get('role') == 'assistant' and has_text
                     and (flexible or choice.get('finish_reason') == 'stop')
                     and not message.get('tool_calls') and not message.get('function_call')
                     and not message.get('refusal'))
        if not valid:
            raise ValueError
    except (KeyError, TypeError, AttributeError, ValueError):
        raise PlanningTransportError('assistant_content') from None
    return result


@dataclass(frozen=True)
class AdapterIdentity:
    """Verified local identity only; this object cannot make a network request."""
    adapter_name: str
    model_id: str


class ProviderStore:
    """Explicitly initialized Web-only database, with no Core schema changes."""

    def __init__(self, config, *, initialize=True, credential_manager=None):
        self.config = config
        self.credential_manager = credential_manager
        self.initialize_storage = initialize
        self.path = config.data_dir / "runtime.sqlite3"
        try:
            no_redirected_parents(config.data_dir)
            if not initialize:
                with existing_database(self.path) as connection:
                    require_provider_schema(connection)
                return
            config.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            no_redirected_parents(self.path)
            connection = self.connect()
            try:
                existing = PROVIDER_SCHEMA.objects(connection)
                if existing and existing != PROVIDER_SCHEMA.expected:
                    raise ValueError("Unexpected provider schema")
                connection.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA)
                if not PROVIDER_SCHEMA.matches(connection):
                    raise ValueError("Unexpected provider schema")
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
            finally:
                connection.close()
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            raise ApiError("PROVIDER_STORAGE_UNAVAILABLE", "The local provider store is unavailable.", 503) from None

    def connect(self):
        no_redirected_parents(self.path)
        if self.initialize_storage:
            connection = sqlite3.connect(self.path, isolation_level=None, timeout=5.0)
        else:
            connection = sqlite3.connect(self.path.absolute().as_uri()+'?mode=rw', uri=True,
                                         isolation_level=None, timeout=5.0)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys=ON")
            if self.initialize_storage:
                connection.execute("PRAGMA journal_mode=WAL")
            elif connection.execute('PRAGMA journal_mode').fetchone()[0] != 'wal':
                raise ValueError('Prepared Runtime WAL storage is required')
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("PRAGMA busy_timeout=5000")
            return connection
        except BaseException:
            connection.close()
            raise

    def _credential_map(self):
        if self.credential_manager is not None:
            return self.credential_manager.live_credentials()
        return dict(self.config.credentials)

    def _validated(self, body, *, stored=False, pending=None):
        try:
            creds = self._credential_map()
            if pending is not None:
                creds[pending.alias] = pending.env
            value = _configuration(body, self.config, stored=stored, credential_map=creds)
            for field in value.values():
                if type(field) is str:
                    self.check_text(field, pending=pending)
            raw = canonical_json_bytes(value).decode("utf-8")
            self.check_text(raw, pending=pending)
            return raw, hashlib.sha256(raw.encode("utf-8")).hexdigest()
        except (ValueError, TypeError, KeyError, UnicodeError):
            raise ApiError("INVALID_PROVIDER_PROFILE", "The provider profile violates the backend policy.") from None

    def _prepare_inline_key(self, body, *, previous_ref=None):
        if type(body) is not dict or not self.config.flexible_providers:
            return body, None
        clean = dict(body)
        raw_key = clean.pop('apiKey', None)
        if raw_key is not None and type(raw_key) is str and raw_key.strip():
            if self.credential_manager is None:
                raise ApiError('CREDENTIAL_STORE_UNAVAILABLE', 'Secure credential storage is unavailable.', 503)
            endpoint_str = str(clean.get('endpoint') or '')
            host = ''
            try:
                host = urlsplit(endpoint_str.strip()).hostname or ''
            except Exception:
                host = ''
            pending = self.credential_manager.prepare_inline_key(
                raw_key.strip(),
                preferred_alias=clean.get('credentialRef') or previous_ref,
                label=str(clean.get('name') or host or 'API Key')[:80],
                host=host,
            )
            clean['credentialRef'] = pending.alias
            return clean, pending
        if not clean.get('credentialRef'):
            if previous_ref:
                clean['credentialRef'] = previous_ref
            else:
                endpoint_str = str(clean.get('endpoint') or '').strip()
                try:
                    host = urlsplit(endpoint_str).hostname or ''
                except Exception:
                    host = ''
                if is_loopback_host(host):
                    clean['credentialRef'] = LOCAL_NO_AUTH_REF
        return clean, None

    @staticmethod
    def _identity(profile_id, revision=None):
        if (type(profile_id) is not str or not _IDENTITY.fullmatch(profile_id)
                or revision is not None and (type(revision) is not int or not 1 <= revision <= MAX_PROFILE_REVISIONS)):
            raise ApiError("PROVIDER_NOT_FOUND", "The provider profile revision does not exist.", 404)

    def _snapshot(self, connection, row):
        try:
            from .schemas import strict_json
            value = strict_json(row["config_json"])
            canonical, digest = self._validated(value, stored=True)
            if canonical != row["config_json"] or digest != row["config_sha256"] or not _HASH.fullmatch(digest):
                raise ValueError("Profile integrity")
            self._identity(row["profile_id"], row["revision"])
            test = connection.execute("""SELECT tested_at,status,category,http_status FROM provider_connection_tests
                WHERE profile_id=? AND revision=? ORDER BY rowid DESC LIMIT 1""",
                (row["profile_id"], row["revision"])).fetchone()
            diagnostic = {}
            if test:
                error = PlanningTransportError(test["category"], test["http_status"])
                diagnostic = {"diagnosticCode": 'response_received' if test["status"] == 'CONNECTED'
                              else connection_diagnostic(error), "httpStatus": test["http_status"]}
            creds = self._credential_map()
            ref = value["credentialRef"]
            cred_ok = (self.config.flexible_providers and ref == LOCAL_NO_AUTH_REF) or configured_credential(creds.get(ref, ''))
            return {"id": row["profile_id"], "revision": row["revision"], "configSha256": digest, **value, **diagnostic,
                "credentialConfigured": cred_ok,
                "testStatus": test["status"] if test else "NOT_TESTED", "testedAt": test["tested_at"] if test else None}
        except (ApiError, TypeError, ValueError, KeyError):
            raise ApiError("PROVIDER_INTEGRITY", "The stored provider revision cannot be verified.", 409) from None

    def _load(self, connection, profile_id, revision=None):
        self._identity(profile_id, revision)
        if revision is None:
            row = connection.execute("""SELECT * FROM provider_profile_revisions
                WHERE profile_id=? ORDER BY revision DESC LIMIT 1""", (profile_id,)).fetchone()
        else:
            row = connection.execute("SELECT * FROM provider_profile_revisions WHERE profile_id=? AND revision=?",
                                     (profile_id, revision)).fetchone()
        if row is None:
            raise ApiError("PROVIDER_NOT_FOUND", "The provider profile revision does not exist.", 404)
        snapshot = self._snapshot(connection, row)
        if _is_archived(connection, profile_id):
            snapshot["archived"] = True
        return snapshot

    @staticmethod
    def _require_available(snapshot):
        if snapshot.get("archived"):
            raise ApiError("PROVIDER_ARCHIVED", "Restore this provider profile before using it.", 409)

    def _current_for_write(self, connection, profile_id, body):
        """Compare inside the caller's write transaction, before any side effect."""
        current = self._load(connection, profile_id)
        self._require_available(current)
        if type(body) is dict and "expectedRevision" in body:
            expected = body["expectedRevision"]
            if type(expected) is not int or not 1 <= expected <= MAX_PROFILE_REVISIONS:
                raise ApiError("INVALID_PROVIDER_PROFILE", "Invalid provider revision.")
            if expected != current["revision"]:
                raise ApiError("PROVIDER_REVISION_CHANGED", "此模型配置已更新。请重新打开配置后再操作。", 409)
        return current

    def get(self, profile_id, revision=None):
        connection = self.connect()
        try:
            return self._load(connection, profile_id, revision)
        finally:
            connection.close()

    def list(self):
        connection = self.connect()
        try:
            ids = [row[0] for row in connection.execute(
                _available_profiles_query(connection) + " ORDER BY created_at,id LIMIT ?", (MAX_PROFILES + 1,))]
            if len(ids) > MAX_PROFILES:
                raise ApiError("PROVIDER_LIMIT", "The provider store exceeds its supported budget.", 409)
            active = connection.execute("SELECT profile_id FROM provider_active_profile WHERE singleton=1").fetchone()
            creds = self._credential_map()
            refs = [{"id": alias, "configured": configured_credential(env)} for alias, env in creds.items()]
            return {"profiles": [self._load(connection, profile_id) for profile_id in ids],
                "activeProfileId": active[0] if active and active[0] in ids else None,
                "flexibleProviders": self.config.flexible_providers,
                "endpoints": list(self.config.endpoints),
                "providerRoutes": [{"endpoint": route.endpoint, "proxy": route.proxy, "expiresAt": route.expires_at}
                                   for route in self.config.provider_routes if route.expires_at > time.time()],
                "localGateways": [{"endpoint": item.endpoint, "modelIds": list(item.model_ids)}
                                  for item in self.config.local_gateways],
                "credentialRefs": refs,
                "nativeTurnOptions": ["contextWindow", "maxOutputTokens", "reasoningEffort", "promptCache"],
                "unsupportedOptions": ["reasoning", "retry"]}
        finally:
            connection.close()

    def history(self, profile_id):
        """Read all bounded immutable revisions; never return credentials."""
        self._identity(profile_id)
        connection = self.connect()
        try:
            revisions = connection.execute('SELECT revision FROM provider_profile_revisions WHERE profile_id=? ORDER BY revision LIMIT ?', (profile_id, MAX_PROFILE_REVISIONS + 1)).fetchall()
            if not revisions:
                raise ApiError('PROVIDER_NOT_FOUND', 'The provider profile does not exist.', 404)
            if len(revisions) > MAX_PROFILE_REVISIONS:
                raise ApiError('PROVIDER_LIMIT', 'The provider history exceeds its budget.', 409)
            return {'profileId': profile_id, 'revisions': [self._load(connection, profile_id, row[0]) for row in revisions],
                'wireParameters': {'stream': False, 'n': 1},
                'inactiveParameters': ['thinking', 'reasoning_effort', 'max_tokens', 'retry'],
                'providerDefaults': 'Parameters not sent use provider defaults; connection success is not Plan validation.'}
        finally:
            connection.close()

    def create(self, body):
        prepared, pending = self._prepare_inline_key(body)
        raw, digest = self._validated(prepared, pending=pending)
        profile_id, created_at = "provider_" + uuid4().hex, _now()
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            available = _available_profiles_query(connection)
            total = connection.execute("SELECT COUNT(*) FROM provider_profiles").fetchone()[0]
            if (total >= MAX_PROFILES + MAX_ARCHIVED_PROFILES
                    or connection.execute(f"SELECT COUNT(*) FROM ({available})").fetchone()[0] >= MAX_PROFILES):
                raise ApiError("PROVIDER_LIMIT", "The provider profile limit has been reached.", 409)
            _insert_one(connection, "INSERT INTO provider_profiles(id,created_at) VALUES (?,?)", (profile_id, created_at))
            _insert_one(connection, """INSERT INTO provider_profile_revisions
                (profile_id,revision,config_json,config_sha256,created_at) VALUES (?,1,?,?,?)""",
                (profile_id, raw, digest, created_at))
            if pending is not None:
                self.credential_manager.save_prepared_key(pending)
            result = self._load(connection, profile_id, 1)
            connection.commit()
            return result
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def edit(self, profile_id, body):
        self._identity(profile_id)
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            previous = self._current_for_write(connection, profile_id, body)
            # Request preconditions never participate in the stored hash.
            if type(body) is dict and "expectedRevision" in body:
                body = dict(body)
                del body["expectedRevision"]
            revision = previous["revision"] + 1
            if revision > MAX_PROFILE_REVISIONS:
                raise ApiError("PROVIDER_LIMIT", "The provider revision limit has been reached.", 409)
            prepared, pending = self._prepare_inline_key(body, previous_ref=previous["credentialRef"])
            raw, digest = self._validated(prepared, pending=pending)
            _insert_one(connection, """INSERT INTO provider_profile_revisions
                (profile_id,revision,config_json,config_sha256,created_at) VALUES (?,?,?,?,?)""",
                (profile_id, revision, raw, digest, _now()))
            if pending is not None:
                self.credential_manager.save_prepared_key(pending)
            result = self._load(connection, profile_id, revision)
            connection.commit()
            return result
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def activate(self, profile_id, body=None):
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            result = self._current_for_write(connection, profile_id, body)
            _insert_one(connection, """INSERT INTO provider_active_profile(singleton,profile_id) VALUES (1,?)
                ON CONFLICT(singleton) DO UPDATE SET profile_id=excluded.profile_id""", (profile_id,))
            connection.commit()
            return result
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def delete(self, profile_id):
        """Archive the selectable profile while retaining every issued revision."""
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            profile = self._load(connection, profile_id)
            if not profile.get("archived"):
                _archive_catalog(connection, create=True)
                if connection.execute("SELECT COUNT(*) FROM provider_archived_profiles").fetchone()[0] >= MAX_ARCHIVED_PROFILES:
                    raise ApiError("PROVIDER_LIMIT", "The provider archive limit has been reached.", 409)
                _insert_one(connection, "INSERT INTO provider_archived_profiles(profile_id, archived_at) VALUES (?,?)",
                            (profile_id, _now()))
                connection.execute("DELETE FROM provider_active_profile WHERE profile_id=?", (profile_id,))
            connection.commit()
            return {"id": profile_id, "archived": True}
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def restore(self, profile_id):
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            profile = self._load(connection, profile_id)
            if profile.get("archived"):
                available = _available_profiles_query(connection)
                if connection.execute(f"SELECT COUNT(*) FROM ({available})").fetchone()[0] >= MAX_PROFILES:
                    raise ApiError("PROVIDER_LIMIT", "The provider profile limit has been reached.", 409)
                connection.execute("DELETE FROM provider_archived_profiles WHERE profile_id=?", (profile_id,))
            connection.commit()
            return {"id": profile_id, "archived": False}
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def adapter_identity(self, snapshot, attempt_id):
        """Verify recorded identity independently of time-limited network grants."""
        try:
            if type(snapshot) is not dict or type(attempt_id) is not str or not _ATTEMPT.fullmatch(attempt_id):
                raise ValueError("Invalid adapter identity")
            pinned = self.get(snapshot["id"], snapshot["revision"])
            fields = _FIELDS | _PROFILE_OPTIONS | {"id", "revision", "configSha256", "networkRoute"}
            if {key: snapshot[key] for key in fields & snapshot.keys()} != {key: pinned[key] for key in fields & pinned.keys()}:
                raise ValueError("Changed profile snapshot")
            adapter_name = (f"axis-profile/{pinned['id']}/{pinned['revision']}/"
                            f"{pinned['configSha256']}/attempt/{attempt_id}")
            return AdapterIdentity(adapter_name, pinned['modelId'])
        except (ApiError, KeyError, TypeError, ValueError):
            raise ApiError("PROVIDER_INTEGRITY", "The selected provider revision cannot be verified.", 409) from None

    def adapter(self, snapshot, attempt_id):
        identity = self.adapter_identity(snapshot, attempt_id)
        pinned = self.get(snapshot['id'], snapshot['revision'])
        self._require_available(pinned)
        try:
            creds = self._credential_map()
            # Historical parsing does not grant current outbound authority.
            _configuration({key: pinned[key] for key in (_FIELDS | _PROFILE_OPTIONS) & pinned.keys()},
                           self.config, credential_map=creds)
            ref = pinned["credentialRef"]
            if self.config.flexible_providers:
                env = '' if ref == LOCAL_NO_AUTH_REF else creds[ref]
                delegate = FlexibleHTTPPlanningAdapter(
                    endpoint=pinned["endpoint"],
                    model_id=pinned["modelId"],
                    api_key_env=env,
                    adapter_name=identity.adapter_name,
                    timeout_seconds=pinned["timeout"],
                    proxy_spec=pinned.get("proxy"),
                )
                return RestrictedPlanningAdapter(delegate, env, tuple(creds.values()), pinned['protocol'])
            env = creds[ref]
            adapter_type = LocalGatewayPlanningAdapter if pinned['protocol'] == 'local-gateway' else OpenAICompatiblePlanningAdapter
            options = {}
            if 'networkRoute' in pinned:
                route = provider_route_from_dict(pinned['networkRoute'])
                if route not in self.config.provider_routes or time.time() >= route.expires_at:
                    raise ValueError('Exact administrator route is unavailable')
                adapter_type = RoutedPlanningAdapter
                options['route_json'] = canonical_json_bytes(route.to_dict()).decode('utf-8')
            delegate = adapter_type(endpoint=pinned["endpoint"], model_id=pinned["modelId"],
                api_key_env=env, adapter_name=identity.adapter_name, timeout_seconds=pinned["timeout"], **options)
            return RestrictedPlanningAdapter(delegate, env, tuple(creds.values()), pinned['protocol'])
        except (ApiError, KeyError, TypeError, ValueError):
            raise ApiError("PROVIDER_INTEGRITY", "The selected provider revision cannot be used.", 409) from None

    def credential_envs(self):
        return tuple(self._credential_map().values())

    def check_text(self, text, *, pending=None):
        """Reject known configured credentials and obvious secret-shaped input.

        Only approved credential environment names are inspected. This bounded
        admission check is not a comprehensive secret-discovery guarantee.
        """
        if sensitive_input(text, tuple(self._credential_map().values())) or (pending is not None and pending.value in text):
            raise ApiError("SENSITIVE_INPUT", "Sensitive input is unavailable to the Web runtime.")

    def _probe_loopback_port(self, connect_host, port, *, timeout=2.0):
        """对已校验的字面量回环端口执行只读 /health -> /v1/models 探活。"""
        started = time.monotonic()

        def probe_once(path):
            conn = None
            try:
                conn = http.client.HTTPConnection(connect_host, port, timeout=timeout)
                conn.request('GET', path, headers={
                    'Accept': 'application/json', 'Accept-Encoding': 'identity', 'Connection': 'close',
                })
                resp = conn.getresponse()
                resp.read(16 * 1024)
                return resp.status
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except OSError:
                        pass

        try:
            http_status = probe_once('/health')
            if http_status in (404, 405):
                http_status = probe_once('/v1/models')
            latency_ms = max(1, int((time.monotonic() - started) * 1000))
            if 200 <= http_status < 300:
                state = 'READY'
            elif http_status in (401, 403):
                state = 'AUTH_REQUIRED'
            else:
                state = 'READY'
            return {'reachable': True, 'status': state, 'port': port, 'httpStatus': http_status, 'latencyMs': latency_ms}
        except (OSError, http.client.HTTPException):
            return {'reachable': False, 'status': 'OFFLINE', 'port': port, 'httpStatus': None, 'latencyMs': None}

    def probe_local_gateway(self, body):
        """只读探测本机回环 HTTP 网关存活状态，绝不读取第三方配置或凭据。"""
        if not self.config.flexible_providers:
            raise ApiError('PROVIDER_POLICY', 'Local gateway probing requires flexible provider mode.', 403)
        if type(body) is not dict or type(body.get('endpoint')) is not str or not body['endpoint'].strip():
            raise ApiError('INVALID_PROVIDER_PROFILE', 'Provide a local loopback endpoint URL.', 400)
        parsed = urlsplit(body['endpoint'].strip())
        if (parsed.scheme != 'http' or not is_loopback_host(parsed.hostname)
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise ApiError('INVALID_PROVIDER_PROFILE', 'Only literal loopback HTTP endpoints may be probed.', 400)
        try:
            port = parsed.port or 80
        except ValueError:
            raise ApiError('INVALID_PROVIDER_PROFILE', 'Invalid loopback gateway port.', 400) from None
        if not 1 <= port <= 65535:
            raise ApiError('INVALID_PROVIDER_PROFILE', 'Invalid loopback gateway port.', 400)
        connect_host = '127.0.0.1' if (parsed.hostname or '').lower() == 'localhost' else parsed.hostname
        return self._probe_loopback_port(connect_host, port, timeout=2.0)

    def scan_ofm_gateways(self):
        """并行只读扫描本机 4 个固定 OFM 回环端口（18899/8326/18326/18900），零配置读取。"""
        if not self.config.flexible_providers:
            raise ApiError('PROVIDER_POLICY', 'OFM gateway scanning requires flexible provider mode.', 403)

        def check_one(item):
            channel_id, port, endpoint = item
            probed = self._probe_loopback_port('127.0.0.1', port, timeout=1.0)
            return {'id': channel_id, 'endpoint': endpoint, **probed}

        with ThreadPoolExecutor(max_workers=len(_OFM_CHANNELS)) as pool:
            channels = list(pool.map(check_one, _OFM_CHANNELS))
        by_id = {row['id']: row for row in channels}
        recommended = next((cid for cid in _OFM_PRIORITY if by_id.get(cid, {}).get('reachable')), None)
        return {'channels': channels, 'recommendedId': recommended}

    def discover_ad_hoc(self, body):
        """Discover models directly from a Base URL + inline/stored key before saving."""
        if not self.config.flexible_providers:
            raise ApiError('PROVIDER_POLICY', 'Direct model discovery requires flexible provider mode.', 403)
        if type(body) is not dict or 'endpoint' not in body:
            raise ApiError('INVALID_PROVIDER_PROFILE', 'Provide an endpoint URL to list models.', 400)
        protocol = body.get('protocol') or 'openai-compatible'
        if protocol not in ('openai-compatible', 'deepseek-compatible', 'anthropic-compatible', 'local-gateway'):
            raise ApiError('INVALID_PROVIDER_PROFILE', 'Unsupported provider protocol.', 400)
        try:
            endpoint = normalize_flexible_endpoint(body['endpoint'], protocol)
            proxy_spec = validate_flexible_proxy(body.get('proxy'))
        except ValueError:
            raise ApiError('INVALID_PROVIDER_PROFILE', 'Invalid endpoint URL or proxy format.', 400) from None
        raw_key = body.get('apiKey')
        key = ''
        if type(raw_key) is str and raw_key.strip():
            key = raw_key.strip()
            if any(not 33 <= ord(c) <= 126 for c in key):
                raise ApiError('INVALID_API_KEY', 'API key contains invalid characters.', 400)
        elif body.get('credentialRef') and body.get('credentialRef') != LOCAL_NO_AUTH_REF:
            env = self._credential_map().get(str(body['credentialRef']))
            key = os.environ.get(env, '') if env else ''
        parsed = urlsplit(endpoint)
        if not key and not is_loopback_host(parsed.hostname):
            raise ApiError('credentials', 'API key is required to list models for this endpoint.', 400)
        headers = {}
        if key:
            if protocol == 'anthropic-compatible':
                headers = {'x-api-key': key, 'anthropic-version': '2023-06-01'}
            else:
                headers = {'Authorization': 'Bearer ' + key}
        path = parsed.path or ''
        if path.endswith('/chat/completions'):
            models_path = path.removesuffix('/chat/completions') + '/models'
        elif path.endswith('/messages'):
            models_path = path.removesuffix('/messages') + '/models'
        else:
            models_path = path.rstrip('/') + '/models'
        delegate = FlexibleHTTPPlanningAdapter(
            endpoint=endpoint, model_id='discovery', api_key_env='',
            adapter_name='discovery', timeout_seconds=30, proxy_spec=proxy_spec,
            max_response_bytes=MAX_DISCOVERY_RESPONSE_BYTES,
        )
        try:
            response = request_provider_json(delegate, 'GET', models_path, headers)
            data = response.get('data')
            if type(data) is not list:
                if protocol == 'anthropic-compatible':
                    return {'status': 'MANUAL_CONFIGURATION', 'modelIds': [], 'models': [], 'excludedCount': 0}
                raise PlanningTransportError('transport_json')
            models = []
            excluded = 0
            for entry in data[:MAX_FLEXIBLE_DISCOVERY_MODELS]:
                if type(entry) is dict and type(entry.get('id')) is str and entry['id'].strip():
                    try:
                        models.append(_model_metadata(entry, flexible=True))
                    except ValueError:
                        excluded += 1
                else:
                    excluded += 1
            if len(data) > MAX_FLEXIBLE_DISCOVERY_MODELS:
                excluded += len(data) - MAX_FLEXIBLE_DISCOVERY_MODELS
            by_id = {m['id']: m for m in models}
            ids = sorted(by_id)
            return {'status': 'DISCOVERED', 'modelIds': ids,
                    'models': [by_id[m] for m in ids], 'excludedCount': excluded}
        except PlanningTransportError as error:
            if error.status_code in (404, 405, 501) or protocol == 'anthropic-compatible' and error.status_code == 400:
                return {'status': 'MANUAL_CONFIGURATION', 'modelIds': [], 'models': [], 'excludedCount': 0}
            raise ApiError(connection_diagnostic(error), 'The model directory request did not succeed.', 502) from None

    def discover_models(self, profile_id, revision):
        """A directory response is neither authorization nor planning evidence."""
        snapshot = self.get(profile_id, revision)
        self._require_available(snapshot)
        adapter = self.adapter(snapshot, 'discovery_' + uuid4().hex)
        base = {'id': profile_id, 'revision': snapshot['revision'], 'configSha256': snapshot['configSha256'],
                'planningVerified': False, 'executionVerified': False}
        if snapshot['protocol'] == 'anthropic-compatible':
            # Model Studio's Messages endpoint deliberately provides no model
            # directory. Keep the configured ID without routing the key elsewhere.
            model = {'id': snapshot['modelId'], **{key: snapshot[key] for key in
                     ('contextWindow', 'maxOutputTokens') if key in snapshot}}
            return {**base, 'status': 'MANUAL_CONFIGURATION', 'modelIds': [model['id']],
                    'models': [model], 'excludedCount': 0}
        excluded = 0
        try:
            if snapshot['protocol'] == 'local-gateway' and not self.config.flexible_providers:
                found = adapter.delegate.discover_models()
                allowed = next(item.model_ids for item in self.config.local_gateways
                               if item.endpoint == snapshot['endpoint'])
                models = [{'id': model} for model in found if model in allowed]
                excluded = sum(model not in allowed for model in found)
            else:
                endpoint_path = urlsplit(snapshot['endpoint']).path
                path = endpoint_path.removesuffix('/chat/completions') + '/models'
                delegate = (replace(adapter.delegate, max_response_bytes=MAX_DISCOVERY_RESPONSE_BYTES)
                            if self.config.flexible_providers and isinstance(adapter.delegate, FlexibleHTTPPlanningAdapter)
                            else adapter.delegate)
                response = request_provider_json(delegate, 'GET', path, _provider_headers(adapter))
                if not self.config.flexible_providers:
                    self.check_text(canonical_json_bytes(response).decode('utf-8'))
                data = response.get('data')
                if self.config.flexible_providers:
                    if type(data) is not list:
                        raise PlanningTransportError('transport_json')
                    models = []
                    for entry in data[:MAX_FLEXIBLE_DISCOVERY_MODELS]:
                        if type(entry) is dict and type(entry.get('id')) is str and entry['id'].strip():
                            try:
                                models.append(_model_metadata(entry, flexible=True))
                            except ValueError:
                                excluded += 1
                        else:
                            excluded += 1
                    if len(data) > MAX_FLEXIBLE_DISCOVERY_MODELS:
                        excluded += len(data) - MAX_FLEXIBLE_DISCOVERY_MODELS
                else:
                    if type(data) is not list or len(data) > 512:
                        raise PlanningTransportError('transport_json')
                    models = [_model_metadata(model) for model in data]
            for model in models:
                self.check_text(model['id'])
        except (TypeError, KeyError, ValueError):
            raise ApiError('PROVIDER_RESPONSE', 'The model directory contains invalid entries.', 502) from None
        except PlanningTransportError as error:
            if self.config.flexible_providers and error.status_code in (404, 405, 501):
                return {**base, 'status': 'MANUAL_CONFIGURATION', 'modelIds': [snapshot['modelId']],
                        'models': [{'id': snapshot['modelId']}], 'excludedCount': 0}
            raise ApiError(connection_diagnostic(error), 'The model directory request did not succeed.', 502) from None
        by_id = {model['id']: model for model in models}
        ids = sorted(by_id)
        return {**base, 'status': 'DISCOVERED', 'modelIds': ids,
                'models': [by_id[model] for model in ids], 'excludedCount': excluded}

    def test(self, profile_id, revision):
        snapshot = self.get(profile_id, revision)
        self._require_available(snapshot)
        status, category, http_status = "CONNECTED", "response_received", None
        try:
            adapter = self.adapter(snapshot, "connection_" + uuid4().hex)
            response = _probe_provider(adapter, snapshot, flexible=self.config.flexible_providers)
            if response is not None:
                self.check_text(canonical_json_bytes(response).decode('utf-8'))
        except PlanningTransportError as error:
            status, category, http_status = "FAILED", error.category, error.status_code
        except ApiError as error:
            status, category = "FAILED", ("endpoint_policy" if error.code == 'PROVIDER_INTEGRITY' else 'unavailable')
        except (OSError, ValueError):
            status, category = "FAILED", "unavailable"
        revision = snapshot['revision']
        tested_at = _now()
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            self._load(connection, profile_id, revision)
            _insert_one(connection, """INSERT INTO provider_connection_tests
                (id,profile_id,revision,tested_at,status,category,http_status) VALUES (?,?,?,?,?,?,?)""",
                ("connection_" + uuid4().hex, profile_id, revision, tested_at, status, category, http_status))
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()
        return {"id": profile_id, "revision": revision, "configSha256": snapshot["configSha256"],
                "testStatus": status, "testedAt": tested_at, "category": category, "httpStatus": http_status,
                "diagnosticCode": "response_received" if status == "CONNECTED" else
                connection_diagnostic(PlanningTransportError(category, http_status))}
