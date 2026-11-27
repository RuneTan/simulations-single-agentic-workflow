"""OpenAI-compatible chat transport with provider presets and optional bearer authentication."""
from __future__ import annotations

import json
import math
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_BASE_URL = 'https://api.deepseek.com'
DEFAULT_MODEL = 'deepseek-flash'
CREDENTIAL_FILE = '.env.local'


class ModelError(RuntimeError):
    """The model call failed after retries, or is misconfigured."""


class ModelConfigurationError(ModelError):
    """A local setting must be corrected before the next model call."""


@dataclass
class ModelConfig:
    provider: str = 'deepseek'
    model: str = DEFAULT_MODEL
    base_url: str = DEFAULT_BASE_URL
    api_key_env: str = 'DEEPSEEK_API_KEY'
    max_tokens: int | None = 1600
    temperature: float = 0.0
    timeout_seconds: int = 240
    max_retries: int = 3
    loaded_from: list = field(default_factory=list)
    auth_required: bool = True
    thinking: str = 'disabled'

    _file_key: str | None = field(default=None, repr=False)

    @classmethod
    def from_environment(cls, project_root: str | Path, run_root: str | Path | None = None) -> 'ModelConfig':
        roots = [Path(project_root)]
        if run_root is not None and Path(run_root).resolve() != roots[0].resolve():
            roots.insert(0, Path(run_root))
        layers = [os.environ, *(_credential_values(root) for root in roots)]
        used = set()

        def select(*names):
            for index, layer in enumerate(layers):
                for name in names:
                    if name in layer:
                        if index:
                            used.add((index, name))
                        return name, layer[name], index
            return None, None, None

        def setting(*names, default):
            value = select(*names)[1]
            return default if value is None else value

        provider = setting('NSBI_MODEL_PROVIDER', default='deepseek').strip().lower()
        if provider not in ('deepseek', 'openai', 'openai-compatible', 'local'):
            raise ModelError('unknown NSBI_MODEL_PROVIDER (expected deepseek, openai, openai-compatible or local)')
        deepseek = provider == 'deepseek'
        local = provider == 'local'
        prefix = 'DEEPSEEK' if deepseek else 'OPENAI'
        default_url = DEFAULT_BASE_URL if deepseek else ('http://127.0.0.1:8000/v1' if local else 'https://api.openai.com/v1')
        base_url = setting('NSBI_MODEL_BASE_URL', prefix + '_BASE_URL', default=default_url)
        model = setting('NSBI_MODEL_NAME', prefix + '_MODEL', default=DEFAULT_MODEL if deepseek else '')
        default_key = 'NSBI_MODEL_API_KEY' if local else prefix + '_API_KEY'
        key_env, key, index = select('NSBI_MODEL_API_KEY_ENV', 'NSBI_MODEL_API_KEY', default_key)
        if key_env == 'NSBI_MODEL_API_KEY_ENV':
            key_env = key
            _, key, index = select(key_env)
        thinking = setting('NSBI_MODEL_THINKING', default='disabled' if deepseek else 'omit')
        if thinking not in ('omit', 'disabled', 'enabled'):
            raise ModelError('NSBI_MODEL_THINKING must be omit, disabled or enabled')
        auth = setting('NSBI_MODEL_API_KEY_REQUIRED', default='false' if provider == 'local' else 'true').lower().strip()
        if auth not in ('true', 'false', '1', '0'):
            raise ModelError('NSBI_MODEL_API_KEY_REQUIRED must be true, false, 1 or 0')
        try:
            temperature = float(setting('NSBI_MODEL_TEMPERATURE', default='0.0'))
        except ValueError:
            raise ModelError('NSBI_MODEL_TEMPERATURE must be a finite number') from None
        if not math.isfinite(temperature):
            raise ModelError('NSBI_MODEL_TEMPERATURE must be a finite number')
        return cls(
            provider=provider, model=model, base_url=base_url,
            api_key_env=key_env or default_key, _file_key=key if index else None,
            max_tokens=_positive_integer('NSBI_MODEL_MAX_TOKENS', setting('NSBI_MODEL_MAX_TOKENS', default=1600)),
            timeout_seconds=_positive_integer('NSBI_MODEL_TIMEOUT_SECONDS', setting('NSBI_MODEL_TIMEOUT_SECONDS', default=240)),
            temperature=temperature, thinking=thinking,
            loaded_from=[name for i, layer in enumerate(layers[1:], 1) for name in layer if (i, name) in used],
            auth_required=auth in ('true', '1'),
        )

    def _credential(self):
        return self._file_key if self._file_key is not None else os.environ.get(self.api_key_env, '')

    @property
    def api_key(self) -> str:
        value = self._credential()
        if self.auth_required and not value:
            raise ModelConfigurationError('missing model credential: set ' + self.api_key_env
                             + ' (.env.local or environment)')
        return value

    def public(self) -> dict:
        """Configuration safe to log: names and non-secret values only."""
        # Userinfo and query parameters may contain deployment credentials.
        try:
            url = urlsplit(self.base_url)
        except ValueError:
            raise ModelError('invalid model base_url') from None
        public_url = url._replace(netloc=url.netloc.rsplit('@', 1)[-1], query='', fragment='').geturl()
        key = self._credential()
        return {'provider': self.provider, 'model': _redact(self.model, key),
                'base_url': _redact(public_url, key), 'credential_variable': self.api_key_env,
                'credential_present': bool(key),
                'max_tokens': self.max_tokens, 'temperature': self.temperature,
                'timeout_seconds': self.timeout_seconds, 'auth_required': self.auth_required,
                'thinking': self.thinking, 'credentials_loaded_from': self.loaded_from}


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
    try:
        value = int(raw)
    except ValueError:
        raise ModelError(name + ' must be a positive integer') from None
    if value < 1:
        raise ModelError(name + ' must be a positive integer')
    return value


def _credential_values(project_root: str | Path) -> dict[str, str]:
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
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    prompt_cache_hit_tokens: int = 0

    def add(self, usage: dict) -> None:
        self.calls += 1
        self.prompt_tokens += int(usage.get('prompt_tokens', 0) or 0)
        self.completion_tokens += int(usage.get('completion_tokens', 0) or 0)
        details = usage.get('prompt_tokens_details') or {}
        self.prompt_cache_hit_tokens += int(details.get('cached_tokens', 0) or
                                            usage.get('prompt_cache_hit_tokens', 0) or 0)

    def summary(self) -> dict:
        return {'calls': self.calls, 'prompt_tokens': self.prompt_tokens,
                'completion_tokens': self.completion_tokens,
                'total_tokens': self.prompt_tokens + self.completion_tokens,
                'prompt_cache_hit_tokens': self.prompt_cache_hit_tokens}


class ModelClient:
    """One chat-completion transport with bounded retries and usage accounting."""

    def __init__(self, config: ModelConfig):
        self.config = config
        self.usage = Usage()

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
        payload = {
            'model': self.config.model,
            'messages': messages,
            'temperature': self.config.temperature,
            'stream': False,
        }
        if self.config.thinking in ('disabled', 'enabled'):
            payload['thinking'] = {'type': self.config.thinking}
        limit = max_tokens if max_tokens is not None else self.config.max_tokens
        if limit is not None:
            payload['max_tokens'] = limit
        if tools:
            payload['tools'] = tools
            payload['tool_choice'] = 'auto'
        started = time.time()
        data = self._post(payload)
        latency = round(time.time() - started, 3)
        try:
            choice = data['choices'][0]
            message = choice['message']
            content = message.get('content') or ''
            if not isinstance(content, str):
                raise TypeError
            usage = data.get('usage') or {}
            self.usage.add(usage)
        except (AttributeError, KeyError, IndexError, TypeError, ValueError, OverflowError):
            raise ModelError('unexpected chat completion response') from None
        return {
            'content': content,
            **({'reasoning_content': message['reasoning_content']} if message.get('reasoning_content') is not None else {}),
            'tool_calls': message.get('tool_calls') or [],
            'finish_reason': choice.get('finish_reason'),
            'model': data.get('model'),
            'usage': usage,
            'latency_s': latency,
        }

    def _post(self, payload: dict) -> dict:
        try:
            endpoint = urlsplit(self.config.base_url)
            if endpoint.scheme not in ('http', 'https') or not endpoint.hostname:
                raise ValueError
            endpoint.port  # Validate an explicit port before dispatch.
        except ValueError:
            raise ModelConfigurationError('invalid model base_url: expected an HTTP(S) endpoint') from None
        if not self.config.model.strip():
            raise ModelConfigurationError('missing model name: set NSBI_MODEL_NAME')
        url = self.config.base_url.rstrip('/') + '/chat/completions'
        body = json.dumps(payload).encode('utf-8')
        headers = {'Content-Type': 'application/json'}
        key = self.config.api_key
        if key:
            if not key.isascii() or not key.isprintable():
                raise ModelConfigurationError('invalid bearer credential in ' + self.config.api_key_env)
            headers['Authorization'] = 'Bearer ' + key
        last_error = 'unknown error'
        for attempt in range(self.config.max_retries):
            try:
                request = urllib.request.Request(url, data=body, headers=headers)
                with urllib.request.urlopen(request, timeout=self.config.timeout_seconds) as response:
                    return json.load(response)
            except urllib.error.HTTPError as error:
                last_error = f'HTTP {error.code}'
                error.close()
                if error.code not in (429, 500, 502, 503, 504):
                    raise ModelError(last_error) from None
            except (OSError, HTTPException) as error:
                last_error = 'transport: ' + type(error).__name__
            except ValueError:
                raise ModelError('invalid model URL or non-JSON response') from None
            if attempt < self.config.max_retries - 1:
                time.sleep(2 ** attempt)
        raise ModelError('model call failed after retries: ' + last_error)
