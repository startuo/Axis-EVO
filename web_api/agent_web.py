"""Keyless, SSRF-hardened read-only public web search and page fetch for Axis-Evo.

All fetched web content is strictly untrusted material and never grants tool authority.
Uses stdlib HTMLParser exclusively (no XML parsers) and never transmits local credentials
or cookies outbound.
"""
import hashlib
import html
from html.parser import HTMLParser
import http.client
import ipaddress
import os
import re
import ssl
import zlib
from urllib.parse import parse_qs, quote_plus, unquote, urljoin, urlsplit

from axis_evo.planning_adapter import PlanningTransportError
from .provider_network import (
    SENSITIVE_PATTERN,
    _FAKE_IP,
    _FlexibleProxyHTTPSConnection,
    _PRIVATE_KEY,
    _resolve_proxy_url,
    require_public_addresses,
)
from .runtime_config import is_loopback_host
from .schemas import ApiError

MAX_WEB_RESPONSE_BYTES = 512 * 1024
MAX_WEB_REDIRECTS = 3
MAX_WEB_CHARS = 24000
DEFAULT_WEB_CHARS = 12000
MAX_SEARCH_RESULTS = 8
DEFAULT_SEARCH_RESULTS = 5
MAX_ALLOWED_DOMAINS = 32
WEB_TIMEOUT_SECONDS = 15
WEB_USER_AGENT = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 AxisEvoReadOnly/0.2'
)
_REDIRECT_STATUSES = frozenset((301, 302, 303, 307, 308))
_HOST_RE = re.compile(r'^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$')
_BLOCKED_SUFFIXES = ('.localhost', '.local', '.internal', '.lan', '.home.arpa', '.localdomain')
_TEXT_MEDIA_TYPES = frozenset((
    'text/html',
    'text/plain',
    'text/markdown',
    'text/csv',
    'text/xml',
    'application/json',
    'application/ld+json',
    'application/xhtml+xml',
    'application/xml',
    'application/rss+xml',
    'application/atom+xml',
))


def _fail(code, message, status=400):
    raise ApiError(code, message, status)


def _is_ip_literal(host):
    cleaned = host.strip('[]')
    try:
        ipaddress.ip_address(cleaned)
        return True
    except ValueError:
        return False


def _validate_public_hostname(host):
    if not host or len(host) > 253 or any(ord(c) <= 32 or ord(c) >= 127 for c in host):
        _fail('WEB_URL_DENIED', '目标主机名无效。', 403)
    lower = host.rstrip('.').lower()
    if lower == 'localhost' or _is_ip_literal(lower) or is_loopback_host(lower):
        _fail('WEB_URL_DENIED', '禁止访问本机回环或字面 IP 地址。', 403)
    if any(lower.endswith(suffix) for suffix in _BLOCKED_SUFFIXES):
        _fail('WEB_URL_DENIED', '禁止访问内网或保留域名。', 403)
    if not _HOST_RE.fullmatch(lower):
        _fail('WEB_URL_DENIED', '仅允许访问标准公网域名。', 403)
    return lower


def normalize_allowed_domains(values):
    """Validate and normalize optional per-workspace web domain allowlist."""
    if type(values) is not list or len(values) > MAX_ALLOWED_DOMAINS:
        _fail('WORKSPACE_POLICY_INVALID', f'联网域名白名单最多包含 {MAX_ALLOWED_DOMAINS} 项。')
    normalized = []
    seen = set()
    for raw in values:
        if type(raw) is not str:
            _fail('WORKSPACE_POLICY_INVALID', '联网域名白名单须为字符串列表。')
        item = raw.strip().lower()
        if not item:
            continue
        if item.startswith('*.'):
            item = item[2:]
        if '://' in item or '/' in item or ':' in item or '@' in item:
            _fail('WORKSPACE_POLICY_INVALID', f'白名单域名格式无效：{raw}')
        host = _validate_public_hostname(item)
        if host not in seen:
            seen.add(host)
            normalized.append(host)
    return normalized


def validate_web_proxy(value):
    """Validate optional per-workspace web proxy preference."""
    if value in ('system', 'direct', None):
        return 'system' if value is None else value
    if type(value) is not str or len(value) > 128 or any(ord(c) <= 32 for c in value):
        _fail('WORKSPACE_POLICY_INVALID', '联网代理格式无效。')
    parsed = urlsplit(value.strip())
    if (parsed.scheme != 'http' or parsed.username or parsed.password
            or parsed.path not in ('', '/') or parsed.query or parsed.fragment
            or not is_loopback_host(parsed.hostname) or not parsed.port):
        _fail('WORKSPACE_POLICY_INVALID', '联网代理仅支持 system、direct 或本机回环 http://127.0.0.1:<端口>。')
    return f'http://{parsed.hostname}:{parsed.port}'


def _domain_allowed(host, allowed_domains):
    if not allowed_domains:
        return True
    lower = host.lower().rstrip('.')
    return any(lower == domain or lower.endswith('.' + domain) for domain in allowed_domains)


def _validate_public_url(url, *, allowed_domains=(), proxy_url=None):
    if type(url) is not str or not url.strip() or len(url) > 2048 or any(ord(c) < 32 for c in url):
        _fail('WEB_URL_DENIED', '请提供有效的 HTTPS 公网网址。', 403)
    parsed = urlsplit(url.strip())
    if parsed.scheme.lower() != 'https':
        _fail('WEB_URL_DENIED', '只读联网抓取仅允许 HTTPS 协议。', 403)
    if parsed.username is not None or parsed.password is not None:
        _fail('WEB_URL_DENIED', '网址不允许包含认证信息。', 403)
    try:
        port = parsed.port
    except ValueError:
        _fail('WEB_URL_DENIED', '网址端口无效。', 403)
    if port not in (None, 443):
        _fail('WEB_URL_DENIED', '只读联网抓取仅允许标准 443 端口。', 403)
    host = _validate_public_hostname(parsed.hostname or '')
    if not _domain_allowed(host, allowed_domains):
        _fail('WEB_DOMAIN_NOT_ALLOWED', f'目标域名 {host} 不在当前工作区的联网白名单内。', 403)
    if proxy_url is None:
        try:
            require_public_addresses(f'https://{host}:443/')
        except PlanningTransportError as error:
            if error.category == 'fake_ip_tun_blocked':
                _fail('WEB_PROXY_REQUIRED', '检测到本机 Fake-IP/TUN 虚拟地址，请在工作区联网设置中选择“跟随系统代理”或指定本机代理端口。', 502)
            if error.category == 'endpoint_policy':
                _fail('WEB_URL_DENIED', '目标域名解析到了内网或保留 IP，已拦截。', 403)
            if error.category == 'dns_error':
                _fail('WEB_FETCH_FAILED', f'无法解析目标域名 {host}。', 502)
            _fail('WEB_FETCH_FAILED', '公网连接校验失败。', 502)
    return parsed, host


def _read_bounded_body(response, max_bytes):
    """Read HTTP response body up to max_bytes, safely handling gzip if server ignores identity."""
    raw = response.read(max_bytes + 1)
    truncated = len(raw) > max_bytes
    if truncated:
        raw = raw[:max_bytes]
    encoding = (response.headers.get('Content-Encoding') or '').split(',')[0].strip().lower()
    if encoding == 'gzip':
        try:
            decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
            data = decompressor.decompress(raw, max_bytes + 1)
            if len(data) > max_bytes or decompressor.unconsumed_tail:
                truncated = True
                data = data[:max_bytes]
            return data, truncated
        except zlib.error:
            _fail('WEB_FETCH_FAILED', '网页压缩内容解码失败。', 502)
    elif encoding and encoding not in ('identity', ''):
        _fail('WEB_FETCH_FAILED', f'不支持的网页内容编码：{encoding}。', 502)
    return raw, truncated


def _default_transport(parsed, host, *, proxy_url, timeout, max_bytes, headers):
    connection = response = None
    try:
        if proxy_url:
            if urlsplit(proxy_url).scheme != 'http':
                _fail('WEB_PROXY_INVALID', '仅支持通过 HTTP CONNECT 本机代理访问公网。', 403)
            connection = _FlexibleProxyHTTPSConnection(proxy_url, host, 443, timeout)
        else:
            connection = http.client.HTTPSConnection(
                host, 443, timeout=timeout, context=ssl.create_default_context(),
            )
        target = parsed.path or '/'
        if parsed.query:
            target = f'{target}?{parsed.query}'
        connection.request('GET', target, headers={
            'User-Agent': WEB_USER_AGENT,
            'Accept': 'text/html,application/xhtml+xml,text/plain,application/json;q=0.9,*/*;q=0.1',
            'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
            'Accept-Encoding': 'identity',
            'Connection': 'close',
            **(headers or {}),
        })
        response = connection.getresponse()
        location = response.headers.get('Location')
        content_type = response.headers.get('Content-Type') or ''
        if response.status in _REDIRECT_STATUSES and location:
            return response.status, {'Location': location, 'Content-Type': content_type}, b'', False
        body, truncated = _read_bounded_body(response, max_bytes)
        return response.status, {'Location': location or '', 'Content-Type': content_type}, body, truncated
    except ApiError:
        raise
    except TimeoutError:
        _fail('WEB_FETCH_TIMEOUT', '公网请求超时，请检查网络或代理设置。', 504)
    except ssl.SSLError:
        _fail('WEB_TLS_ERROR', '目标站点的 TLS 证书验证失败。', 502)
    except (OSError, http.client.HTTPException):
        _fail('WEB_FETCH_FAILED', '无法连接到目标公网站点，请检查网络或代理状态。', 502)
    finally:
        for resource in (response, connection):
            close = getattr(resource, 'close', None)
            if close is not None:
                try:
                    close()
                except (OSError, http.client.HTTPException):
                    pass


def _resolve_web_proxy(proxy_spec, parsed):
    if proxy_spec == 'direct':
        return None
    effective = 'system' if not proxy_spec else proxy_spec
    return _resolve_proxy_url(effective, parsed)


def _http_get_public(url, *, allowed_domains=(), proxy_spec='system', timeout=WEB_TIMEOUT_SECONDS,
                     max_bytes=MAX_WEB_RESPONSE_BYTES, headers=None, transport=None):
    current = url.strip()
    sender = transport or _default_transport
    for _ in range(MAX_WEB_REDIRECTS + 1):
        parsed_probe = urlsplit(current)
        proxy_url = _resolve_web_proxy(proxy_spec, parsed_probe) if transport is None else None
        parsed, host = _validate_public_url(
            current,
            allowed_domains=allowed_domains,
            proxy_url=proxy_url if transport is None else 'http://127.0.0.1:0',
        )
        # Direct mode DNS check runs inside _validate_public_url when transport is None and proxy_url is None.
        status, resp_headers, body, truncated = sender(
            parsed, host, proxy_url=proxy_url, timeout=timeout, max_bytes=max_bytes, headers=headers,
        )
        if status in _REDIRECT_STATUSES:
            location = (resp_headers.get('Location') or '').strip()
            if not location:
                _fail('WEB_FETCH_FAILED', '目标站点返回了空的重定向地址。', 502)
            current = urljoin(current, location)
            continue
        return current, status, resp_headers, body, truncated
    _fail('WEB_REDIRECT_LIMIT', f'重定向次数超过上限（{MAX_WEB_REDIRECTS} 次）。', 502)


def _decode_text(body, content_type):
    charset = 'utf-8'
    match = re.search(r'charset\s*=\s*["\']?([A-Za-z0-9._-]+)', content_type or '', re.IGNORECASE)
    if match:
        candidate = match.group(1).strip()
        try:
            b''.decode(candidate)
            charset = candidate
        except LookupError:
            charset = 'utf-8'
    return body.decode(charset, errors='replace')


def _media_type(content_type):
    return (content_type or 'text/plain').split(';', 1)[0].strip().lower()


def _scrub_web_text(text, credential_envs=()):
    """Ensure fetched web docs never echo configured local secrets or trip token filters."""
    for env in credential_envs:
        value = os.environ.get(env)
        if value and value in text:
            _fail('SENSITIVE_CONTENT', '网页返回内容与本地凭据冲突，已拦截。', 403)
    cleaned = _PRIVATE_KEY.sub('[WEB_EXAMPLE_KEY_REDACTED]', text)
    cleaned = SENSITIVE_PATTERN.sub('[WEB_EXAMPLE_TOKEN_REDACTED]', cleaned)
    return cleaned


class _ReadableHtmlParser(HTMLParser):
    """Pure stdlib HTML-to-readable-text extractor."""

    _SKIP_TAGS = frozenset(('script', 'style', 'noscript', 'svg', 'template', 'iframe', 'object', 'canvas'))
    _BLOCK_TAGS = frozenset((
        'p', 'div', 'section', 'article', 'main', 'header', 'footer', 'aside', 'nav',
        'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'li', 'tr', 'br', 'hr', 'pre', 'blockquote', 'dt', 'dd',
    ))

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self._title_parts = []
        self._parts = []

    def handle_starttag(self, tag, attrs):
        lower = tag.lower()
        if lower in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if lower == 'title':
            self._in_title = True
        elif self._skip_depth == 0 and lower in self._BLOCK_TAGS:
            self._parts.append('\n')
            if lower == 'li':
                self._parts.append('- ')

    def handle_endtag(self, tag):
        lower = tag.lower()
        if lower in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if lower == 'title':
            self._in_title = False
        elif self._skip_depth == 0 and lower in self._BLOCK_TAGS:
            self._parts.append('\n')

    def handle_data(self, data):
        if self._in_title:
            self._title_parts.append(data)
            return
        if self._skip_depth > 0:
            return
        if data:
            self._parts.append(data)

    def result(self):
        title = re.sub(r'\s+', ' ', ''.join(self._title_parts)).strip()[:200]
        raw = ''.join(self._parts)
        lines = []
        for line in raw.splitlines():
            compact = re.sub(r'[ \t\f\v]+', ' ', line).strip()
            if compact:
                lines.append(compact)
        return title, '\n'.join(lines)


class _DuckDuckGoHtmlParser(HTMLParser):
    """Parse DuckDuckGo HTML search results without external dependencies."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.results = []
        self._capture = None
        self._buf = []
        self._current = None

    @staticmethod
    def _classes(attrs):
        for key, value in attrs:
            if key == 'class' and value:
                return set(value.split())
        return set()

    @staticmethod
    def _href(attrs):
        for key, value in attrs:
            if key == 'href' and value:
                return value
        return ''

    @staticmethod
    def _unwrap_url(href):
        if not href:
            return ''
        if href.startswith('//'):
            href = 'https:' + href
        parsed = urlsplit(href)
        if 'duckduckgo.com' in (parsed.hostname or '').lower() and parsed.path.startswith('/l/'):
            target = parse_qs(parsed.query).get('uddg', [''])[0]
            return unquote(target) if target else ''
        return href

    def handle_starttag(self, tag, attrs):
        classes = self._classes(attrs)
        if tag == 'a' and 'result__a' in classes:
            url = self._unwrap_url(self._href(attrs))
            self._current = {'title': '', 'url': url, 'snippet': ''}
            self._capture = 'title'
            self._buf = []
        elif 'result__snippet' in classes and self._current is not None:
            self._capture = 'snippet'
            self._buf = []

    def handle_endtag(self, tag):
        if self._capture == 'title' and tag == 'a' and self._current is not None:
            self._current['title'] = re.sub(r'\s+', ' ', ''.join(self._buf)).strip()[:240]
            self.results.append(self._current)
            self._capture = None
            self._buf = []
        elif self._capture == 'snippet' and tag in ('a', 'div', 'span') and self._current is not None:
            self._current['snippet'] = re.sub(r'\s+', ' ', ''.join(self._buf)).strip()[:400]
            self._capture = None
            self._buf = []

    def handle_data(self, data):
        if self._capture:
            self._buf.append(data)


class _BingHtmlParser(HTMLParser):
    """Parse Bing HTML search results cleanly as a keyless fallback."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.results = []
        self._in_algo = False
        self._algo_depth = 0
        self._in_h2 = False
        self._capture = None
        self._buf = []
        self._current = None

    @staticmethod
    def _classes(attrs):
        for key, value in attrs:
            if key == 'class' and value:
                return set(value.split())
        return set()

    @staticmethod
    def _href(attrs):
        for key, value in attrs:
            if key == 'href' and value:
                return value
        return ''

    def handle_starttag(self, tag, attrs):
        classes = self._classes(attrs)
        if tag == 'li' and 'b_algo' in classes:
            self._in_algo = True
            self._algo_depth = 1
            self._current = {'title': '', 'url': '', 'snippet': ''}
            return
        if not self._in_algo:
            return
        if tag == 'li':
            self._algo_depth += 1
        elif tag == 'h2':
            self._in_h2 = True
        elif tag == 'a' and self._in_h2 and self._current and not self._current['url']:
            self._current['url'] = self._href(attrs)
            self._capture = 'title'
            self._buf = []
        elif tag == 'p' and self._current and self._current['url'] and not self._current['snippet']:
            self._capture = 'snippet'
            self._buf = []

    def handle_endtag(self, tag):
        if not self._in_algo:
            return
        if self._capture == 'title' and tag == 'a' and self._current is not None:
            self._current['title'] = re.sub(r'\s+', ' ', ''.join(self._buf)).strip()[:240]
            self._capture = None
            self._buf = []
        elif self._capture == 'snippet' and tag == 'p' and self._current is not None:
            self._current['snippet'] = re.sub(r'\s+', ' ', ''.join(self._buf)).strip()[:400]
            self._capture = None
            self._buf = []
        elif tag == 'h2':
            self._in_h2 = False
        elif tag == 'li':
            self._algo_depth -= 1
            if self._algo_depth <= 0:
                if self._current and self._current['url'] and self._current['title']:
                    self.results.append(self._current)
                self._in_algo = False
                self._current = None

    def handle_data(self, data):
        if self._capture:
            self._buf.append(data)


def _filter_search_results(items, *, max_results, allowed_domains, credential_envs):
    cleaned = []
    seen = set()
    for item in items:
        raw_url = html.unescape((item.get('url') or '').strip())
        if not raw_url:
            continue
        try:
            # Validate syntax, HTTPS, non-loopback/private host, and allowlist without DNS overhead per result.
            parsed, host = _validate_public_url(
                raw_url, allowed_domains=allowed_domains, proxy_url='http://127.0.0.1:0',
            )
        except ApiError:
            continue
        canonical_url = parsed.geturl()
        if canonical_url in seen:
            continue
        seen.add(canonical_url)
        title = _scrub_web_text(item.get('title') or host, credential_envs)[:240]
        snippet = _scrub_web_text(item.get('snippet') or '', credential_envs)[:400]
        cleaned.append({'title': title, 'url': canonical_url, 'domain': host, 'snippet': snippet})
        if len(cleaned) >= max_results:
            break
    return cleaned


def fetch_public_url(url, *, allowed_domains=(), max_chars=DEFAULT_WEB_CHARS, proxy_spec='system',
                     credential_envs=(), transport=None):
    """Fetch one public HTTPS page/text resource under SSRF and size limits."""
    if type(max_chars) is not int or not 200 <= max_chars <= MAX_WEB_CHARS:
        _fail('WEB_ARGUMENTS_INVALID', f'maxChars 须在 200 到 {MAX_WEB_CHARS} 之间。')
    domains = normalize_allowed_domains(list(allowed_domains)) if allowed_domains else []
    final_url, status, headers, body, raw_truncated = _http_get_public(
        url, allowed_domains=domains, proxy_spec=proxy_spec, transport=transport,
    )
    if not 200 <= status < 300:
        _fail('WEB_FETCH_HTTP_ERROR', f'目标网页返回 HTTP {status}。', 502)
    ctype = headers.get('Content-Type') or 'text/plain'
    media = _media_type(ctype)
    if media not in _TEXT_MEDIA_TYPES and not media.startswith('text/'):
        _fail('WEB_UNSUPPORTED_CONTENT_TYPE', f'仅支持读取文本或网页内容，当前类型为 {media}。', 415)
    decoded = _decode_text(body, ctype)
    if media in ('text/html', 'application/xhtml+xml'):
        parser = _ReadableHtmlParser()
        parser.feed(decoded)
        parser.close()
        title, extracted = parser.result()
    else:
        title, extracted = '', decoded.strip()
    title = _scrub_web_text(title, credential_envs)
    extracted = _scrub_web_text(extracted, credential_envs)
    text_truncated = len(extracted) > max_chars
    return {
        'url': url.strip(),
        'finalUrl': final_url,
        'statusCode': status,
        'contentType': media,
        'title': title,
        'content': extracted[:max_chars],
        'totalChars': len(extracted),
        'truncated': raw_truncated or text_truncated,
        'contentSha256': hashlib.sha256(body).hexdigest(),
        'trust': 'UNTRUSTED_WEB_CONTENT',
    }


def search_public_web(query, *, max_results=DEFAULT_SEARCH_RESULTS, allowed_domains=(),
                      proxy_spec='system', credential_envs=(), transport=None):
    """Search the public web via keyless HTML endpoints (DuckDuckGo primary, Bing fallback)."""
    if type(query) is not str or not query.strip() or len(query.strip()) > 200 or any(ord(c) < 32 for c in query):
        _fail('WEB_ARGUMENTS_INVALID', '搜索词须为 1 到 200 字符的非空文本。')
    if type(max_results) is not int or not 1 <= max_results <= MAX_SEARCH_RESULTS:
        _fail('WEB_ARGUMENTS_INVALID', f'maxResults 须在 1 到 {MAX_SEARCH_RESULTS} 之间。')
    domains = normalize_allowed_domains(list(allowed_domains)) if allowed_domains else []
    cleaned_query = query.strip()
    effective_query = f'{cleaned_query} site:{domains[0]}' if len(domains) == 1 else cleaned_query
    encoded = quote_plus(effective_query)

    engines = (
        ('duckduckgo', f'https://html.duckduckgo.com/html/?q={encoded}', _DuckDuckGoHtmlParser),
        ('bing', f'https://www.bing.com/search?q={encoded}&setlang=zh-Hans', _BingHtmlParser),
    )
    last_error = None
    for engine_name, endpoint, parser_cls in engines:
        try:
            # Search engine endpoints themselves are fixed official hosts; allowed_domains filters result URLs.
            _, status, headers, body, _ = _http_get_public(
                endpoint, allowed_domains=(), proxy_spec=proxy_spec, transport=transport,
            )
            if not 200 <= status < 300:
                last_error = ApiError('WEB_SEARCH_UNAVAILABLE', f'搜索通道 {engine_name} 返回 HTTP {status}。', 502)
                continue
            decoded = _decode_text(body, headers.get('Content-Type') or 'text/html')
            parser = parser_cls()
            parser.feed(decoded)
            parser.close()
            results = _filter_search_results(
                parser.results,
                max_results=max_results,
                allowed_domains=domains,
                credential_envs=credential_envs,
            )
            if results or engine_name == engines[-1][0]:
                return {
                    'query': cleaned_query,
                    'engine': engine_name,
                    'results': results,
                    'resultCount': len(results),
                    'filteredByAllowedDomains': bool(domains),
                    'trust': 'UNTRUSTED_WEB_CONTENT',
                }
        except ApiError as error:
            last_error = error
            continue
    if last_error is not None:
        raise last_error
    return {
        'query': cleaned_query,
        'engine': 'duckduckgo',
        'results': [],
        'resultCount': 0,
        'filteredByAllowedDomains': bool(domains),
        'trust': 'UNTRUSTED_WEB_CONTENT',
    }
