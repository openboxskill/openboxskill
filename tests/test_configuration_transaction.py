"""Configuration persistence is atomic and Settings updates remain validated."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from config.settings import Settings
from web.configuration import (
    EnvFileTransaction,
    build_settings_candidate,
    copy_settings_values,
)


def test_env_transaction_commits_multiple_keys_with_one_replace(monkeypatch, tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text("EXISTING=before\n", encoding="utf-8")
    replacements = []
    original_replace = os.replace

    def record_replace(source, destination):
        replacements.append((source, destination))
        original_replace(source, destination)

    monkeypatch.setattr("web.configuration.os.replace", record_replace)

    with EnvFileTransaction(env_path) as transaction:
        transaction.set_many(
            {
                "EXISTING": "after",
                "OPENAI_MODEL": "gpt-5",
            }
        )
        assert env_path.read_text(encoding="utf-8") == "EXISTING=before\n"
        transaction.commit()

    published = [
        (source, destination)
        for source, destination in replacements
        if Path(destination) == env_path
    ]
    assert len(published) == 1
    persisted = env_path.read_text(encoding="utf-8")
    assert "EXISTING=after" in persisted
    assert "OPENAI_MODEL=gpt-5" in persisted


def test_env_transaction_without_commit_removes_staged_file(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text("EXISTING=before\n", encoding="utf-8")

    with EnvFileTransaction(env_path) as transaction:
        transaction.set("EXISTING", "after")
        temporary_path = transaction.temporary_path
        assert temporary_path.is_file()

    assert env_path.read_text(encoding="utf-8") == "EXISTING=before\n"
    assert temporary_path.exists() is False


def test_env_transaction_commit_failure_preserves_original(monkeypatch, tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text("EXISTING=before\n", encoding="utf-8")

    with EnvFileTransaction(env_path) as transaction:
        transaction.set("EXISTING", "after")
        temporary_path = transaction.temporary_path
        monkeypatch.setattr(
            "web.configuration.os.replace",
            lambda *_args: (_ for _ in ()).throw(OSError("replace failed")),
        )
        with pytest.raises(OSError, match="replace failed"):
            transaction.commit()

    assert env_path.read_text(encoding="utf-8") == "EXISTING=before\n"
    assert temporary_path.exists() is False


def test_env_transaction_rejects_newline_values(tmp_path):
    with (
        EnvFileTransaction(tmp_path / ".env") as transaction,
        pytest.raises(ValueError, match="newline"),
    ):
        transaction.set("OPENAI_MODEL", "safe\nINJECTED=value")


def test_settings_candidate_validates_and_copy_preserves_identity(tmp_path):
    settings = Settings(
        _env_file=None,
        llm_provider="local",
        bigbox_memory_dir=tmp_path / "data",
    )
    candidate = build_settings_candidate(
        settings,
        {"openai_model": "gpt-5", "openai_temperature": 0.7},
    )

    assert candidate is not settings
    assert settings.openai_model == "gpt-4o-mini"
    copy_settings_values(settings, candidate)
    assert settings.openai_model == "gpt-5"
    assert settings.openai_temperature == 0.7

    with pytest.raises(ValueError):
        build_settings_candidate(settings, {"openai_temperature": 3.0})
