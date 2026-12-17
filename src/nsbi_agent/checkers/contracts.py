"""Typed checker requests and results, evidence fingerprints and grouped review items."""
import hashlib
import json
import math
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

PackageName = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")]
Version = Annotated[str, Field(min_length=1)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class EnvironmentRequest(StrictModel):
    # Versions are supplied by the caller, never inferred from a tutorial.
    packages: dict[PackageName, Version] = Field(default_factory=dict)
    backends: dict[Literal['madgraph', 'gfortran', 'make'], Version] = Field(default_factory=dict)
    package_names: list[PackageName] = Field(default_factory=list)
    backend_names: list[Literal['madgraph', 'gfortran', 'make']] = Field(default_factory=list)


class Check(StrictModel):
    name: str
    status: Literal["pass", "fail", "not_checked", "unverified"]
    expected: str
    actual: str


class ToolError(StrictModel):
    code: str
    message: str


class ToolResult(StrictModel):
    tool: str
    status: Literal["succeeded", "failed", "needs_review", "needs_configuration", "no_available_model", "unverified"]
    data: dict[str, Any] = Field(default_factory=dict)
    artifacts: list[dict[str, str]] = Field(default_factory=list)
    checks: list[Check] = Field(default_factory=list)
    errors: list[ToolError] = Field(default_factory=list)


class IntentRequest(BaseModel):
    model_config = ConfigDict(extra='allow', strict=True)
    simulation: dict[str, Any]
    production: dict[str, Any] = Field(default_factory=dict)
    analysis: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode='after')
    def finite_json(self):
        # Inspect raw values before JSON serialization can turn infinity into null.
        json.dumps({'simulation': self.simulation, 'production': self.production,
                    'analysis': self.analysis, **(self.model_extra or {})}, allow_nan=False)
        return self

    def original(self) -> dict:
        return self.model_dump(mode='json', exclude_unset=True)


FilePath = Annotated[str, Field(min_length=1)]


class CardPaths(StrictModel):
    param_card: FilePath
    run_card: FilePath
    process_card: FilePath
    reweight_card: FilePath | None = None
    banner: FilePath | None = None


class CardValidationRequest(StrictModel):
    request: IntentRequest
    artifacts: CardPaths
    expected_intent_sha256: Annotated[str, Field(pattern=r'^[a-f0-9]{64}$')] | None = None
    phase: Literal['configuration', 'run_record'] = 'configuration'
    backend_version: str = '2.9.27'


Text = Annotated[str, Field(min_length=1, pattern=r'\S')]
SHA256 = Annotated[str, Field(pattern=r'^[a-f0-9]{64}$')]


class SampleRequest(StrictModel):
    event_file: FilePath
    expected_events: int | None = Field(default=None, gt=0)
    required_weight_ids: list[Text] = Field(default_factory=list)
    eft_weight_ids: list[Text] | None = None
    standalone_decay: bool = False
    run_exit_code: int | None = None
    log_file: FilePath | None = None
    eft_cutoff_GeV: float | int | None = Field(default=None, gt=0)
    eft_validity_max_abs_weight_fraction: float | None = Field(default=0.01, ge=0.0, le=1.0)


class EvidenceRef(StrictModel):
    path: FilePath
    sha256: SHA256 | None = None
    role: Literal['observation', 'validation'] = 'observation'


class ExperienceReview(StrictModel):
    by: Text
    verdict: Literal['accept', 'revise']
    reason: Text


class ExperienceRequest(StrictModel):
    lesson: Text
    applies_to: dict[Text, Text] = Field(min_length=1)
    evidence: list[EvidenceRef] = Field(min_length=1)
    review: ExperienceReview | None = None


def fingerprint(value) -> str:
    """Hash a deterministic JSON encoding of a value for evidence comparisons."""
    raw = json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def number(value) -> bool:
    """Recognize finite numeric values while excluding booleans."""
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


class Report:
    """Collect checker comparisons, failures, and unresolved items for a structured result."""
    def __init__(self, tool):
        self.tool, self.checks, self.errors = tool, [], []
        self.reviews, self.agent_fields = {}, []

    def check(self, name, passed, expected, actual, code='INCONSISTENT_INPUT'):
        self.checks.append(Check(name=name, status='pass' if passed else 'fail',
                                 expected=str(expected), actual=str(actual)))
        if not passed:
            self.errors.append(ToolError(code=code, message=f'{name}: {actual}'))
        return passed

    def unknown(self, name, actual, expected='Agent review'):
        topic = name.split('.')[0]
        group = self.reviews.setdefault(topic, {'topic': topic, 'count': 0, 'examples': []})
        group['count'] += 1
        if len(group['examples']) < 3:
            group['examples'].append({'item': name, 'value': str(actual)[:240], 'action': str(expected)[:240]})

    def fields(self, obj, known, path):
        self.agent_fields.extend(f'{path}.{name}' for name in sorted(set(obj) - set(known)))

    def result(self, data=None, artifacts=None):
        status = 'failed' if self.errors else 'needs_review' if self.reviews else 'succeeded'
        checks, groups = [], {}
        for item in self.checks:
            prefix = next((p for p in ('param_card.', 'model.source.', 'restriction.point.') if item.name.startswith(p)), None)
            if prefix and item.status == 'pass':
                groups[prefix] = groups.get(prefix, 0) + 1
            else:
                checks.append(item)
        checks.extend(Check(name=p.rstrip('.'), status='pass', expected='matching values', actual=f'{n} checks passed') for p, n in groups.items())
        summary = {'passed': sum(c.status == 'pass' for c in self.checks), 'differences': len(self.errors), 'review_topics': len(self.reviews)}
        payload = {'summary': summary, **(data or {}), 'review_items': list(self.reviews.values())}
        if self.agent_fields:
            payload['agent_fields'] = self.agent_fields
        return ToolResult(tool=self.tool, status=status, checks=checks, errors=self.errors,
                          data=payload, artifacts=artifacts or [])
