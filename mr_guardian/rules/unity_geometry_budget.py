"""Triangle budget for changed Wavefront ``.obj`` meshes.

Binary formats (``.fbx``, ``.blend``, ``.dae``) need a mesh library and are skipped.
"""

from collections.abc import Iterator
from pathlib import Path

from pydantic import AliasPath, Field

from mr_guardian.rules.base import (
    ChangedFiles,
    Limit,
    RuleEvaluationContext,
    RuleParameters,
    Violation,
    implementation,
)
from mr_guardian.rules.files import lfs_note, reviewable_files


class GeometryBudget(RuleParameters):
    """The most triangles one mesh may have."""

    changed_files: ChangedFiles = ()
    maximum: Limit = Field(
        default=50_000, validation_alias=AliasPath("threshold", "block_triangles")
    )
    warn_at: Limit | None = Field(  # reserved by the policy file, not checked yet
        default=None, validation_alias=AliasPath("threshold", "warn_triangles")
    )


@implementation("unity_geometry_triangle_budget", GeometryBudget)
def geometry_budget(context: RuleEvaluationContext, budget: GeometryBudget) -> Iterator[Violation]:
    """Flag meshes at or above the triangle budget."""
    pointers: list[Path] = []
    for file in reviewable_files(context, budget.changed_files):
        mesh = context.checkout_path(file.path) if file.path.suffix.lower() == ".obj" else None
        if mesh is None:
            continue
        if context.is_lfs_pointer(file.path):
            pointers.append(file.path)
            continue
        triangles = triangle_count(mesh)
        if triangles and triangles >= budget.maximum:
            yield Violation(
                f"Mesh {file.path.as_posix()} has ~{triangles:,} triangles, over the "
                f"{budget.maximum:,} budget. Decimate the mesh or add LODs.",
                file.path,
            )
    yield from lfs_note(pointers, "the triangle count")


def triangle_count(mesh: Path) -> int:
    """Count triangles line by line: a face of N vertices is N - 2 triangles."""
    with mesh.open("rb") as lines:
        return sum(
            max(0, len(line.split()) - 3)
            for line in lines
            if line.lstrip().startswith((b"f ", b"f\t"))
        )
