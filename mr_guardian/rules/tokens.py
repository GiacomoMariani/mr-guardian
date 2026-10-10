"""Checks that flag added lines containing a configured token."""

from collections.abc import Iterator

from pydantic import AliasChoices, AliasPath, Field

from mr_guardian.models.policy import Word
from mr_guardian.rules.base import (
    ChangedFiles,
    Check,
    RuleEvaluationContext,
    RuleParameters,
    Violation,
    implementation,
)
from mr_guardian.rules.csharp import lines_in_methods
from mr_guardian.rules.files import reviewable_files
from mr_guardian.rules.source_text import added_only, token_matcher

UNITY_CSHARP = ("Assets/**/*.cs",)
CSHARP = ("**/*.cs",)  # a Unity package keeps its scripts outside ``Assets``
MAX_QUOTED_CHARS = 200  # a generated line can be longer than a whole GitLab comment may be


class TokenParameters(RuleParameters):
    """The words a rule looks for, and the methods that may contain them."""

    changed_files: ChangedFiles = CSHARP
    tokens: tuple[Word, ...] = Field(
        default=(),
        validation_alias=AliasChoices(
            AliasPath("match", "added_lines_contain"),
            AliasPath("match", "resource_tokens"),
        ),
    )
    allowed_methods: tuple[Word, ...] = Field(
        default=(), validation_alias=AliasPath("match", "allowed_methods")
    )


class DebugLogParameters(TokenParameters):
    """Tools outside ``Assets`` never reach a player, so they may log."""

    changed_files: ChangedFiles = UNITY_CSHARP


class PrintParameters(TokenParameters):
    """The scripts in which ``print`` is reported."""

    changed_files: ChangedFiles = ("**/*.py",)


class CachedLookupParameters(TokenParameters):
    """A lookup in ``Awake`` runs once and is stored, so it is allowed there."""

    allowed_methods: tuple[Word, ...] = Field(
        default=("Awake",), validation_alias=AliasPath("match", "allowed_methods")
    )


def _shorten(text: str) -> str:
    return text if len(text) <= MAX_QUOTED_CHARS else f"{text[:MAX_QUOTED_CHARS]}..."


def added_token(message: str, *defaults: str, members: bool = True) -> Check[TokenParameters]:
    """Build a check that reports ``message`` for every added line with a token."""

    def check(context: RuleEvaluationContext, parameters: TokenParameters) -> Iterator[Violation]:
        matches = token_matcher(parameters.tokens or defaults, members=members)
        for file in reviewable_files(context, parameters.changed_files):
            for section in context.code_sections(file):
                allowed = set(lines_in_methods(section, parameters.allowed_methods.__contains__))
                for line in added_only(section):
                    if line not in allowed and matches(line.code):
                        yield Violation(
                            message.format(line=_shorten(line.text.strip())), file.path, line.number
                        )

    return check


TOKEN_RULES = (
    implementation("csharp_debug_log", DebugLogParameters)(
        added_token(
            "Debug logging should not be introduced in production Unity C# code unless "
            "explicitly allowed.",
            "Debug.Log",
            "print(",
        )
    ),
    implementation("python_print", PrintParameters)(
        added_token(
            "print calls should not be introduced in production Python code; use structured "
            "logging instead.",
            "print(",
            members=False,
        )
    ),
    implementation("csharp_get_component", CachedLookupParameters)(
        added_token(
            "Added line contains discouraged token: {line}", "GetComponent<", "TryGetComponent<"
        )
    ),
    implementation("unity_raw_input_usage", TokenParameters)(
        added_token(
            "Added line contains discouraged token: {line}",
            "UnityEngine.Input.",
            "Input.GetKey",
            "Input.GetButton",
            "Input.GetAxis",
            "Input.GetMouseButton",
            "KeyCode.",
        )
    ),
    implementation("unity_resources_load", TokenParameters)(
        added_token(
            "Added Resources.Load usage; check Addressables, serialized references, or "
            "document an explicit asset-loading plan.",
            "Resources.Load",
        )
    ),
)
