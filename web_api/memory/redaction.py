"""Sensitive inputs are rejected before they reach any memory ledger."""
import re


class MemoryFault(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


_SECRET = re.compile(
    r'(?i)\b(?:sk-[\w.-]{8,}|ghp_[\w]{8,}|github_pat_[\w]{8,}|AKIA[A-Z0-9]{16})\b'
    r'|\bbearer[ \t]+[\w.+/=-]{6,}'
    r'|-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----'
    r'|://[^\s/:@]+:[^\s/@]+@'
)
_ASSIGNMENT = re.compile(
    r'(?im)^\s*(?:export[ \t]+)?[\w]*(?:API_KEY|SECRET|TOKEN)[\w]*[ \t]*=[ \t]*([^\r\n]+)'
)
_PLACEHOLDER = re.compile(r'(?i)(?:example|placeholder|changeme|your[_-][\w-]+|\$\{\w+\}|<[^<>]+>|\*+)\Z')
_LOCAL_PATH = re.compile(r'(?i)(?:\b[a-z]:[\\/]|/(?:home|Users)/)[^\s<>|"\']+')


def scan_sensitive_text(text):
    if _SECRET.search(text) or any(not _PLACEHOLDER.fullmatch(match[1].split('#', 1)[0].strip().strip('"\''))
                                   for match in _ASSIGNMENT.finditer(text)):
        raise MemoryFault('MEMORY_SECRET_BLOCKED', '记忆含疑似凭据，已拒绝保存。', 422)


def redact_for_export(text):
    scan_sensitive_text(text)
    return _LOCAL_PATH.sub('[local path]', text)
