from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    model_validator,
)

Name = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Rule(Input):
    trait: Name
    operator: Literal["SemVer >="]
    value: Annotated[str, Field(pattern=r"^\d+\.\d+\.\d+$")]


class Override(Input):
    rule: Rule
    payload: dict[str, JsonValue]
    percentage: Annotated[int, Field(strict=True, ge=1, le=99)] | None = None


class Candidate(Input):
    flag: Name
    enabled: StrictBool
    default: dict[str, JsonValue]
    override: Override | None = None


class Build(Input):
    version: str
    archive: str
    sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class Journey(Input):
    ready: str
    text: dict[str, str]
    enabled: list[str]


class Case(Input):
    id: Name
    build: Name
    check: Name
    expected_payload: dict[str, JsonValue]
    omit_version_header: StrictBool = False


class Manifest(Input):
    builds: dict[Name, Build]
    checks: dict[Name, Journey]
    cases: Annotated[list[Case], Field(min_length=1)]


class RehearsalCase(Input):
    id: Name
    build: Name
    cohort: Literal["canary", "holdback", "legacy", "missing-version"]
    baseline_fee_cents: Annotated[int, Field(strict=True, ge=0)]
    candidate_fee_cents: Annotated[int, Field(strict=True, ge=0)]


class RehearsalManifest(Input):
    builds: dict[Name, Build]
    cases: Annotated[list[RehearsalCase], Field(min_length=1)]

    @model_validator(mode="after")
    def validate_cases(self):
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("Rehearsal case IDs must be unique")
        if any(case.build not in self.builds for case in self.cases):
            raise ValueError("Rehearsal cases must refer to a declared build")
        if {case.cohort for case in self.cases} != {
            "canary",
            "holdback",
            "legacy",
            "missing-version",
        }:
            raise ValueError(
                "Declare canary, holdback, legacy and missing-version cases"
            )
        if {case.build for case in self.cases if case.cohort == "canary"} != {
            case.build for case in self.cases if case.cohort == "holdback"
        }:
            raise ValueError("Canary and holdback cases must cover the same builds")
        return self


def read_input(path: Path, model):
    content = path.read_bytes()
    return model.model_validate(yaml.safe_load(content)), content


def digest(content: bytes) -> str:
    return sha256(content).hexdigest()
