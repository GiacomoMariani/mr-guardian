"""Environment values become typed settings; nonsense falls back to the default."""

import os
from pathlib import Path

import pytest

from mr_guardian.config import Settings, SettingsFileError, load_env_file


@pytest.mark.parametrize(
    ("variable", "attribute", "raw", "expected"),
    [
        ("MR_GUARDIAN_LLM_SUMMARY_ENABLED", "llm_summary_enabled", "true", True),
        ("MR_GUARDIAN_LLM_SUMMARY_ENABLED", "llm_summary_enabled", " ON ", True),
        ("MR_GUARDIAN_LLM_SUMMARY_ENABLED", "llm_summary_enabled", "false", False),
        ("MR_GUARDIAN_LLM_SUMMARY_ENABLED", "llm_summary_enabled", "0", False),
        ("GITLAB_POST_REVIEW_COMMENTS", "gitlab_post_review_comments", "no", False),
        ("GITLAB_POST_REVIEW_COMMENTS", "gitlab_post_review_comments", "perhaps", False),
        ("MR_GUARDIAN_OPENAI_MAX_RETRIES", "openai_max_retries", "0", 0),
        ("MR_GUARDIAN_OPENAI_MAX_RETRIES", "openai_max_retries", "-1", 2),
        ("MR_GUARDIAN_OPENAI_MAX_RETRIES", "openai_max_retries", "many", 2),
        ("MR_GUARDIAN_OPENAI_TIMEOUT_SECONDS", "openai_timeout_seconds", "1.5", 1.5),
        ("MR_GUARDIAN_OPENAI_TIMEOUT_SECONDS", "openai_timeout_seconds", "0", 30.0),
        ("MR_GUARDIAN_OPENAI_TIMEOUT_SECONDS", "openai_timeout_seconds", "soon", 30.0),
    ],
)
def test_typed_setting(
    monkeypatch: pytest.MonkeyPatch, variable: str, attribute: str, raw: str, expected: object
) -> None:
    monkeypatch.setenv(variable, raw)

    assert getattr(Settings(), attribute) == expected


def test_a_folder_in_place_of_the_settings_file_is_skipped(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    load_env_file(tmp_path)

    assert f"Ignoring the settings file {tmp_path}: it is a folder." in caplog.text


@pytest.mark.parametrize("encoding", ["cp1252", "utf-16"])
def test_a_settings_file_that_is_not_utf8_is_an_error(tmp_path: Path, encoding: str) -> None:
    """Going on with the defaults would open the webhook to everybody."""
    (tmp_path / "settings").write_text("GITLAB_WEBHOOK_SECRET=sécret", encoding=encoding)

    with pytest.raises(SettingsFileError, match="could not be read as UTF-8 text"):
        load_env_file(tmp_path / "settings")


def test_a_settings_file_without_permission_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: object, **__: object) -> str:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "read_text", refuse)

    with pytest.raises(SettingsFileError, match="Permission denied"):
        load_env_file(tmp_path / "settings")


def test_the_last_line_of_a_name_counts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITLAB_WEBHOOK_SECRET", raising=False)
    monkeypatch.setenv("GITLAB_REMOTE_NAME", "real")
    settings = tmp_path / "settings"
    settings.write_text(  # a template first, and the own values below
        "GITLAB_WEBHOOK_SECRET=\nGITLAB_REMOTE_NAME=file\n\nGITLAB_WEBHOOK_SECRET=abc\n",
        encoding="utf-8",
    )

    load_env_file(settings)

    assert (Settings().gitlab_webhook_secret, Settings().gitlab_remote_name) == ("abc", "real")


def test_a_nul_character_in_the_settings_file_is_dropped(tmp_path: Path) -> None:
    (tmp_path / "settings").write_text("GITLAB_REMOTE_NAME=up\0stream\n", encoding="utf-8")

    load_env_file(tmp_path / "settings")

    assert os.environ["GITLAB_REMOTE_NAME"] == "upstream"
