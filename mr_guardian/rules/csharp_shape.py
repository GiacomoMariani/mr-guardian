"""Checks on the shape of added C# types, methods and fields."""

from collections.abc import Callable, Iterator

from pydantic import AliasPath, Field

from mr_guardian.rules.base import (
    ChangedFiles,
    Limit,
    RuleEvaluationContext,
    RuleParameters,
    Violation,
    implementation,
)
from mr_guardian.rules.csharp import (
    blocks,
    is_public_field,
    is_type_declaration,
    match_method,
    parameter_count,
)
from mr_guardian.rules.files import added_code, reviewable_files
from mr_guardian.rules.tokens import CSHARP, UNITY_CSHARP


class FieldParameters(RuleParameters):
    """The scripts in which public fields are reported."""

    changed_files: ChangedFiles = CSHARP


class SizeParameters(RuleParameters):
    """Size limits cover the game's own scripts, not the packages next to them."""

    changed_files: ChangedFiles = UNITY_CSHARP


class ClassLimit(SizeParameters):
    """The most lines one change may add to a type."""

    maximum: Limit = Field(validation_alias=AliasPath("threshold", "max_class_lines"))


class MethodLimit(SizeParameters):
    """The most lines one change may add to a method."""

    maximum: Limit = Field(validation_alias=AliasPath("threshold", "max_method_lines"))


class ParameterLimit(SizeParameters):
    """The most parameters an added method may have."""

    maximum: Limit = Field(validation_alias=AliasPath("threshold", "max_method_parameters"))


@implementation("csharp_public_fields", FieldParameters)
def public_fields(
    context: RuleEvaluationContext, parameters: FieldParameters
) -> Iterator[Violation]:
    """Flag added public fields."""
    for path, line in added_code(context, parameters.changed_files):
        if is_public_field(line.code):
            yield Violation(
                "Added public C# field should be private or explicitly justified.",
                path,
                line.number,
            )


def _large_blocks(
    context: RuleEvaluationContext,
    limit: ClassLimit | MethodLimit,
    declares: Callable[[str], object],
    label: str,
) -> Iterator[Violation]:
    for file in reviewable_files(context, limit.changed_files):
        for section in context.code_sections(file):
            for block in blocks(section, declares):
                added = sum(line.added for line in block)
                if added > limit.maximum:
                    yield Violation(
                        f"{label} has {added} added lines, above the configured limit of "
                        f"{limit.maximum}.",
                        file.path,
                        block[0].number,
                    )


@implementation("csharp_class_size", ClassLimit)
def class_size(context: RuleEvaluationContext, limit: ClassLimit) -> Iterator[Violation]:
    """Flag types that gain too many lines."""
    yield from _large_blocks(context, limit, is_type_declaration, "C# class")


@implementation("csharp_method_size", MethodLimit)
def method_size(context: RuleEvaluationContext, limit: MethodLimit) -> Iterator[Violation]:
    """Flag methods that gain too many lines."""
    yield from _large_blocks(context, limit, match_method, "C# method")


@implementation("csharp_method_parameters", ParameterLimit)
def method_parameters(context: RuleEvaluationContext, limit: ParameterLimit) -> Iterator[Violation]:
    """Flag added methods with too many parameters."""
    for file in reviewable_files(context, limit.changed_files):
        for section in context.code_sections(file):
            for block in blocks(section, match_method):
                count = parameter_count(block)
                if block[0].added and count > limit.maximum:
                    yield Violation(
                        f"C# method has {count} parameters, above the configured limit of "
                        f"{limit.maximum}.",
                        file.path,
                        block[0].number,
                    )
