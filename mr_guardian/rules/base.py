"""Building blocks shared by every deterministic rule."""

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Annotated, NamedTuple, Protocol

from pydantic import (
    AliasChoices,
    AliasPath,
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    StrictInt,
    model_validator,
)

from mr_guardian.models.globs import matches_any
from mr_guardian.models.policy import PolicyRule, Word
from mr_guardian.models.review_input import LFS_POINTER, ChangedFile, ReviewInput
from mr_guardian.rules.source_text import Section, sections

_LFS_POINTER = LFS_POINTER.encode()


class RuleEvaluationContext(BaseModel):
    """Context available to deterministic rules."""

    model_config = ConfigDict(frozen=True)

    review_input: ReviewInput
    repo_root: Path | None = None
    _sections: dict[Path, tuple[Section, ...]] = PrivateAttr(default_factory=dict)
    _is_project: dict[Path, bool] = PrivateAttr(default_factory=dict)
    _spellings: dict[Path, frozenset[str]] = PrivateAttr(default_factory=dict)

    @cached_property
    def _resolved_root(self) -> Path | None:
        return None if self.repo_root is None else self.repo_root.resolve()

    def code_sections(self, changed_file: ChangedFile) -> tuple[Section, ...]:
        """Return a file's code as runs of consecutive lines, parsed once per policy file."""
        path = changed_file.path
        if path not in self._sections:
            self._sections[path] = sections(changed_file, self.read_changed_bytes(path))
        return self._sections[path]

    def matches(self, path: Path, patterns: Sequence[str]) -> bool:
        """Return whether a pattern names the file.

        With the Unity project in the folder ``Client``, a policy may say ``Assets/...`` as well
        as ``Client/Assets/...``.
        """
        if path not in self._spellings:
            spellings = (path, self.project_path(path))
            self._spellings[path] = frozenset(spelling.as_posix() for spelling in spellings)
        return any(matches_any(spelling, patterns) for spelling in self._spellings[path])

    def project_path(self, path: Path) -> Path:
        """Return a path as its own Unity project sees it, without the folders above the project."""
        for folder in path.parents:
            if folder not in self._is_project:
                marker = folder / "ProjectSettings" / "ProjectVersion.txt"
                self._is_project[folder] = self.checkout_path(marker) is not None
            if self._is_project[folder]:
                return path.relative_to(folder)
        return path

    def checkout_path(self, path: Path) -> Path | None:
        """Return where a changed file lives in the review checkout, if it is readable.

        Returns ``None`` when no checkout is wired in (e.g. diff-only reviews), when the
        path leaves the checkout (``..``, an absolute path or a symlink), and when it is
        not a regular file, so asset rules can degrade instead of raising.
        """
        if self._resolved_root is None or path.is_absolute():
            return None
        try:
            target = (self._resolved_root / path).resolve(strict=True)
            is_inside = target.is_relative_to(self._resolved_root)
            return target if is_inside and target.is_file() else None
        except (OSError, RuntimeError):  # RuntimeError: symlink loop before Python 3.13
            return None

    def read_changed_bytes(self, path: Path, limit: int = -1) -> bytes | None:
        """Return up to ``limit`` bytes of a changed file, or ``None`` if unavailable."""
        target = self.checkout_path(path)
        if target is None:
            return None
        try:
            with target.open("rb") as stream:
                return stream.read(limit)
        except OSError:
            return None

    def is_lfs_pointer(self, path: Path) -> bool:
        """Return whether the checkout holds a Git LFS pointer instead of the real file."""
        return self.read_changed_bytes(path, limit=len(_LFS_POINTER)) == _LFS_POINTER


class Violation(NamedTuple):
    """What a check found. The engine adds the rule's ID, severity and source."""

    message: str
    file_path: Path | None = None
    line_number: int | None = None
    is_note: bool = False  # something could not be checked: shown, but never held against anyone


class DeterministicRule(Protocol):
    """Anything the engine can run for a ``type: deterministic`` policy rule."""

    @property
    def name(self) -> str:
        """Return the ``implementation`` name policies use for this rule."""

    def evaluate(self, context: RuleEvaluationContext, rule: PolicyRule) -> list[Violation]:
        """Return everything in the merge request that breaks the rule."""


class RuleParameters(BaseModel):
    """Typed view of a rule's YAML ``parameters``; a key that no field reads is a mistake."""

    model_config = ConfigDict(frozen=True)

    rarity: str | None = None
    suggested_fix: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _reject_unread_keys(cls, data: object) -> object:
        """Refuse a misspelt key: its default would switch the rule off, or widen it."""
        read = {
            path
            for name, field in cls.model_fields.items()
            for path in _alias_paths(field.validation_alias or name)
        }
        if unread := sorted(set(_key_paths(data)) - read):
            msg = f"unknown key(s) {', '.join(unread)}"
            raise ValueError(msg)
        return data


def _alias_paths(alias: str | AliasPath | AliasChoices) -> Iterator[str]:
    """Yield every ``group.key`` a field can be read from."""
    choices = alias.choices if isinstance(alias, AliasChoices) else [alias]
    for choice in choices:
        yield ".".join(map(str, choice.path)) if isinstance(choice, AliasPath) else choice


def _key_paths(parameters: object) -> Iterator[str]:
    """Yield every ``group.key`` that a policy file sets; a group without keys sets nothing."""
    if isinstance(parameters, Mapping):
        for group, value in parameters.items():
            if isinstance(value, Mapping):
                yield from (f"{group}.{key}" for key in value)
            elif value is not None:
                yield str(group)


Limit = Annotated[StrictInt, Field(ge=0)]
# A list the rule cannot do without: an empty one would switch the rule off without a word.
Words = Annotated[tuple[Word, ...], Field(min_length=1)]
# The files a rule looks at. Each rule class sets its own default.
ChangedFiles = Annotated[
    tuple[Word, ...], Field(validation_alias=AliasPath("match", "changed_files"))
]

type Check[ParametersT: RuleParameters] = Callable[
    [RuleEvaluationContext, ParametersT], Iterable[Violation]
]


@dataclass(frozen=True)
class RuleImplementation[ParametersT: RuleParameters]:
    """A check function bound to the name YAML policies use for it."""

    name: str
    parameters: type[ParametersT]
    check: Check[ParametersT]

    def evaluate(self, context: RuleEvaluationContext, rule: PolicyRule) -> list[Violation]:
        """Validate the YAML parameters and run the check."""
        parameters = self.parameters.model_validate(rule.parameters)
        return list(self.check(context, parameters))


def implementation[ParametersT: RuleParameters](
    name: str, parameters: type[ParametersT]
) -> Callable[[Check[ParametersT]], RuleImplementation[ParametersT]]:
    """Turn a check function into the rule YAML policies call ``name``."""

    def bind(check: Check[ParametersT]) -> RuleImplementation[ParametersT]:
        return RuleImplementation(name, parameters, check)

    return bind
