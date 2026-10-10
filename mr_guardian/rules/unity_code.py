"""Checks on Unity runtime code: event leaks, per-frame allocations and pooling."""

import re
from collections.abc import Iterator
from itertools import chain, zip_longest
from typing import NamedTuple, Self

from pydantic import AliasPath, Field

from mr_guardian.models.policy import Word
from mr_guardian.models.review_input import ChangedFile
from mr_guardian.rules.base import (
    ChangedFiles,
    RuleEvaluationContext,
    RuleParameters,
    Violation,
    Words,
    implementation,
)
from mr_guardian.rules.csharp import TYPE_ARGUMENTS, lines_in_methods
from mr_guardian.rules.files import reviewable_files
from mr_guardian.rules.source_text import CodeLine, Section, added_only, token_matcher
from mr_guardian.rules.tokens import CSHARP

# Structs: ``new Vector3(...)`` is a stack value and never reaches the GC.
VALUE_TYPES = (
    "Vector2|Vector3|Vector4|Vector2Int|Vector3Int|Quaternion|Matrix4x4|Color|Color32|Rect"
    "|RectInt|Bounds|BoundsInt|Ray|Ray2D|Plane|Pose|LayerMask|ContactFilter2D|RaycastHit"
    "|RaycastCommand|NativeArray|TimeSpan|DateTime|float2|float3|float4|int2|int3|quaternion"
).split("|")

# ``+=`` subscribes when the right side is a method group, a lambda or a new delegate.
_HANDLER = re.compile(
    r"\s*(?:(?!Mathf?\.|MathF\.|(?:System\.)?Environment\.)(?:\w+\.)*(?P<name>[A-Z]\w*)\s*;"
    r"|(?:(?:async|static)\b\s*)*(?:(?:\w+|\([^()]*\))\s*=>|delegate\b)"
    r"|new\s+[\w.]*(?:Handler|Action|Callback)\b)"
)
# ``_score += enemy.Points``: a variable, or a value of Unity such as ``transform.position``, grows
# by a member of another object. An event is written ``enemy.Died``, ``Died`` or ``onDied``, and
# its handler is called ``On...`` or ``Handle...``.
_NUMBER = re.compile(
    r"(?!on[A-Z])_*[a-z]\w*"
    r"|.*\.(?:(?:local|anchored)?[pP]osition|(?:local)?[eE]ulerAngles|localScale|sizeDelta"
    r"|(?:linear|angular)?[vV]elocity|color|text|value|[xyzwrgba])"
    r"|.*\]"  # an element: ``scores[i] += enemy.Points``
)
_MEMBER = re.compile(r"\s*(?:\w+\.)+(?!On[A-Z]|Handle)[A-Z]\w*\s*;")
# A constant, field or property of the file: ``score += Step`` adds a number.
_VALUE = re.compile(r"[\w>\]?](?<!\breturn)\s+([A-Z]\w*)\s*(?:=(?!=)|;|\{)")
# What the file declares as an event is no number, however it is spelt.
_EVENT = re.compile(rf"\bevent\s+[\w.:]+(?:{TYPE_ARGUMENTS})?\??\s+(\w+(?:\s*,\s*\w+)*)\s*[;={{]")
# ``all.ForEach(e => e.Died += Go);``: what closes the call is no part of the handler.
_CALL_END = re.compile(r"(?<![\s)])[\s)]++(?=;)")


class EventParameters(RuleParameters):
    """How a script subscribes to an event, and how it unsubscribes."""

    changed_files: ChangedFiles = CSHARP
    subscribe: Words = Field(
        default=("+=", ".AddListener(", "AddEventListener("),
        validation_alias=AliasPath("match", "subscribe_tokens"),
    )
    unsubscribe: tuple[Word, ...] = Field(
        default=("-=", ".RemoveListener(", ".RemoveAllListeners(", "RemoveEventListener("),
        validation_alias=AliasPath("match", "unsubscribe_tokens"),
    )


class AllocationParameters(RuleParameters):
    """The methods that run every frame, and what allocates memory in them."""

    changed_files: ChangedFiles = CSHARP
    callbacks: Words = Field(
        default=("Update", "LateUpdate", "FixedUpdate"),
        validation_alias=AliasPath("match", "callbacks"),
    )
    tokens: Words = Field(
        default=(
            "new ",
            "new[",
            ".Where(",
            ".Select(",
            ".ToList(",
            ".ToArray(",
            "string.Format(",
            '$"',
            '$@"',
            '@$"',
        ),
        validation_alias=AliasPath("match", "allocation_tokens"),
    )
    value_types: tuple[Word, ...] = Field(
        default=tuple(VALUE_TYPES), validation_alias=AliasPath("match", "value_types")
    )


class PoolingParameters(RuleParameters):
    """The methods that run during play, and the calls that belong in a pool."""

    changed_files: ChangedFiles = CSHARP
    tokens: Words = Field(
        default=("Instantiate(", "Instantiate<", "Destroy("),
        validation_alias=AliasPath("match", "pooling_tokens"),
    )
    method_names: Words = Field(
        default=(
            "Update",
            "LateUpdate",
            "FixedUpdate",
            "Spawn",
            "Despawn",
            "Fire",
            "Shoot",
            "OnTrigger",
            "OnCollision",
        ),
        validation_alias=AliasPath("match", "runtime_method_name_contains"),
    )


class Declared(NamedTuple):
    """The names a file gives to its events, and to its constants, fields and properties."""

    events: set[str]
    values: set[str]

    @classmethod
    def in_source(cls, source: str) -> Self:
        """Collect the names from the visible code of a file."""
        events = re.findall(r"\w+", " ".join(_EVENT.findall(source)))
        return cls(set(events), set(_VALUE.findall(source)))


def _plain(code: str) -> str:
    """Leave out what changes nothing: blanks inside a line, and ``this.``."""
    return re.sub(r"[^\S\n]|\bthis\.", "", code)


def _adds_a_value(target: str, added: str, declared: Declared) -> bool:
    """Return whether ``target += added`` changes a number or a text instead of an event."""
    handler = _HANDLER.match(added)
    is_argument = target.count("(") > target.count(")")  # ``Show(score += enemy.Points)``
    if handler is None or is_argument or handler["name"] in declared.values:
        return True
    return target not in declared.events and bool(
        _NUMBER.fullmatch(target) and _MEMBER.match(added)
    )


def _subscriptions(
    code: str, tokens: tuple[str, ...], declared: Declared
) -> Iterator[tuple[str, str]]:
    """Yield every event a line subscribes to, such as ``health.OnChanged``, and the handler."""
    for statement in re.split(r"(?<=[;{}])", code):
        for token in tokens:
            before, found, after = statement.partition(token)
            if not found:
                continue
            event = _plain(re.split(r"=>|\s", before.rstrip())[-1])
            after = _CALL_END.sub("", after)
            if token.strip() == "+=" and _adds_a_value(event, after, declared):
                continue
            handler, end, _ = _plain(after).partition(";")
            yield event, handler + end
            break


def _is_removed(event: str, handler: str, tokens: tuple[str, ...], visible: str) -> bool:
    """Return whether the event, or this handler on another object's event, is unsubscribed."""
    member = event[event.rfind(".") :] if "." in event else event
    return any(event + token in visible or member + token + handler in visible for token in tokens)


def _added_code(lines: Section) -> Iterator[tuple[CodeLine, str]]:
    """Yield each added line; one that ends in ``+=`` is read together with the next line."""
    for line, following in zip_longest(lines, lines[1:]):
        if line.added:
            continues = following is not None and line.code.rstrip().endswith("+=")
            yield line, line.code + following.code if continues else line.code


@implementation("unity_event_subscription", EventParameters)
def event_subscription(
    context: RuleEvaluationContext, parameters: EventParameters
) -> Iterator[Violation]:
    """Flag added subscriptions whose event is never unsubscribed in the visible code."""
    removals = tuple(filter(None, map(_plain, parameters.unsubscribe)))
    for file in reviewable_files(context, parameters.changed_files):
        sections = context.code_sections(file)
        source = "\n".join(line.code for lines in sections for line in lines)
        declared = Declared.in_source(source)
        visible = _plain(source)
        visible += "\n" + _CALL_END.sub("", visible)  # with and without what closes a call
        for line, code in chain.from_iterable(map(_added_code, sections)):
            added = _subscriptions(code, parameters.subscribe, declared)
            if any(not _is_removed(*found, removals, visible) for found in added):
                yield Violation(
                    "Added event subscription without a matching unsubscribe visible in the "
                    "changed file diff.",
                    file.path,
                    line.number,
                )


def _own_structs(context: RuleEvaluationContext, file: ChangedFile) -> set[str]:
    """Return the structs a file declares: ``new Move { ... }`` is a stack value as well."""
    code = "\n".join(line.code for lines in context.code_sections(file) for line in lines)
    return set(re.findall(r"\bstruct\s+(\w+)", code))


@implementation("unity_per_frame_allocation", AllocationParameters)
def per_frame_allocation(
    context: RuleEvaluationContext, parameters: AllocationParameters
) -> Iterator[Violation]:
    """Flag likely heap allocations added inside per-frame callbacks."""
    allocates = token_matcher(parameters.tokens)
    for file in reviewable_files(context, parameters.changed_files):
        value_types = {*parameters.value_types, *_own_structs(context, file)}
        names = "|".join(map(re.escape, sorted(value_types))) or "(?!)"  # no name, no match
        # An array of structs is a heap object, and so is an object of a class inside a struct.
        structs = re.compile(
            rf"\bnew\s+(?:\w+\.)*(?:{names})\b(?!\s*(?:\.|(?:{TYPE_ARGUMENTS}\s*+)?\[))"
        )
        for section in context.code_sections(file):
            for line in added_only(lines_in_methods(section, parameters.callbacks.__contains__)):
                if allocates(structs.sub("", line.code)):
                    yield Violation(
                        "Added likely allocation inside Unity per-frame callback; consider "
                        "caching, pooling, or moving work out of the frame loop.",
                        file.path,
                        line.number,
                    )


@implementation("unity_runtime_instantiation", PoolingParameters)
def runtime_instantiation(
    context: RuleEvaluationContext, parameters: PoolingParameters
) -> Iterator[Violation]:
    """Flag Instantiate/Destroy added to methods that run during play."""
    spawns = token_matcher(parameters.tokens)

    def runs_in_play(name: str) -> bool:
        return any(part in name for part in parameters.method_names)

    for file in reviewable_files(context, parameters.changed_files):
        for section in context.code_sections(file):
            for line in added_only(lines_in_methods(section, runs_in_play)):
                if spawns(line.code):
                    yield Violation(
                        "Added runtime Instantiate/Destroy usage; validate whether object "
                        "pooling is needed for this spawn/despawn path.",
                        file.path,
                        line.number,
                    )
