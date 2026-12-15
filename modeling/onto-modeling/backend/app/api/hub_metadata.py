"""Public fields returned by the Hub metadata proxy."""
from pydantic import BaseModel, ConfigDict, Field


class MetadataModel(BaseModel):
    model_config = ConfigDict(extra='ignore')


class Publisher(MetadataModel):
    issuer: str
    sub: str


class ChangeCounts(MetadataModel):
    added: int
    deleted: int
    modified: int
    unchanged: int


class ChangeSummary(MetadataModel):
    files: ChangeCounts
    categories: dict[str, ChangeCounts]
    affected_categories: list[str]


class ReleaseReference(MetadataModel):
    version: str | None = None
    release_id: str
    package_digest: str | None = None
    published_at: str | None = None
    publisher: Publisher | None = None


class SummaryPoint(MetadataModel):
    path: str
    category: str
    status: str
    aspects: list[str]
    text: str


class IterationCommit(MetadataModel):
    commit: str
    version_label: str | None = None
    message: str
    author: str = ''
    source: str = ''
    committed_at: str | None = None


class ChangeItem(MetadataModel):
    ontology_id: str
    release_id: str
    name: str
    filename: str
    version: str
    kind: str
    source_service: str
    change_type: str
    base_release_id: str | None = None
    base_digest: str | None = None
    package_digest: str
    size: int
    committed_at: str
    published_at: str
    publisher: Publisher | None = None
    previous_release_id: str | None = None
    previous_version: str | None = None
    previous: ReleaseReference | None = None
    base: ReleaseReference | None = None
    summary_text: str
    summary_source: str = 'rule'
    summary_status: str = 'ready'
    summary: ChangeSummary
    summary_points: list[SummaryPoint] = Field(default_factory=list)
    iteration_commits: list[IterationCommit] = Field(default_factory=list)


class Pagination(MetadataModel):
    total: int
    offset: int
    limit: int
    next_offset: int | None = None


class ChangePage(Pagination):
    items: list[ChangeItem]


class FileVersion(MetadataModel):
    size: int
    digest: str


class FileItem(MetadataModel):
    path: str
    category: str
    status: str
    before: FileVersion | None = None
    after: FileVersion | None = None
    is_text: bool


class ChangeFilesPage(Pagination):
    ontology_id: str
    release_id: str
    previous_release_id: str | None = None
    summary_text: str
    items: list[FileItem]


class ReleaseFilesPage(Pagination):
    ontology_id: str
    release_id: str
    items: list[FileItem]


class DiffSide(FileVersion):
    available: bool
    reason: str | None = None
    content: str | None = None


class TextDiff(MetadataModel):
    content: str | None
    truncated: bool


class ChangeFile(MetadataModel):
    ontology_id: str
    release_id: str
    previous_release_id: str | None = None
    path: str
    category: str
    status: str
    before: DiffSide | None = None
    after: DiffSide | None = None
    diff: TextDiff
