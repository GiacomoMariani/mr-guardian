"""Packaged default policy resources."""

from collections.abc import Iterator
from contextlib import contextmanager
from importlib.resources import as_file, files
from pathlib import Path

from mr_guardian.policies.loader import policy_paths_from_directory

DEFAULT_POLICY_DIRECTORY = Path("sources/yaml")
DEFAULT_POLICY_RESOURCE_DIRECTORY = "defaults/yaml"


@contextmanager
def resolve_policy_directory(directory: str | Path) -> Iterator[Path]:
    """Resolve a policy directory, falling back to packaged defaults when appropriate."""
    requested_directory = Path(directory)
    if requested_directory != DEFAULT_POLICY_DIRECTORY or policy_paths_from_directory(directory):
        yield requested_directory
        return

    resource = files("mr_guardian").joinpath(DEFAULT_POLICY_RESOURCE_DIRECTORY)
    with as_file(resource) as packaged_directory:
        yield packaged_directory
