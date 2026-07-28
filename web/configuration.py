"""Atomic environment-file persistence and validated Settings helpers."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from pathlib import Path
from types import TracebackType
from typing import Any, Self

from dotenv import set_key

from config.settings import Settings

_ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class EnvFileTransaction:
    """Stage many dotenv updates and publish them with one atomic replace."""

    def __init__(self, env_path: Path) -> None:
        self.env_path = env_path
        self.env_path.parent.mkdir(parents=True, exist_ok=True)
        file_descriptor, temporary_name = tempfile.mkstemp(
            dir=self.env_path.parent,
            prefix=f".{self.env_path.name}.",
            suffix=".tmp",
        )
        os.close(file_descriptor)
        self.temporary_path = Path(temporary_name)
        self._committed = False
        if self.env_path.exists():
            shutil.copyfile(self.env_path, self.temporary_path)
        else:
            self.temporary_path.write_text("", encoding="utf-8")

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def set(self, key: str, value: str) -> None:
        if self._committed:
            raise RuntimeError("Environment transaction is already committed")
        if not _ENV_KEY.fullmatch(key):
            raise ValueError("Invalid environment key")
        if "\n" in value or "\r" in value:
            raise ValueError("Environment values cannot contain newline characters")
        set_key(
            str(self.temporary_path),
            key,
            value,
            quote_mode="never",
        )

    def set_many(self, values: dict[str, str]) -> None:
        for key, value in values.items():
            self.set(key, value)

    def commit(self) -> None:
        if self._committed:
            raise RuntimeError("Environment transaction is already committed")
        with self.temporary_path.open("r+b") as staged:
            os.fsync(staged.fileno())
        os.replace(self.temporary_path, self.env_path)
        self._committed = True

    def close(self) -> None:
        if not self._committed:
            self.temporary_path.unlink(missing_ok=True)


def build_settings_candidate(
    current: Settings,
    updates: dict[str, Any],
) -> Settings:
    """Build a fully validated candidate without mutating the live object."""
    values = current.model_dump(mode="python")
    values.update(updates)
    return type(current).model_validate(values)


def settings_equal(left: Settings, right: Settings) -> bool:
    return left.model_dump(mode="python") == right.model_dump(mode="python")


def copy_settings_values(target: Settings, source: Settings) -> None:
    """Update an existing Settings identity used by dependency closures."""
    for field_name in type(target).model_fields:
        setattr(target, field_name, getattr(source, field_name))
