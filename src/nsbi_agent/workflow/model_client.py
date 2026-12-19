"""Configuration, transport selection and usage accounting for workflow model transports."""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from types import EllipsisType
from urllib.parse import urlsplit

from . import model_backends as backends
from .model_backends import ModelConfigurationError, ModelError

DEFAULT_BASE_URL = 'https://api.deepseek.com'
DEFAULT_MODEL = 'deepseek-flash'
CREDENTIAL_FILE = '.env.local'


_HTTP_PRESETS = {
    'deepseek': ('DEEPSEEK', DEFAULT_BASE_URL, 'DEEPSEEK_API_KEY'),
    'openai': ('OPENAI', 'https://api.openai.com/v1', 'OPENAI_API_KEY'),
    'openai-compatible': ('OPENAI', 'https://api.openai.com/v1', 'OPENAI_API_KEY'),
    'local': ('OPENAI', 'http://127.0.0.1:8000/v1', 'NSBI_MODEL_API_KEY'),
    'anthropic': ('ANTHROPIC', 'https://api.anthropic.com', 'ANTHROPIC_API_KEY'),
}
_CLI_BINS = {'codex-cli': 'codex', 'claude-cli': 'claude', 'gemini-cli': 'gemini'}


@dataclass
class ModelConfig:
    """Hold provider, transport, credentials, and request settings for a model client."""
    provider: str = 'deepseek'
    model: str | None = None
    base_url: str | None = None
    api_key_env: str | None = None
    max_tokens: int | None = 1600
    temperature: float | None | EllipsisType = ...
    timeout_seconds: int = 240
    max_retries: int = 3
    loaded_from: list = field(default_factory=list)
    auth_required: bool | None = None
    thinking: str | None = None
    _file_key: str | None = field(default=None, repr=False)
    max_tokens_param: str = 'max_tokens'
    cli_bin: str | None = None
    reasoning_effort: str | None = None
    anthropic_version: str = '2023-06-01'

    def __post_init__(self):
        """Validate the configuration and resolve provider-specific defaults."""
        self.provider = self.provider.strip().lower()
        if self.provider not in _HTTP_PRESETS and self.provider not in _CLI_BINS:
            raise ModelConfigurationError('unknown NSBI_MODEL_PROVIDER (expected '
                                          + ', '.join((*_HTTP_PRESETS, *_CLI_BINS)) + ')')
        prefix, url, key_env = _HTTP_PRESETS.get(self.provider, ('', '', ''))
        deepseek = self.provider == 'deepseek'
        if self.model is None:
            self.model = DEFAULT_MODEL if deepseek else ''
        if self.base_url is None:
            self.base_url = url
        if self.api_key_env is None:
            self.api_key_env = key_env
        if self.auth_required is None:
            self.auth_required = bool(prefix) and self.provider != 'local'
        if self.thinking is None:
            self.thinking = 'disabled' if deepseek else 'omit'
        if self.thinking not in ('omit', 'disabled', 'enabled'):
            raise ModelConfigurationError('NSBI_MODEL_THINKING must be omit, disabled or enabled')
        if self.max_tokens_param not in ('max_tokens', 'max_completion_tokens', 'omit'):
            raise ModelConfigurationError('invalid NSBI_MODEL_MAX_TOKENS_PARAM')
        if self.temperature is ...:
            self.temperature = None if self.provider == 'anthropic' else 0.0
        if self.temperature is not None:
            try:
                if isinstance(self.temperature, str):
                    self.temperature = self.temperature.strip()
                self.temperature = None if self.temperature == 'omit' else float(self.temperature)
                if self.temperature is not None and not math.isfinite(self.temperature):
                    raise ValueError
            except (TypeError, ValueError, OverflowError):
                raise ModelConfigurationError('NSBI_MODEL_TEMPERATURE must be a finite number or omit') from None
        if self.cli_bin is None:
            self.cli_bin = _CLI_BINS.get(self.provider)
            if self.provider == 'codex-cli':
                self.cli_bin = shutil.which('codex') or shutil.which(str(Path.home() / '.local/bin/codex')) or 'codex'
        if self.cli_bin is not None and (not self.cli_bin or re.search(r'[\x00\r\n]', self.cli_bin)):
            raise ModelConfigurationError('invalid NSBI_MODEL_CLI_BIN')
        if self.reasoning_effort is not None and not re.fullmatch(r'[a-zA-Z0-9_-]+', self.reasoning_effort):
            raise ModelConfigurationError('invalid NSBI_MODEL_REASONING_EFFORT')
        if not self.anthropic_version or not self.anthropic_version.isascii() or not self.anthropic_version.isprintable():
            raise ModelConfigurationError('invalid NSBI_ANTHROPIC_VERSION')

    @property
    def transport(self):
        """Return the configured provider's transport."""
        return 'cli' if self.provider in _CLI_BINS else 'http'

    @classmethod
    def from_environment(cls, project_root: str | Path, run_root: str | Path | None = None) -> 'ModelConfig':
        """Load settings from the environment, then the run and project credential files."""
        roots = [Path(project_root)]
        if run_root is not None and Path(run_root).resolve() != roots[0].resolve():
            roots.insert(0, Path(run_root))
        layers = [os.environ, *(_credential_values(root) for root in roots)]
        used = set()

        def select(*names):
            """Find the first matching setting across configuration layers and track file use."""
            for index, layer in enumerate(layers):
                for name in names:
                    if name in layer:
                        if index:
                            used.add((index, name))
                        return name, layer[name], index
            return None, None, None

        def setting(*names, default):
            """Return the selected setting or its default when no layer defines it."""
            value = select(*names)[1]
            return default if value is None else value

        provider = setting('NSBI_MODEL_PROVIDER', default='deepseek').strip().lower()
        prefix, _, default_key = _HTTP_PRESETS.get(provider, ('', '', ''))
        model_names = ('NSBI_MODEL_NAME', prefix + '_MODEL') if prefix else ('NSBI_MODEL_NAME',)
        model = setting(*model_names, default=None)
        key_env = key = index = base_url = auth = None
        if prefix:
            base_url = setting('NSBI_MODEL_BASE_URL', prefix + '_BASE_URL', default=None)
            key_env, key, index = select('NSBI_MODEL_API_KEY_ENV', 'NSBI_MODEL_API_KEY', default_key)
            if key_env == 'NSBI_MODEL_API_KEY_ENV':
                key_env = key
                _, key, index = select(key_env)
            raw = setting('NSBI_MODEL_API_KEY_REQUIRED', default=str(provider != 'local')).lower().strip()
            if raw not in ('true', 'false', '1', '0'):
                raise ModelConfigurationError('NSBI_MODEL_API_KEY_REQUIRED must be true, false, 1 or 0')
            auth = raw in ('true', '1')
        return cls(
            provider=provider, model=model, base_url=base_url,
            api_key_env=key_env or None, _file_key=key if index else None,
            max_tokens=_positive_integer('NSBI_MODEL_MAX_TOKENS', setting('NSBI_MODEL_MAX_TOKENS', default=1600)),
            timeout_seconds=_positive_integer('NSBI_MODEL_TIMEOUT_SECONDS', setting('NSBI_MODEL_TIMEOUT_SECONDS', default=240)),
            temperature=setting('NSBI_MODEL_TEMPERATURE', default=...), auth_required=auth,
            thinking=setting('NSBI_MODEL_THINKING', default=None),
            max_tokens_param=setting('NSBI_MODEL_MAX_TOKENS_PARAM', default='max_tokens'),
            cli_bin=setting('NSBI_MODEL_CLI_BIN', default=None),
            reasoning_effort=setting('NSBI_MODEL_REASONING_EFFORT', default=None),
            anthropic_version=setting('NSBI_ANTHROPIC_VERSION', default=cls.anthropic_version),
            loaded_from=[name for i, layer in enumerate(layers[1:], 1) for name in layer if (i, name) in used],
        )

    def _credential(self):
        """Return the configured credential when available."""
        return self._file_key if self._file_key is not None else os.environ.get(self.api_key_env, '')

    @property
    def api_key(self) -> str:
        """Return the API credential required by the HTTP provider."""
        value = self._credential()
        if self.auth_required and not value:
            raise ModelConfigurationError('missing model credential: set ' + self.api_key_env
                             + ' (.env.local or environment)')
        return value

    def public(self) -> dict:
        """Configuration safe to log: names and non-secret values only."""
        data = {'provider': self.provider, 'transport': self.transport, 'model': self.model,
                'max_tokens': self.max_tokens, 'max_tokens_enforced': self.transport != 'cli',
                'temperature': self.temperature,
                'max_retries': self.max_retries, 'timeout_seconds': self.timeout_seconds,
                'auth_required': self.auth_required, 'thinking': self.thinking,
                'credentials_loaded_from': self.loaded_from}
        if self.transport == 'cli':
            data.update(cli_bin=self.cli_bin, reasoning_effort=self.reasoning_effort)
        else:
            # Userinfo and query parameters may contain deployment credentials.
            try:
                url = urlsplit(self.base_url)
            except ValueError:
                raise ModelConfigurationError('invalid model base_url') from None
            data.update(base_url=url._replace(netloc=url.netloc.rsplit('@', 1)[-1],
                                              query='', fragment='').geturl(),
                        credential_variable=self.api_key_env, credential_present=bool(self._credential()))
            if self.provider == 'anthropic':
                data['anthropic_version'] = self.anthropic_version
            else:
                data['max_tokens_param'] = self.max_tokens_param
                if self.reasoning_effort is not None:
                    data['reasoning_effort'] = self.reasoning_effort
        key = self._credential()
        return {name: _redact(value, key) for name, value in data.items()}


def _redact(value, key: str | None):
    """Scrub a bearer token from endpoint-supplied diagnostic text and metadata."""
    if not key:
        return value
    if isinstance(value, str):
        return value.replace(key, '[redacted]')
    if isinstance(value, dict):
        return {_redact(k, key): _redact(v, key) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v, key) for v in value]
    return value


def _positive_integer(name: str, raw) -> int:
    """Parse and validate a positive integer model setting."""
    try:
        value = int(raw)
    except ValueError:
        raise ModelConfigurationError(name + ' must be a positive integer') from None
    if value < 1:
        raise ModelConfigurationError(name + ' must be a positive integer')
    return value


def _credential_values(project_root: str | Path) -> dict[str, str]:
    """Read credential assignments from the project credential file."""
    path = Path(project_root) / CREDENTIAL_FILE
    values = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        name, _, value = line.partition('=')
        name, value = name.strip(), value.strip()
        if name and value:
            values.setdefault(name, value)
    return values


def load_project_credentials(project_root: str | Path) -> list[str]:
    """Explicit legacy import for callers that request process-wide credentials."""
    values = {k: v for k, v in _credential_values(project_root).items() if k not in os.environ}
    os.environ.update(values)
    return list(values)


@dataclass
class Usage:
    """Accumulate normalized model usage across completed calls."""
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    prompt_cache_hit_tokens: int = 0

    def add(self, usage: dict) -> None:
        """Account for one reply's prompt, completion, and cached prompt tokens."""
        prompt = int(usage.get('prompt_tokens', 0) or 0)
        completion = int(usage.get('completion_tokens', 0) or 0)
        details = usage.get('prompt_tokens_details') or {}
        cached = int(details.get('cached_tokens', 0) or usage.get('prompt_cache_hit_tokens', 0) or 0)
        self.calls += 1
        self.prompt_tokens += prompt
        self.completion_tokens += completion
        self.prompt_cache_hit_tokens += cached

    def summary(self) -> dict:
        """Return the accumulated usage, including the combined token total."""
        return {'calls': self.calls, 'prompt_tokens': self.prompt_tokens,
                'completion_tokens': self.completion_tokens,
                'total_tokens': self.prompt_tokens + self.completion_tokens,
                'prompt_cache_hit_tokens': self.prompt_cache_hit_tokens}


class ModelClient:
    """One chat-completion transport with bounded retries and usage accounting."""

    def __init__(self, config: ModelConfig):
        """Initialize the client and its usage counters."""
        self.config = config
        self.usage = Usage()
        self.response_models: list[str] = []

    def probe(self) -> dict:
        """Smallest possible connectivity call, used for the delivery record."""
        started = time.time()
        answer = self.chat([{'role': 'user', 'content': 'Reply with exactly: ok'}],
                           max_tokens=8)
        content = answer['content'].strip()
        key = self.config._credential()
        return {'ok': content.lower().startswith('ok'),
                'model': _redact(answer['model'], key),
                'content': _redact(content, key)[:80],
                'latency_s': round(time.time() - started, 3),
                'usage': _redact(answer['usage'], key)}

    def chat(self, messages: list, tools: list | None = None,
             max_tokens: int | None = None) -> dict:
        """Dispatch a chat request and account for the normalized reply's usage and latency."""
        started = time.monotonic()
        if self.config.transport == 'cli':
            result = backends.cli_chat(self.config, messages, tools or [], max_tokens)
        elif self.config.provider == 'anthropic':
            result = backends.anthropic_chat(self.config, self._post, messages, tools, max_tokens)
        else:
            result = backends.openai_chat(self.config, self._post, messages, tools, max_tokens)
        try:
            self.usage.add(result['usage'])
        except (AttributeError, TypeError, ValueError, OverflowError):
            raise ModelError('unexpected model usage') from None
        resp_model = result.get('model')
        if isinstance(resp_model, str) and resp_model.strip() and resp_model not in self.response_models:
            self.response_models.append(resp_model)
        return {**result, 'latency_s': round(time.monotonic() - started, 3)}

    def _post(self, payload: dict) -> dict:
        """Send a provider payload through the shared HTTP transport."""
        return backends.post_http(self.config, payload, urllib.request.urlopen)
