"""Bounded archive indexing, text member reads and EPUB spine extraction."""

from contextlib import contextmanager
import gzip
from io import BytesIO
from pathlib import PurePosixPath
import posixpath
import stat
import tarfile
from urllib.parse import unquote, urlsplit
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from .agent_workspace import fail, relative_path
from .schemas import ApiError

MAX_MEMBERS = 2_048
MAX_MEMBER_TEXT = 512 * 1024


def _archive_path(name):
    if len(name) > 512:
        fail('DOCUMENT_ARCHIVE_PATH', '归档成员路径无效。', 422)
    while name.startswith('./'):
        name = name[2:]
    path = PurePosixPath(name)
    if (not name or path.is_absolute() or '\\' in name or ':' in name
            or any(ord(char) < 32 or ord(char) == 127 for char in name)
            or any(part in ('', '.', '..') for part in name.rstrip('/').split('/'))):
        fail('DOCUMENT_ARCHIVE_PATH', '归档成员路径无效。', 422)
    return path.as_posix()


@contextmanager
def _archive(raw, extension, limit):
    members, keys = {}, set()
    expanded = 0

    def add(raw_name, info, size, packed, directory):
        nonlocal expanded
        name = _archive_path(raw_name)
        key = name.casefold()
        if key in keys:
            fail('DOCUMENT_ARCHIVE_PATH', '归档存在重名成员。', 422)
        keys.add(key)
        expanded += size
        if len(keys) > MAX_MEMBERS or expanded > limit:
            fail('DOCUMENT_EXPANSION_LIMIT', '归档超过成员数量或解压上限。', 413)
        members[name] = (info, size, packed, directory)

    if extension in ('.zip', '.epub'):
        with ZipFile(BytesIO(raw)) as archive:
            for info in archive.infolist():
                if info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
                    fail('DOCUMENT_FORMAT_UNSUPPORTED', '归档预览支持未压缩或 Deflate 成员。', 415)
                mode = stat.S_IFMT(info.external_attr >> 16)
                if info.flag_bits & 1 or mode not in (0, stat.S_IFREG, stat.S_IFDIR):
                    fail('DOCUMENT_ACTIVE_CONTENT', '归档中的加密成员、链接或特殊文件无法预览。', 422)
                if info.file_size > 1024 * 1024 and info.file_size > max(info.compress_size, 1) * 200:
                    fail('DOCUMENT_EXPANSION_LIMIT', '归档成员的压缩倍率超过预览上限。', 413)
                add(info.orig_filename, info, info.file_size, info.compress_size, info.is_dir())
            yield members, archive.open
    else:
        if extension in ('.tar.gz', '.tgz'):
            with gzip.GzipFile(fileobj=BytesIO(raw)) as stream:
                raw = stream.read(limit + 1)
            if len(raw) > limit:
                fail('DOCUMENT_EXPANSION_LIMIT', '归档超过解压上限。', 413)
        with tarfile.open(fileobj=BytesIO(raw), mode='r:') as archive:
            for info in archive:
                if info.isdir() and info.name in ('.', './'):
                    continue
                if not (info.isfile() or info.isdir()) or info.issparse():
                    fail('DOCUMENT_ACTIVE_CONTENT', '归档中的链接或特殊文件无法预览。', 422)
                add(info.name, info, info.size, info.size if extension == '.tar' else None, info.isdir())
            yield members, archive.extractfile


def _part(members, opener, name):
    if name not in members or members[name][3]:
        fail('DOCUMENT_MEMBER_MISSING', '归档中没有该普通文件成员。', 404)
    info, size, _, _ = members[name]
    if size > MAX_MEMBER_TEXT:
        fail('DOCUMENT_EXPANSION_LIMIT', '选中成员超过读取上限。', 413)
    with opener(info) as stream:
        raw = stream.read(MAX_MEMBER_TEXT + 1)
    if len(raw) != size:
        fail('DOCUMENT_INVALID', '归档成员大小与目录记录不一致。', 422)
    return raw


def archive_preview(raw, extension, budget, limit, *, start, count, member_path):
    with _archive(raw, extension, limit) as (members, opener):
        total = len(members)
        if member_path is not None:
            requested = relative_path(_archive_path(member_path))
            payload = _part(members, opener, requested)
            if b'\0' in payload:
                fail('DOCUMENT_MEMBER_TYPE', '此成员无法作为 UTF-8 文本读取。', 415)
            return {'kind':'archive','totalMembers':total,'startRow':1,'nextRow':None,'members':[],
                    'memberPath':requested,'memberText':budget.take(payload.decode('utf-8-sig'))}
        if start > max(1, total):
            fail('DOCUMENT_RANGE_INVALID', '请选择归档目录实际范围内的行。')
        entries = sorted(members.items(), key=lambda item:item[0].casefold())[start-1:start-1+count]
        visible = []
        for name, (_, size, packed, directory) in entries:
            try:
                text = not directory and size <= MAX_MEMBER_TEXT and relative_path(name) == name
            except ApiError:
                text = False
            visible.append({'path':name,'sizeBytes':size,'compressedBytes':packed,
                            'directory':directory,'readableText':text})
        return {'kind':'archive','totalMembers':total,'startRow':start,'members':visible,
                'nextRow':start+len(entries) if start-1+len(entries)<total else None}


def _book_path(parent, href):
    uri = urlsplit(href)
    path = unquote(uri.path)
    if uri.scheme or uri.netloc or uri.query or not path or path.startswith('/'):
        fail('DOCUMENT_ARCHIVE_PATH', '电子书引用必须位于归档内。', 422)
    return _archive_path(posixpath.normpath(posixpath.join(parent, path)))


def _book_text(body):
    if body is None:
        return ''
    hidden = {'script','style','template','iframe','object','noscript'}
    blocks = {'p','br','section','div','li','tr','blockquote','h1','h2','h3','h4','h5','h6'}
    pieces, stack = [], [(body, False)]
    while stack:
        element, done = stack.pop()
        tag = element.tag.split('}')[-1]
        if done:
            if tag in blocks:
                pieces.append('\n')
            pieces.append(element.tail or '')
        elif tag in hidden:
            pieces.append(element.tail or '')
        else:
            if tag in blocks:
                pieces.append('\n')
            pieces.append(element.text or '')
            stack.append((element, True))
            stack.extend((child, False) for child in reversed(element))
    return '\n'.join(line for raw in ''.join(pieces).splitlines() if (line := ' '.join(raw.split())))


def book_preview(raw, budget, limit, start, end, window, safe_xml):
    with _archive(raw, '.epub', limit) as (members, opener):
        def xml(name):
            return safe_xml(_part(members, opener, name))
        if 'META-INF/encryption.xml' in members:
            fail('DOCUMENT_ACTIVE_CONTENT', '电子书含加密成员。', 422)
        container = xml('META-INF/container.xml')
        root = container.find('.//{*}rootfile')
        if root is None or not root.get('full-path'):
            fail('DOCUMENT_INVALID', '电子书缺少目录位置。', 422)
        package_path = _book_path('', root.get('full-path'))
        package = xml(package_path)
        parent = posixpath.dirname(package_path)
        manifest = {item.get('id'):item.get('href') for item in package.findall('.//{*}manifest/{*}item')
                    if item.get('href') and item.get('media-type') in ('application/xhtml+xml','text/html')}
        chapters = [manifest[entry.get('idref')] for entry in package.findall('.//{*}spine/{*}itemref')
                    if entry.get('idref') in manifest]
        pages = []
        for index in window(len(chapters), start, end):
            name = _book_path(parent, chapters[index])
            document = xml(name)
            title = document.find('.//{*}title')
            pages.append({'page':index+1,'title':budget.take(''.join(title.itertext()) if title is not None else name),
                          'text':budget.take(_book_text(document.find('.//{*}body')))})
            if budget.truncated:
                break
        last = pages[-1]['page'] if pages else 0
        return {'kind':'ebook','totalPages':len(chapters),'pages':pages,
                'nextPage':last+1 if last<len(chapters) else None}
