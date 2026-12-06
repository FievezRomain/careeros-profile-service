"""Read the data Profile owns for an authenticated person."""

from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from pydantic import Field

from careeros_profile.application.ports.profile import ProfileOwner
from careeros_profile.application.use_cases.search import (
    OwnedSearchCriteria,
    SearchModel,
    SearchSchedule,
)
from careeros_profile.domain.profile_item import ProfileItem
from careeros_profile.domain.snapshot import ProfileSnapshot


class ExportedSearchCriteria(SearchModel):
    criteria_version_id: UUID
    version: int = Field(ge=1)
    state: Literal["active", "paused"]
    criteria: OwnedSearchCriteria
    schedule: SearchSchedule
    created_at: datetime


class ProfileExport(SearchModel):
    items: tuple[ProfileItem, ...]
    snapshots: tuple[ProfileSnapshot, ...]
    search_criteria_versions: tuple[ExportedSearchCriteria, ...]


class ProfileExportReader(Protocol):
    def read(self, owner: ProfileOwner) -> ProfileExport: ...


class ExportProfile:
    def __init__(self, reader: ProfileExportReader) -> None:
        self._reader = reader

    def execute(self, owner: ProfileOwner) -> ProfileExport:
        return self._reader.read(owner)
