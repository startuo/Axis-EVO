"""Extract inert text from RTF and EML without executing embedded material."""

from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
import re

from .agent_workspace import fail
from .memory.redaction import MemoryFault, redact_for_export

_RTF_TOKEN = re.compile(r"\\(?:'([a-fA-F0-9]{2})|([a-zA-Z]+)(-?[0-9]+)? ?|(.))|([{}])|([^\\{}]+)", re.S)
_RTF_DESTINATIONS = {'fonttbl','colortbl','stylesheet','info','pict','object','objdata','field','filetbl',
                     'header','footer','listtable','listoverridetable','datastore','themedata'}


def rtf_preview(raw, budget):
    if not raw.startswith(b'{\\rtf'):
        fail('DOCUMENT_INVALID', '此文件不含有效 RTF 文件头。', 422)
    source = raw.decode('latin-1')
    states, pieces = [], []
    hidden, fallback_length, skip = False, 1, 0
    codec = 'cp1252'
    pos = 0
    while pos < len(source) and budget.remaining:
        match = _RTF_TOKEN.match(source, pos)
        if match is None:
            fail('DOCUMENT_INVALID', 'RTF 控制字不完整。', 422)
        pos = match.end()
        hex_value, word, argument, symbol, brace, literal = match.groups()
        if brace == '{':
            states.append((hidden, fallback_length, codec))
            if len(states) > 128:
                fail('DOCUMENT_EXPANSION_LIMIT', 'RTF 分组嵌套过深。', 413)
        elif brace == '}':
            if not states:
                fail('DOCUMENT_INVALID', 'RTF 分组不匹配。', 422)
            hidden, fallback_length, codec = states.pop()
        elif symbol == '*' or word in _RTF_DESTINATIONS:
            hidden = True
        elif word == 'bin':
            if not argument or len(argument) > 8 or not 0 <= int(argument) <= len(source)-pos:
                fail('DOCUMENT_INVALID', 'RTF 二进制范围无效。', 422)
            pos += int(argument)
        elif not hidden:
            if word == 'ansicpg' and argument in ('1250','1251','1252','936','950'):
                codec = 'cp'+argument
            elif word == 'uc' and argument and len(argument) <= 2:
                fallback_length = min(16, max(0, int(argument)))
            elif word == 'u' and argument and len(argument) <= 6:
                pieces.append(budget.take(chr(int(argument) & 65535)))
                skip = fallback_length
            elif word in ('par','line','tab'):
                pieces.append(budget.take('\t' if word=='tab' else '\n'))
            elif hex_value or literal is not None or symbol in ('\\','{','}','~','_','-'):
                if hex_value:
                    encoded = bytearray([int(hex_value,16)])
                    while pos+4 <= len(source) and source.startswith("\\'",pos):
                        following = _RTF_TOKEN.match(source,pos)
                        if not following or not following[1]:
                            break
                        encoded.append(int(following[1],16))
                        pos = following.end()
                elif literal is not None:
                    encoded = literal.replace('\n','').replace('\r','').encode('latin-1')
                else:
                    encoded = {'~':' ', '_':'-', '-':''}.get(symbol,symbol).encode('latin-1')
                pieces.append(budget.take(encoded[skip:].decode(codec,'replace')))
                skip = max(0,skip-len(encoded))
    if budget.remaining and states:
        fail('DOCUMENT_INVALID', 'RTF 分组不完整。', 422)
    budget.truncated |= pos < len(source)
    text = ''.join(pieces).encode('utf-16-le', 'surrogatepass').decode('utf-16-le', 'replace')
    return {'kind':'rich_text','text':text}


class _VisibleText(HTMLParser):
    _blocks = {'p','br','section','div','li','tr','blockquote','h1','h2','h3','h4','h5','h6'}
    _hidden = {'script','style','template','head','iframe','object','noscript'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = []
        self.pieces = []

    def handle_starttag(self, name, attrs):
        if name in self._hidden:
            self.hidden.append(name)
        elif name in self._blocks and not self.hidden:
            self.pieces.append('\n')

    def handle_endtag(self, name):
        if self.hidden:
            if self.hidden[-1] == name:
                self.hidden.pop()
        elif name in self._blocks:
            self.pieces.append('\n')

    def handle_data(self, data):
        if not self.hidden:
            self.pieces.append(data)

    def text(self):
        return '\n'.join(line for raw in ''.join(self.pieces).splitlines() if (line := ' '.join(raw.split())))


def public_excerpt(text):
    try:
        return redact_for_export(text)
    except MemoryFault:
        return '[敏感信息已隐藏]'


def mail_preview(raw, budget):
    message = BytesParser(policy=policy.default).parsebytes(raw)
    if not any(message.get(key) is not None for key in ('From','To','Subject','Date','Message-ID')):
        fail('DOCUMENT_INVALID', '未找到电子邮件头信息。', 422)
    headers = {}
    for field in ('From','To','Subject','Date'):
        value = str(message.get(field, ''))
        if field in ('From', 'To'):
            value = re.sub(r'[\w.!#$%&*+\-/=?^_\x60{|}~]+@[\w.-]+', '[邮箱已隐藏]', value)
        headers[field] = budget.take(public_excerpt(value[:512]))
    parts, pending = [], [(message, 0)]
    while pending:
        part, depth = pending.pop()
        parts.append(part)
        if len(parts) > 2048 or depth > 32:
            fail('DOCUMENT_EXPANSION_LIMIT', '电子邮件部件过多或嵌套过深。', 413)
        if part.is_multipart() and part.get_content_disposition() != 'attachment':
            pending.extend((child, depth+1) for child in reversed(part.get_payload()))
    alternatives = {media:next((part for part in parts if part.get_content_type()==media
                    and not part.get_filename() and part.get_content_disposition()!='attachment'), None)
                    for media in ('text/plain','text/html')}
    part = alternatives['text/plain'] or alternatives['text/html']
    text = ''
    if part is not None:
        payload = part.get_payload(decode=True) or b''
        try:
            text = payload.decode(part.get_content_charset() or 'utf-8', 'replace')
        except LookupError:
            text = payload.decode('utf-8', 'replace')
        if part.get_content_type() == 'text/html':
            parser = _VisibleText()
            parser.feed(text)
            text = parser.text()
    text = budget.take(text)
    attachments = []
    for part in parts:
        if part.get_filename() or part.get_content_disposition()=='attachment':
            name = (part.get_filename() or '未命名附件').replace('\\','/').rsplit('/',1)[-1]
            attachments.append({'name':budget.take(public_excerpt(name[:180])),
                                'sizeBytes':len(part.get_payload(decode=True) or b'') if not part.is_multipart() else None})
    return {'kind':'email','headers':headers,'text':text,'attachments':attachments}
