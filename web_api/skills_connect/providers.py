"""Explicit transports only. No provider payloads, URLs or headers in receipts."""
from dataclasses import dataclass
from http.client import HTTPException
import json
import math
import os
import re
import subprocess
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from . import codex_cli
from .auditor import tokens
from .managed import require


class BudgetStop(Exception):
    def __init__(self, spent=None):
        self.spent = spent


class Unverified(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


@dataclass(frozen=True)
class Usage:
    input: int
    output: int
    cache_read: int = 0
    cache_creation: int = 0

    def __post_init__(self):
        require(all(type(n) is int and 0 <= n <= 2**31 for n in vars(self).values()))

    @property
    def uncached(self):
        return self.input + self.output

    @property
    def total(self):
        return self.uncached + self.cache_read + self.cache_creation


def _opt_int(mapping, key):
    value = mapping.get(key)
    return 0 if value is None else value


def usage(kind, data):
    if kind == "codex-cli":
        # Codex includes cached tokens in its input count. Only explicit null
        # (or an omitted optional cache count) denotes zero.
        require("input_tokens" in data and "output_tokens" in data)
        total = _opt_int(data, "input_tokens")
        cached = _opt_int(data, "cached_input_tokens")
        require(type(total) is int and type(cached) is int and 0 <= cached <= total <= 2**31)
        return Usage(total-cached, _opt_int(data, "output_tokens"), cached)
    if kind == "anthropic":
        return Usage(data["input_tokens"], data["output_tokens"],
                     _opt_int(data, "cache_read_input_tokens"),
                     _opt_int(data, "cache_creation_input_tokens"))
    detail = data.get("prompt_tokens_details")
    if detail is None:
        detail = {}
    require(type(detail) is dict)
    read, created = _opt_int(detail, "cached_tokens"), _opt_int(detail, "cache_write_tokens")
    require(type(data["prompt_tokens"]) is int and type(read) is int and type(created) is int)
    return Usage(data["prompt_tokens"]-read-created, data["completion_tokens"], read, created)


def loopback_proxy(value):
    match = re.fullmatch(r"http://(127\.0\.0\.1|localhost|\[::1\]):([1-9][0-9]{0,4})", value, re.ASCII)
    require(match and int(match[2]) <= 65535)
    # Do not resolve a local alias via DNS or let NO_PROXY override this choice.
    return match[1].replace("localhost", "127.0.0.1") + ":" + match[2]


class Runner:
    def __init__(self, kind, caps, *, base_url=None, model=None, timeout=None, micros_per_token=None,
                 max_output=2048, proxy=None, temperature=0.0, codex_bin=None):
        require(codex_bin is None or kind == "codex-cli")
        if timeout is None:
            timeout = 120 if kind == "codex-cli" else 30
        require(type(temperature) in (float, int) and 0 <= temperature <= 1)
        self.temperature = float(temperature)
        self.proxy = loopback_proxy(proxy) if proxy is not None else None
        self.kind, self.caps = kind, caps
        self.used = dict(calls=0, allTokens=0, uncachedTokens=0, costMicros=0, usageUnknown=False)
        self.rate = 0
        self.timeout, self.max_output = timeout, max_output
        if kind == "mock":
            return
        require(type(timeout) in (int, float) and 0 < timeout <= 300 and math.isfinite(timeout)
                and type(max_output) is int and 1 <= max_output <= 65536)
        if kind == "codex-cli":
            require(base_url is None and not self.temperature)
            require(model is None or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", model))
            self.rate = 0 if micros_per_token is None else micros_per_token
            require(type(self.rate) is int and 0 <= self.rate <= 1000000)
            self.binary = codex_cli.discover(codex_bin)
            self.model = model
            return
        require(kind in ("anthropic", "openai") and base_url and model)
        url = urlsplit(base_url)
        local = url.hostname in ("localhost", "127.0.0.1", "::1")
        require(url.hostname and not (url.username or url.password or url.fragment or url.query)
                and (url.scheme == "https" or local and url.scheme == "http"))
        require(type(micros_per_token) is int and 0 <= micros_per_token <= 1000000
                and (local or micros_per_token > 0))
        self.rate, self.model = micros_per_token, model
        self.endpoint = base_url.rstrip("/") + ("/messages" if kind == "anthropic" else "/chat/completions")

    def reserve(self, calls, count, *, spent=None):
        if (self.used["calls"] + calls > self.caps["maxCalls"]
                or self.used["allTokens"] + count > self.caps["maxTokens"]
                or self.used["costMicros"] + self.rate * count > self.caps["maxCostMicros"]):
            raise BudgetStop(spent)

    def estimate(self, prompt):
        return tokens(prompt) if self.kind == "mock" else len(prompt.encode()) + 64 + self.max_output

    def call(self, prompt, simulate):
        self.reserve(1, self.estimate(prompt))
        self.used["calls"] += 1
        try:
            if self.kind == "mock":
                text = simulate()
                spent = Usage(tokens(prompt), tokens(text))
            elif self.kind == "codex-cli":
                text, counts = codex_cli.execute(self.binary, prompt, model=self.model, proxy=self.proxy,
                                                timeout=self.timeout)
                spent = usage(self.kind, counts)
            else:
                text, spent = self._request(prompt)
        except (OSError, HTTPException, ValueError, KeyError, IndexError, TypeError, AttributeError,
                RecursionError, subprocess.SubprocessError, Unverified):
            self.used["usageUnknown"] = True
            raise Unverified from None
        self.used["allTokens"] += spent.total
        self.used["uncachedTokens"] += spent.uncached
        self.used["costMicros"] += spent.total * self.rate
        self.reserve(0, 0, spent=spent)
        return text, spent

    def _request(self, prompt):
        anthropic = self.kind == "anthropic"
        key = os.environ["ANTHROPIC_API_KEY" if anthropic else "OPENAI_API_KEY"]
        require(key and key.isprintable() and key not in prompt)
        headers = ({"x-api-key": key, "anthropic-version": "2023-06-01"} if anthropic
                   else {"Authorization": "Bearer " + key})
        body = {"model": self.model, "max_tokens": self.max_output, "temperature": self.temperature,
                "messages": [{"role": "user", "content": prompt}]}
        req = Request(self.endpoint, json.dumps(body).encode(), {"Content-Type": "application/json", **headers})
        if self.proxy:
            req.set_proxy(self.proxy, "http")
        with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=self.timeout) as reply:
            raw = reply.read((4 << 20) + 1)
            require(len(raw) <= 4 << 20)
            data = json.loads(raw)
        if anthropic:
            require(data.get("stop_reason", "end_turn") == "end_turn")
            blocks = data["content"]
            require(type(blocks) is list)
            text = "".join(block["text"] for block in blocks if block["type"] == "text")
        else:
            choice = data["choices"][0]
            require(choice.get("finish_reason", "stop") == "stop")
            text = choice["message"]["content"]
        require(type(text) is str and text.strip() and key not in text)
        return text, usage(self.kind, data["usage"])
