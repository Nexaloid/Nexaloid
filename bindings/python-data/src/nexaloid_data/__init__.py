"""Locate the Nexaloid runtime data that ships separately from the wheels.

The dictionary alone is 78 MB and identical for every platform and Python version, so embedding it
in each of the thirty platform wheels cost about 0.49 GB per release and pushed the PyPI project
into its 10 GB limit. It lives here instead: one pure-Python wheel per release, installed as a
dependency of `nexaloid`.

`nexaloid` resolves data through this module when it is not running from a source checkout, so
callers should not need to import it directly.
"""
from __future__ import annotations

from pathlib import Path

__all__ = ["data_dir", "dict_path", "hmm_dir", "entity_dir", "missing"]

_PACKAGE_DIR = Path(__file__).resolve().parent
_DATA_DIR = _PACKAGE_DIR / "data"


def data_dir() -> Path:
    """Root of the shipped data tree."""
    return _DATA_DIR


def missing() -> bool:
    """True when the data files are absent, which happens in a source checkout without staging."""
    return not _DATA_DIR.is_dir()


def dict_path() -> Path:
    """The binary dictionary, falling back to the text one for older data builds."""
    binary = _DATA_DIR / "dict" / "nexaloid.nxdict"
    if binary.is_file():
        return binary
    return _DATA_DIR / "dict" / "nexaloid.tsv"


def hmm_dir() -> Path:
    return _DATA_DIR / "hmm"


def entity_dir() -> Path:
    return _DATA_DIR / "entity"