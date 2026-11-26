from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, JsonValue, StrictBool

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


def read_input(path: Path, model):
    content = path.read_bytes()
    return model.model_validate(yaml.safe_load(content)), content


def digest(content: bytes) -> str:
    return sha256(content).hexdigest()
