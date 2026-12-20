"""Provider HTTP transports for strict and flexible runtime modes.

Strict routing trusts the administrator's proxy to honor CONNECT to a pinned
public IP or an explicitly supported official host. Flexible routing can use
system proxy discovery. Both verify provider TLS for HTTPS endpoints.
"""
from dataclasses import dataclass, field
import http.client
import ipaddress
import os
import re
import socket
import ssl
import time
from urllib.parse import urlsplit
from urllib.request import getproxies

from axis_evo.hashing import canonical_json_bytes
from axis_evo.planning_adapter import (MAX_RESPONSE_BYTES, OpenAICompatiblePlanningAdapter,
                                       PlanningResponse, PlanningTransportError, _response_bytes, _strict_json)
from .local_gateway import LocalGatewayPlanningAdapter
from .runtime_config import OfficialHostRoute, is_loopback_host, provider_route_from_dict


def connection_diagnostic(error):
    """Project stable operator-facing codes without including transport details."""
    if isinstance(error, PlanningTransportError):
        if error.status_code == 401:
            return 'auth_401'
        if error.category in ('fake_ip_tun_blocked', 'tls_error', 'timeout', 'dns_error', 'endpoint_policy',
                              'connection_error'):
            return error.category
        if error.category == 'credentials':
            return 'credentials'
        return 'provider_response' if error.category != 'connection' else 'connection_error'
    if isinstance(error, TimeoutError):
        return 'timeout'
    if isinstance(error, ssl.SSLError):
        return 'tls_error'
    if isinstance(error, socket.gaierror):
        return 'dns_error'
    return 'connection_error'


MAX_DISCOVERY_RESPONSE_BYTES = 1024 * 1024


def _bounded_response_bytes(response, max_bytes):
    """按指定字节上限读取 HTTP 响应，保留与核心 _response_bytes 一致的帧校验边界。"""
    if max_bytes == MAX_RESPONSE_BYTES:
        return _response_bytes(response)
    headers = getattr(response, 'headers', None)
    if headers is not None and headers.defects:
        raise PlanningTransportError('transport_framing')
    content_encodings = headers.get_all('Content-Encoding', []) if headers is not None else []
    if len(content_encodings) > 1 or content_encodings and content_encodings[0].lower() != 'identity':
        raise PlanningTransportError('transport_framing')
    lengths = headers.get_all('Content-Length', []) if headers is not None else []
    encodings = headers.get_all('Transfer-Encoding', []) if headers is not None else []
    if (len(lengths) > 1 or lengths and encodings or len(encodings) > 1
            or encodings and encodings[0].lower() != 'chunked'):
        raise PlanningTransportError('transport_framing')
    declared = None
    if lengths:
        if not lengths[0].isascii() or not lengths[0].isdecimal() or len(lengths[0]) > 10:
            raise PlanningTransportError('transport_framing')
        declared = int(lengths[0])
        if declared > max_bytes:
            raise PlanningTransportError('oversized_response')
    if encodings:
        raw = bytearray()
        for _ in range(4096):
            line = response.fp.readline(33)
            if not re.fullmatch(rb'[0-9a-fA-F]{1,16}\r\n', line):
                raise PlanningTransportError('transport_framing')
            size = int(line[:-2], 16)
            if len(raw) + size > max_bytes:
                raise PlanningTransportError('oversized_response')
            chunk = response.fp.read(size) if size else b''
            if len(chunk) != size or response.fp.read(2) != b'\r\n':
                raise PlanningTransportError('transport_framing')
            if not size:
                return bytes(raw)
            raw.extend(chunk)
        raise PlanningTransportError('transport_framing')
    raw = response.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise PlanningTransportError('oversized_response')
    if declared is not None and len(raw) != declared:
        raise PlanningTransportError('transport_framing')
    return raw


def request_provider_json(delegate, method, path, headers, body=None, *, max_bytes=None):
    """One bounded request to a previously admitted provider, without redirects."""
    limit = getattr(delegate, 'max_response_bytes', MAX_RESPONSE_BYTES) if max_bytes is None else max_bytes
    if type(limit) is not int or not 1 <= limit <= 2 * 1024 * 1024:
        raise PlanningTransportError('oversized_response')
    connection = response = None
    try:
        connection = delegate._connection(urlsplit(delegate.endpoint))
        connection.request(method, path, body=body, headers={
            'Accept': 'application/json', 'Accept-Encoding': 'identity', **headers,
        })
        response = connection.getresponse()
        if not 200 <= response.status < 300:
            raise PlanningTransportError('http', response.status)
        wire = _bounded_response_bytes(response, limit)
    except PlanningTransportError:
        raise
    except (OSError, http.client.HTTPException, UnicodeError) as error:
        raise PlanningTransportError(connection_diagnostic(error)) from None
    finally:
        for resource in (response, connection):
            close = getattr(resource, 'close', None)
            if close is not None:
                try:
                    close()
                except (OSError, http.client.HTTPException):
                    pass
    try:
        value = _strict_json(wire.decode('utf-8'), limit)
    except (UnicodeError, ValueError):
        raise PlanningTransportError('transport_json') from None
    if type(value) is not dict:
        raise PlanningTransportError('transport_json')
    return value


class _ProxyTLSConnection(http.client.HTTPSConnection):
    def __init__(self, route, timeout):
        endpoint = urlsplit(route.endpoint)
        super().__init__(endpoint.hostname, 443, timeout=timeout, context=ssl.create_default_context())
        self.route = route
        self.set_tunnel(endpoint.hostname if type(route) is OfficialHostRoute else route.address, 443)

    def connect(self):
        if time.time() >= self.route.expires_at:
            raise PlanningTransportError('endpoint_policy')
        proxy = urlsplit(self.route.proxy)
        try:
            self.sock = socket.create_connection(('127.0.0.1', proxy.port), timeout=self.timeout)
            self._tunnel()
            # TLS identity and HTTP Host always remain the authorized Provider,
            # including when CONNECT targets its pinned public address.
            self.sock = self._context.wrap_socket(self.sock, server_hostname=self.host)
        except BaseException:
            self.close()
            raise

    def putrequest(self, method, url, skip_host=False, skip_accept_encoding=False):
        # http.client otherwise derives Host from its tunnel target (the IP).
        super().putrequest(method, url, skip_host=True, skip_accept_encoding=skip_accept_encoding)
        if not skip_host:
            self.putheader('Host', self.host)


@dataclass(frozen=True)
class RoutedPlanningAdapter(OpenAICompatiblePlanningAdapter):
    route_json: str = field(default='', repr=False)

    def __post_init__(self):
        super().__post_init__()
        route = provider_route_from_dict(_strict_json(self.route_json, 2048))
        if route.endpoint != self.endpoint:
            raise ValueError('Provider route cannot change endpoint identity')
        object.__setattr__(self, 'route_json', canonical_json_bytes(route.to_dict()).decode('utf-8'))

    @property
    def network_route(self):
        return _strict_json(self.route_json, 2048)

    def _connection(self, parsed):
        route = provider_route_from_dict(self.network_route)
        if time.time() >= route.expires_at:
            raise PlanningTransportError('endpoint_policy')
        return _ProxyTLSConnection(route, self.timeout_seconds)


def _resolve_proxy_url(proxy_spec, target_parsed):
    """Resolve explicit proxy or Windows/OS system proxy (skipping loopback targets)."""
    if not proxy_spec:
        return None
    if is_loopback_host(target_parsed.hostname):
        return None
    if proxy_spec != 'system':
        return proxy_spec
    proxies = getproxies()
    candidate = proxies.get(target_parsed.scheme) or proxies.get('https') or proxies.get('http') or proxies.get('all')
    if not candidate:
        return None
    if '://' not in candidate:
        candidate = 'http://' + candidate
    parsed = urlsplit(candidate)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or not parsed.port:
        return None
    return f'{parsed.scheme}://{parsed.hostname}:{parsed.port}'


class _FlexibleProxyHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS over an HTTP CONNECT proxy supporting arbitrary hosts and ports."""

    def __init__(self, proxy_url, target_host, target_port, timeout):
        super().__init__(target_host, target_port, timeout=timeout, context=ssl.create_default_context())
        self._proxy_parsed = urlsplit(proxy_url)
        self.set_tunnel(target_host, target_port)

    def connect(self):
        try:
            self.sock = socket.create_connection(
                (self._proxy_parsed.hostname, self._proxy_parsed.port),
                timeout=self.timeout,
            )
            self._tunnel()
            self.sock = self._context.wrap_socket(self.sock, server_hostname=self.host)
        except BaseException:
            self.close()
            raise


class _FlexibleProxyHTTPConnection(http.client.HTTPConnection):
    """Plain HTTP request forwarded through an HTTP proxy."""

    def __init__(self, proxy_url, target_origin, timeout):
        proxy = urlsplit(proxy_url)
        super().__init__(proxy.hostname, proxy.port, timeout=timeout)
        self._target_origin = target_origin

    def putrequest(self, method, url, skip_host=False, skip_accept_encoding=False):
        full_url = url if url.startswith(('http://', 'https://')) else self._target_origin + url
        super().putrequest(method, full_url, skip_host=skip_host, skip_accept_encoding=skip_accept_encoding)


@dataclass(frozen=True)
class FlexibleHTTPPlanningAdapter:
    """Flexible desktop HTTP/HTTPS transport supporting custom Base URLs and proxies."""

    endpoint: str
    model_id: str
    api_key_env: str
    adapter_name: str
    timeout_seconds: int = 120
    proxy_spec: str | None = None
    max_response_bytes: int = MAX_RESPONSE_BYTES

    def _connection(self, parsed):
        host = parsed.hostname
        default_port = 443 if parsed.scheme == 'https' else 80
        port = parsed.port or default_port
        proxy_url = _resolve_proxy_url(self.proxy_spec, parsed)
        if proxy_url and urlsplit(proxy_url).scheme != 'http':
            # These connectors speak plain HTTP to the proxy, including CONNECT.
            raise PlanningTransportError('endpoint_policy')
        if parsed.scheme == 'https':
            if proxy_url:
                return _FlexibleProxyHTTPSConnection(proxy_url, host, port, self.timeout_seconds)
            return http.client.HTTPSConnection(
                host, port, timeout=self.timeout_seconds, context=ssl.create_default_context(),
            )
        if proxy_url:
            origin = f'{parsed.scheme}://{parsed.netloc}'
            return _FlexibleProxyHTTPConnection(proxy_url, origin, self.timeout_seconds)
        return http.client.HTTPConnection(host, port, timeout=self.timeout_seconds)

    def plan(self, request_json):
        headers = {'Content-Type': 'application/json'}
        if self.api_key_env:
            key = os.environ.get(self.api_key_env)
            if not key or not key.strip() or any(not 33 <= ord(c) <= 126 for c in key):
                raise PlanningTransportError('credentials')
            headers['Authorization'] = 'Bearer ' + key
        parsed = urlsplit(self.endpoint)
        body = canonical_json_bytes({
            'model': self.model_id,
            'stream': False,
            'messages': [{'role': 'user', 'content': request_json}],
        })
        result = request_provider_json(self, 'POST', parsed.path or '/', headers, body)
        try:
            text = result['choices'][0]['message']['content']
            if type(text) is not str or not text.strip():
                raise ValueError
        except (KeyError, IndexError, TypeError, ValueError):
            raise PlanningTransportError('assistant_content') from None
        return PlanningResponse(response_text=text, adapter_name=self.adapter_name, model_id=self.model_id)


_FAKE_IP = ipaddress.IPv4Network("198.18.0.0/15")
SENSITIVE_PATTERN = re.compile(r"(?i)(?:\bbearer\s+\S+|\b(?:sk|gsk|ghp)-[A-Za-z0-9_-]{8,}|"
                        r"(?:api[_ -]?key|authorization|password|secret|access[_ -]?token)"
                        r"[\"']?\s*[:=]\s*[\"']?[^\s\"'}]{3,})")
_PRIVATE_KEY = re.compile(r"-----BEGIN (?:(?:RSA|EC|DSA|OPENSSH|ENCRYPTED) )?PRIVATE KEY-----|"
                          r"-----BEGIN PGP PRIVATE KEY BLOCK-----", re.IGNORECASE)


def configured_credential(env):
    value = os.environ.get(env)
    return bool(value and value.strip() and all(33 <= ord(c) <= 126 for c in value))


def sensitive_input(text, credential_envs):
    if type(text) is not str:
        return True
    try:
        text.encode("utf-8", errors="strict")
    except UnicodeError:
        return True
    if SENSITIVE_PATTERN.search(text) or _PRIVATE_KEY.search(text):
        return True
    return any(value and value in text for value in (os.environ.get(env) for env in credential_envs))


def require_public_addresses(endpoint):
    try:
        parsed = urlsplit(endpoint)
        addresses = socket.getaddrinfo(parsed.hostname, parsed.port or 443, type=socket.SOCK_STREAM)
        if not addresses:
            raise PlanningTransportError("dns_error")
        resolved = [ipaddress.ip_address(result[4][0]) for result in addresses]
        if any((getattr(address, "ipv4_mapped", None) or address) in _FAKE_IP for address in resolved):
            raise PlanningTransportError("fake_ip_tun_blocked")
        for address in resolved:
            mapped = getattr(address, "ipv4_mapped", None)
            if (getattr(address, "scope_id", None) is not None or not address.is_global or
                    address.is_multicast or address.is_reserved
                    or mapped is not None and not mapped.is_global):
                raise PlanningTransportError("endpoint_policy")
    except PlanningTransportError:
        raise
    except socket.gaierror:
        raise PlanningTransportError("dns_error") from None
    except TimeoutError:
        raise PlanningTransportError("timeout") from None
    except (OSError, ValueError, TypeError, IndexError):
        raise PlanningTransportError("connection") from None


@dataclass(frozen=True)
class RestrictedPlanningAdapter:
    delegate: OpenAICompatiblePlanningAdapter | LocalGatewayPlanningAdapter | FlexibleHTTPPlanningAdapter
    credential_env: str
    credential_envs: tuple[str, ...]
    protocol: str = 'openai-compatible'

    @property
    def adapter_name(self):
        return self.delegate.adapter_name

    @property
    def model_id(self):
        return self.delegate.model_id

    def plan(self, request_json):
        if self.protocol == 'anthropic-compatible':
            # Native turns use AgentProvider. Legacy Core planning keeps its
            # existing compatibility contract and exact transport semantics.
            raise PlanningTransportError('endpoint_policy')
        key = os.environ.get(self.credential_env) if self.credential_env else ''
        if self.credential_env and not configured_credential(self.credential_env):
            raise PlanningTransportError("credentials")
        if sensitive_input(request_json, self.credential_envs):
            raise PlanningTransportError("sensitive_content")
        # Exact endpoint admission is backend-owned. This DNS precheck rejects
        # known private routes; the frozen transport resolves again, so it is
        # not a claim of pinned-IP/DNS-rebinding protection for hostile DNS.
        if type(self.delegate) not in (LocalGatewayPlanningAdapter, RoutedPlanningAdapter, FlexibleHTTPPlanningAdapter):
            require_public_addresses(self.delegate.endpoint)
        response = self.delegate.plan(request_json)
        if (type(response) is not PlanningResponse or (key and key in response.response_text)
                or sensitive_input(response.response_text, self.credential_envs)):
            raise PlanningTransportError("sensitive_content")
        return response
