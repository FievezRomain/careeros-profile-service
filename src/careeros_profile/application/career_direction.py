"""Private career direction and suggestions that have yet to be confirmed."""

from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

DirectionPreference = Literal["target_role", "target_sector", "objective", "work_preference"]
DirectionFact = Literal["achievement", "responsibility", "domain_knowledge", "constraint"]


class DirectionNote(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    text: str = Field(min_length=1, max_length=4000)


class DirectionSuggestion(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    kind: DirectionPreference | DirectionFact
    excerpt: str = Field(min_length=1, max_length=400)


class DirectionSuggestions(BaseModel):
    suggestions: tuple[DirectionSuggestion, ...] = Field(max_length=20)


class DirectionSelection(DirectionSuggestion):
    label: str = Field(min_length=1, max_length=400)


class CareerDirection(DirectionNote):
    model_config = ConfigDict(populate_by_name=True, serialize_by_alias=True)

    preferences: tuple[DirectionSelection, ...] = Field(default=(), max_length=20)
    confirmed_evidence: tuple[DirectionSelection, ...] = Field(
        default=(), max_length=20, alias="confirmedEvidence"
    )

    @model_validator(mode="after")
    def grounded_in_note(self) -> CareerDirection:
        if any(
            item.excerpt not in self.text for item in self.preferences + self.confirmed_evidence
        ):
            raise ValueError("career direction evidence must quote the note")
        for item in self.preferences:
            if item.kind not in ("target_role", "target_sector", "objective", "work_preference"):
                raise ValueError("career direction preferences require a preference kind")
        for item in self.confirmed_evidence:
            if item.kind not in ("achievement", "responsibility", "domain_knowledge", "constraint"):
                raise ValueError("confirmed career direction evidence requires a factual kind")
        return self


class DirectionUnavailable(Exception):
    """The provider could not produce a usable interpretation."""


class DirectionInterpreter(Protocol):
    def suggest(self, note: DirectionNote) -> DirectionSuggestions: ...


class SuggestCareerDirection:
    def __init__(self, interpreter: DirectionInterpreter | None) -> None:
        self._interpreter = interpreter

    def execute(self, note: DirectionNote) -> DirectionSuggestions:
        if self._interpreter is None:
            raise DirectionUnavailable
        proposed = self._interpreter.suggest(note)
        return DirectionSuggestions(
            suggestions=tuple(
                dict.fromkeys(item for item in proposed.suggestions if item.excerpt in note.text)
            )
        )
