"""Single authoritative filesystem filter for generated caches, VCS dirs, and secret files."""
from __future__ import annotations

from pathlib import Path

GENERATED_DIRECTORIES = frozenset({
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "node_modules",
})
VCS_DIRECTORIES = frozenset({".git", ".hg", ".svn"})
SCAN_SKIP_DIRECTORIES = GENERATED_DIRECTORIES | VCS_DIRECTORIES | frozenset({".venv", "venv", ".asl"})
GENERATED_FILES = frozenset({".DS_Store", "Thumbs.db"})
GENERATED_FILE_SUFFIXES = (".pyc", ".pyo")

SECRET_FILE_NAMES = frozenset({".env", "id_ed25519", "id_rsa"})
SECRET_FILE_SUFFIXES = frozenset({".key", ".p12", ".pem", ".pfx"})


def is_secret_filename(name: str) -> bool:
    lower = name.lower()
    return (
        lower in SECRET_FILE_NAMES
        or (lower.startswith(".env.") and lower != ".env.example")
        or Path(lower).suffix in SECRET_FILE_SUFFIXES
    )


def ignore_generated(_directory: str, names: list[str]) -> set[str]:
    """shutil.copytree / walker ignore filter for generated caches & VCS metadata.

    Intentionally does NOT drop secret files so secret-bearing packages are caught
    and rejected by authored-material validation rather than silently stripped.
    """
    return {
        name
        for name in names
        if name in GENERATED_DIRECTORIES
        or name in VCS_DIRECTORIES
        or name in GENERATED_FILES
        or name.endswith(GENERATED_FILE_SUFFIXES)
    }


def ignore_generated_and_secrets(_directory: str, names: list[str]) -> set[str]:
    """Ignore filter for copying host-owned runtime bases (e.g. DeepSeek base presets).

    Reuses is_secret_filename so case-insensitive .env variants and secret key/cert
    extensions are excluded consistently while authored Skill validation still raises
    SECRET_FILE_PRESENT.
    """
    return {
        name
        for name in names
        if name in GENERATED_DIRECTORIES
        or name in VCS_DIRECTORIES
        or name in GENERATED_FILES
        or name.endswith(GENERATED_FILE_SUFFIXES)
        or is_secret_filename(name)
    }
