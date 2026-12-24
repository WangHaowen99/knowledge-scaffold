"""Hub wire contracts. Project and workspace identities are deliberately absent."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .storage import HubError

Identifier = Annotated[str, Field(pattern=r'^[a-zA-Z0-9_][a-zA-Z0-9_-]{0,127}$')]
Digest = Annotated[str, Field(pattern=r'^[a-f0-9]{64}$')]
Kind = Literal['release', 'evaluation_snapshot']
SummaryMode = Literal['manual', 'ai', 'rule']
SummaryStatus = Literal['ready', 'pending', 'failed']
SummarySource = Literal['manual', 'ai', 'rule']
SUMMARY_TEXT_MAX_CHARS = 1000
MAX_ITERATION_COMMITS = 200


class IterationCommit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    commit: Annotated[str, Field(pattern=r'^[0-9a-fA-F]{6,64}$')]
    version_label: Annotated[str, Field(max_length=32)] | None = None
    message: Annotated[str, Field(max_length=500)]
    author: Annotated[str, Field(max_length=128)] = ''
    source: Annotated[str, Field(max_length=32)] = ''
    committed_at: Annotated[str, Field(max_length=64)] | None = None


class PackageError(HubError):
    def __init__(self, code, message, status=400, phase='validation'):
        super().__init__(message, status)
        self.code, self.phase = code, phase

    def payload(self):
        return dict(code=self.code, phase=self.phase, retryable=self.status == 503, message=str(self))


class PublishBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: Identifier
    ontology_id: Identifier
    change_type: Literal['modeling_content', 'external_import', 'mapping_update']
    kind: Kind = 'release'
    input_digest: Digest
    version: Annotated[str, Field(pattern=r'^[a-zA-Z0-9][a-zA-Z0-9.+_-]{0,63}$')] | None = None
    base_release_id: Identifier | None = None
    base_digest: Digest | None = None
    summary_mode: SummaryMode | None = None
    summary_text: Annotated[str, Field(max_length=SUMMARY_TEXT_MAX_CHARS)] | None = None
    iteration_commits: Annotated[list[IterationCommit], Field(max_length=MAX_ITERATION_COMMITS)] | None = None

    @model_validator(mode='after')
    def check_reference(self):
        import re
        if self.version and re.fullmatch(r'0\.1\.[0-9]+', self.version) and len(self.version.split('.')[2]) > 12:
            raise ValueError('Version sequence exceeds supported range')
        if bool(self.base_release_id) != bool(self.base_digest):
            raise ValueError('Base version and digest must be supplied together')
        if self.change_type == 'mapping_update' and not self.base_release_id:
            raise ValueError('Mapping update requires a base version')
        if (self.change_type == 'external_import') != bool(self.version):
            raise ValueError('Only external import supplies a version')
        if self.summary_text is not None:
            self.summary_text = self.summary_text.strip()
        if self.summary_mode == 'manual':
            if not self.summary_text:
                raise ValueError('Manual summary requires non-empty summary_text')
        elif self.summary_text:
            raise ValueError('summary_text is only allowed when summary_mode is manual')
        return self


class ChangeSummaryUpdateBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    summary_status: SummaryStatus
    summary_source: SummarySource | None = None
    summary_text: Annotated[str, Field(max_length=SUMMARY_TEXT_MAX_CHARS)] | None = None
    only_if_pending: bool = True

    @model_validator(mode='after')
    def check_summary(self):
        if self.summary_text is not None:
            self.summary_text = self.summary_text.strip()
        if self.summary_status == 'ready':
            if not self.summary_text:
                raise ValueError('Ready summary requires non-empty summary_text')
            if self.summary_source is None:
                raise ValueError('Ready summary requires summary_source')
        return self


def check_capability(service, payload):
    expected = {'modeling': 'modeling_content', 'consumer': 'external_import', 'evaluation': 'mapping_update'}
    if expected.get(service) != payload['change_type'] or (
            service == 'consumer' and payload['kind'] != 'release'):
        raise PackageError('service_forbidden', 'Service capability denied', 403, 'authorization')


class AuthorizedUser(BaseModel):
    model_config = ConfigDict(extra='forbid')
    issuer: Annotated[str, Field(min_length=1, max_length=2048)]
    sub: Annotated[str, Field(min_length=1, max_length=256)]


class GrantBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    users: Annotated[list[AuthorizedUser], Field(min_length=1, max_length=100)]


class DelegationBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    delegation_id: Identifier
    ontology_id: Identifier
    expires_at: float | None = None

    @model_validator(mode='after')
    def check_expiry(self):
        import math
        if self.expires_at is not None and not math.isfinite(self.expires_at):
            raise ValueError('Delegation expiry must be finite')
        return self


EVIDENCE_DECISIONS = ('pass', 'approved', 'rejected', 'override')
EvidenceDecision = Literal['pass', 'approved', 'rejected', 'override']
EvidenceDigest = Annotated[str, Field(pattern=r'^(?:sha256:)?[a-f0-9]{64}$')]


class QualityEvidenceGate(BaseModel):
    model_config = ConfigDict(extra='allow')
    decision: EvidenceDecision
    decided_by: Literal['rule', 'user'] = 'rule'
    approver: str | None = None
    reason: str | None = None


class QualityEvidenceBody(BaseModel):
    model_config = ConfigDict(extra='allow', populate_by_name=True)
    schema_: Literal['ks.quality-evidence/v1'] = Field(alias='schema')
    release_id: Identifier
    package_digest: EvidenceDigest
    baseline_release_id: str = ''
    release_gate_id: str = ''
    verification_plan_digest: str = ''
    fingerprint: dict = Field(default_factory=dict)
    eval_set_diff: dict = Field(default_factory=dict)
    l0: dict = Field(default_factory=dict)
    score: dict = Field(default_factory=dict)
    comparison: dict = Field(default_factory=dict)
    candidates: list[dict] = Field(default_factory=list)
    visibility: Literal['holdout_sealed', 'eval_set_visible_to_modeling'] = 'eval_set_visible_to_modeling'
    gate: QualityEvidenceGate
    created_at: str = ''
