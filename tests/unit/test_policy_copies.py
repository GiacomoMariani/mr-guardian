from importlib.resources import files
from pathlib import Path

import pytest

REPO_POLICIES = sorted((Path(__file__).parents[2] / "sources" / "yaml").glob("*.yml"))


@pytest.mark.parametrize("policy", REPO_POLICIES, ids=lambda path: path.name)
def test_packaged_policy_matches_the_repo_policy(policy: Path) -> None:
    packaged = files("mr_guardian") / "defaults" / "yaml" / policy.name

    assert packaged.read_text(encoding="utf-8") == policy.read_text(encoding="utf-8")
