from __future__ import annotations

import array
import ctypes
import itertools
import json
import math
import os
import re
import sys
import threading
import warnings
from enum import IntEnum
from pathlib import Path

from .token import Token


class Mode(IntEnum):
    ACCURATE = 0
    FULL = 1
    SEARCH = 2
    RECALL_SEARCH = 3


class _NxConfig(ctypes.Structure):
    # Keep this layout byte-for-byte compatible with core/include/nexaloid.h.
    _fields_ = [
        ("dict_path", ctypes.c_char_p),
        ("user_dict_path", ctypes.c_char_p),
        ("enable_hmm", ctypes.c_uint32),
        ("enable_normalization", ctypes.c_uint32),
        ("enable_plugins", ctypes.c_uint32),
        ("preserve_whitespace", ctypes.c_uint32),
        ("reserved", ctypes.c_uint32 * 5),
        ("domain_dict_path", ctypes.c_char_p),
    ]


class _NxToken(ctypes.Structure):
    # Token fields mirror NxToken; Python only wraps them into a dataclass.
    _fields_ = [
        ("start_byte", ctypes.c_uint32),
        ("end_byte", ctypes.c_uint32),
        ("start_char", ctypes.c_uint32),
        ("end_char", ctypes.c_uint32),
        ("word_id", ctypes.c_uint32),
        ("pos_id", ctypes.c_uint16),
        ("source", ctypes.c_uint16),
        ("flags", ctypes.c_uint16),
        ("score", ctypes.c_float),
    ]


_CALLBACK = ctypes.CFUNCTYPE(
    None,
    ctypes.POINTER(_NxToken),
    ctypes.POINTER(ctypes.c_char),
    ctypes.c_size_t,
    ctypes.c_void_p,
)


class _NxTokenSpan(ctypes.Structure):
    _fields_ = [
        ("start", ctypes.c_uint32),
        ("count", ctypes.c_uint32),
    ]


class _NxPluginMetadata(ctypes.Structure):
    _fields_ = [
        ("abi_version", ctypes.c_uint32),
        ("name", ctypes.c_char_p),
        ("version", ctypes.c_char_p),
        ("kind", ctypes.c_uint32),
        ("thread_safe", ctypes.c_uint32),
    ]

_BATCH_CALLBACK = ctypes.CFUNCTYPE(
    None,
    ctypes.c_uint32,
    ctypes.POINTER(_NxToken),
    ctypes.POINTER(ctypes.c_char),
    ctypes.c_size_t,
    ctypes.c_void_p,
)

_SOURCES = {
    1: "base_dict",
    2: "user_dict",
    3: "domain_dict",
    4: "rule",
    5: "unknown",
    6: "plugin",
}
_RULE_NAMES = (
    "url",
    "email",
    "timestamp",
    "windows_path",
    "ipv6",
    "number_unit",
    "market_day",
    "ascii_term",
)
_RULE_INDEX = {name: index for index, name in enumerate(_RULE_NAMES)}
_RULE_ALL_MASK = (1 << len(_RULE_NAMES)) - 1
_RULE_DEFAULT_SCORES = [300.0, 300.0, 300.0, 300.0, 300.0, 300.0, 300.0, 3.0]

_PACKAGE_DIR = Path(__file__).resolve().parent
_DICT_DIR = _PACKAGE_DIR / "data" / "dict"
_HMM_DIR = _PACKAGE_DIR / "data" / "hmm"
_ENTITY_DIR = _PACKAGE_DIR / "data" / "entity"
_REPO_DICT_DIR = Path(__file__).resolve().parents[4] / "data" / "dict"
_REPO_HMM_DIR = Path(__file__).resolve().parents[4] / "data" / "hmm"
_REPO_ENTITY_DIR = Path(__file__).resolve().parents[4] / "data" / "entity"
_BUILT_DICT = _DICT_DIR / "nexaloid.nxdict"
_BUILT_TEXT_DICT = _DICT_DIR / "nexaloid.tsv"
_HMM_ARTIFACT = "bmes_hmm_wordhub_lattice.nxhmm"
_HMM_MANIFEST = "bmes_hmm_wordhub_lattice.manifest.json"
_ENTITY_ARTIFACT = "entity_bmes_perceptron.nxbmes"
_ENTITY_MANIFEST = "entity_bmes_perceptron.manifest.json"
_DELETED_WORD_SCORE = -1_000_000.0
_POS_NAMES: dict[int, str | None] = {0: None}


def _pos_name(pos_id: int) -> str | None:
    """Resolve the stable POS tag ID through the core's static table."""
    cached = _POS_NAMES.get(pos_id)
    if cached is not None or pos_id in _POS_NAMES:
        return cached
    raw = _LIB.nx_pos_tag_name(pos_id)
    name = raw.decode("utf-8") if raw else None
    _POS_NAMES[pos_id] = name
    return name
_MAX_HMM_SEARCH_CHARS = 256
_MAX_HMM_SEARCH_CACHE = 1024


def _data_package_dir(name: str) -> Path | None:
    """Path inside the installed nexaloid-data distribution, or None when it is absent."""
    try:
        import nexaloid_data  # noqa: PLC0415 - optional dependency of a source checkout
    except ImportError:
        return None
    base = nexaloid_data.data_dir()
    return base / name


def _require(path: Path, what: str) -> Path:
    if not path.exists():
        raise FileNotFoundError(
            f"{what} not found at {path}. Install the data package (pip install nexaloid-data) "
            "or point NEXALOID_DATA_DIR at a directory holding dict/, hmm/ and entity/."
        )
    return path


def _resolve_dict_path(dict_path: str | os.PathLike[str] | None) -> Path:
    if dict_path is not None:
        return Path(dict_path)
    override = os.environ.get("NEXALOID_DATA_DIR")
    if override:
        candidate = Path(override) / "dict" / "nexaloid.nxdict"
        if candidate.is_file():
            return candidate
        return _require(Path(override) / "dict" / "nexaloid.tsv", "dictionary")
    repo_built = _REPO_DICT_DIR / "nexaloid.nxdict"
    if repo_built.exists():
        return repo_built
    repo_text = _REPO_DICT_DIR / "nexaloid.tsv"
    if repo_text.exists():
        return repo_text
    if _BUILT_DICT.exists():
        return _BUILT_DICT
    if _BUILT_TEXT_DICT.exists():
        return _BUILT_TEXT_DICT
    shipped = _data_package_dir("dict")
    if shipped is not None:
        binary = shipped / "nexaloid.nxdict"
        if binary.is_file():
            return binary
        return _require(shipped / "nexaloid.tsv", "dictionary")
    return _require(_REPO_DICT_DIR / "nexaloid.tsv", "dictionary")


def _data_dir(preferred_repo: Path, packaged: Path, shipped_name: str) -> Path:
    """Repository copy first, then the staged package copy, then the installed data package."""
    if preferred_repo.is_dir():
        return preferred_repo
    if packaged.is_dir():
        return packaged
    shipped = _data_package_dir(shipped_name)
    if shipped is not None:
        return shipped
    raise FileNotFoundError(
        f"{shipped_name} data not found. Install nexaloid-data, or point NEXALOID_DATA_DIR at a "
        "directory holding dict/, hmm/ and entity/."
    )


def hmm_artifact_path() -> Path:
    return _data_dir(_REPO_HMM_DIR, _HMM_DIR, "hmm") / _HMM_ARTIFACT


def hmm_manifest_path() -> Path:
    return _data_dir(_REPO_HMM_DIR, _HMM_DIR, "hmm") / _HMM_MANIFEST


def hmm_manifest() -> dict:
    return json.loads(hmm_manifest_path().read_text(encoding="utf-8"))


def runtime_version() -> str:
    """Version of the loaded native core.

    Domain bundles declare `compat.core`; comparing it against this is how a caller can
    tell, before loading anything, whether the bundle was built for this core line.
    """
    return _LIB.nx_runtime_version().decode("utf-8", "replace")


# The package is date-versioned, so its number says when it was built rather than what it
# works with. Compatibility is this range, and the native core decides it so the four
# bindings cannot drift apart.
SUPPORTED_CORE = ">=1.0,<2"


def core_satisfies(required: str = SUPPORTED_CORE) -> bool:
    """Whether the loaded native core satisfies `required`.

    Accepts `">=1.0,<2"` or a bare minimum such as `"1.0.0"`. Delegates to the native
    implementation, which is the only place the rule is defined.
    """
    return _LIB.nx_core_satisfies(required.encode("utf-8")) != 0


def require_core(required: str = SUPPORTED_CORE) -> None:
    if core_satisfies(required):
        return
    raise NexaloidError(
        f"native runtime {runtime_version()} does not satisfy {required}; "
        "install a nexaloid build that supports this core, or downgrade the core"
    )


# Runtime candidate scores. The release manifest is the source of truth (it is
# regenerated with the artifact and `check_nxhmm.py` fails if it disagrees with the
# plugin's compiled-in defaults), so the binding must not invent its own constants.
_HMM_DEFAULT_RUNTIME = {"hmm_score": -14.0, "lexicon_score": -5.0}


def hmm_runtime_params() -> dict:
    try:
        runtime = hmm_manifest().get("runtime")
    except (OSError, ValueError, KeyError):
        runtime = None
    if not isinstance(runtime, dict):
        return dict(_HMM_DEFAULT_RUNTIME)
    params = dict(_HMM_DEFAULT_RUNTIME)
    for key in params:
        value = runtime.get(key)
        if isinstance(value, (int, float)):
            params[key] = float(value)
    return params


def hmm_plugin_config(artifact: Path | None = None) -> str:
    # `thread_safe` is what lets nx_tokenize_batch stay parallel: the provider is
    # read-only after init (shared immutable model, per-call scratch), so omitting
    # this flag silently serializes batch tokenization whenever HMM is loaded.
    params = hmm_runtime_params()
    return json.dumps(
        {
            "artifact": str(artifact if artifact is not None else hmm_artifact_path()),
            "hmm_score": params["hmm_score"],
            "lexicon_score": params["lexicon_score"],
            "thread_safe": True,
        },
        sort_keys=True,
    )


def entity_artifact_path() -> Path:
    return _data_dir(_REPO_ENTITY_DIR, _ENTITY_DIR, "entity") / _ENTITY_ARTIFACT


def entity_manifest_path() -> Path:
    return _data_dir(_REPO_ENTITY_DIR, _ENTITY_DIR, "entity") / _ENTITY_MANIFEST


def entity_manifest() -> dict:
    return json.loads(entity_manifest_path().read_text(encoding="utf-8"))


# Runtime knobs for the entity provider. As with HMM, the release manifest is the source
# of truth: `export_nxbmes.py` writes manifest["runtime"] and `check_nxbmes.py` fails if it
# disagrees with the plugin's compiled-in constants.
_ENTITY_DEFAULT_RUNTIME = {
    "score_per_char": 3.0,
    "edge_penalty": 10.0,
    "min_margin": 35.0,
}


def entity_runtime_params() -> dict:
    try:
        runtime = entity_manifest().get("runtime")
    except (OSError, ValueError, KeyError):
        runtime = None
    if not isinstance(runtime, dict):
        return dict(_ENTITY_DEFAULT_RUNTIME)
    params = dict(_ENTITY_DEFAULT_RUNTIME)
    for key in params:
        value = runtime.get(key)
        if isinstance(value, (int, float)):
            params[key] = float(value)
    return params


def entity_plugin_config(artifact: Path | None = None) -> str:
    """Build the JSON config for the entity plugin.

    Prefer this over a bare artifact path. The entity provider is stateless after init, so
    declaring `thread_safe` lets nx_tokenize_batch run its workers in parallel; a bare path
    cannot carry the flag and silently serializes batch tokenization (~1.26x slower).
    """
    params = entity_runtime_params()
    return json.dumps(
        {
            "artifact": str(artifact if artifact is not None else entity_artifact_path()),
            "score_per_char": params["score_per_char"],
            "edge_penalty": params["edge_penalty"],
            "min_margin": params["min_margin"],
            "thread_safe": True,
        },
        sort_keys=True,
    )


def _resolve_domain_dict_path(domain: str | None) -> Path | None:
    if domain is None:
        return None
    if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", domain) is None:
        raise ValueError("domain must contain only letters, digits, underscores, and hyphens")
    domain_dir = os.environ.get("NEXALOID_DOMAIN_DICT_DIR")
    if not domain_dir:
        raise ValueError("domain requires NEXALOID_DOMAIN_DICT_DIR")

    root = Path(domain_dir).resolve(strict=True)
    for suffix in (".nxdict", ".tsv", ".txt"):
        candidate = root / f"{domain}{suffix}"
        if candidate.is_file():
            resolved = candidate.resolve(strict=True)
            try:
                resolved.relative_to(root)
            except ValueError as exc:
                raise ValueError("domain dictionary resolves outside NEXALOID_DOMAIN_DICT_DIR") from exc
            return resolved
    raise FileNotFoundError(f"domain dictionary not found: {root / (domain + '.tsv')}")


def _plugin_extension() -> str:
    if sys.platform == "win32":
        return ".dll"
    if sys.platform == "darwin":
        return ".dylib"
    return ".so"


def _hmm_plugin_name() -> str:
    if sys.platform == "win32":
        return "nexaloid_plugin_hmm_lattice.dll"
    if sys.platform == "darwin":
        return "nexaloid_plugin_hmm_lattice.dylib"
    return "nexaloid_plugin_hmm_lattice.so"


def _entity_plugin_name() -> str:
    if sys.platform == "win32":
        return "nexaloid_plugin_entity_bmes.dll"
    if sys.platform == "darwin":
        return "nexaloid_plugin_entity_bmes.dylib"
    return "nexaloid_plugin_entity_bmes.so"


def _resolve_hmm_plugin_path() -> Path:
    explicit = os.environ.get("NEXALOID_HMM_PLUGIN")
    if explicit:
        return Path(explicit)
    name = _hmm_plugin_name()
    root = Path(__file__).resolve().parents[4]
    candidates = [
        _PACKAGE_DIR / "native" / name,
        root / "core" / "zig-out" / "lib" / name,
        root / "core" / "zig-out" / "bin" / name,
    ]
    for path in candidates:
        if path.exists():
            return path
    return candidates[0]


def entity_plugin_path() -> Path:
    explicit = os.environ.get("NEXALOID_ENTITY_BMES_PLUGIN")
    if explicit:
        return Path(explicit)
    name = _entity_plugin_name()
    root = Path(__file__).resolve().parents[4]
    candidates = [
        _PACKAGE_DIR / "native" / name,
        root / "core" / "zig-out" / "lib" / name,
        root / "core" / "zig-out" / "bin" / name,
    ]
    for path in candidates:
        if path.exists():
            return path
    return candidates[0]


def _iter_plugin_paths(path: str | os.PathLike[str]):
    root = Path(path)
    suffix = _plugin_extension()
    for candidate in sorted(root.iterdir()):
        if candidate.is_file() and candidate.name.startswith("nexaloid_plugin") and candidate.name.endswith(suffix):
            yield candidate


def _append_deleted_fallback(out: list[Token], part: str, token: _NxToken) -> None:
    byte_offset = token.start_byte
    for index, ch in enumerate(part):
        data = ch.encode("utf-8")
        out.append(
            Token(
                text=ch,
                start_byte=byte_offset,
                end_byte=byte_offset + len(data),
                start_char=token.start_char + index,
                end_char=token.start_char + index + 1,
                pos=None,
                source="unknown",
                score=-10.0,
                flags=0,
            )
        )
        byte_offset += len(data)


def _load_lib() -> ctypes.CDLL:
    # Bindings are thin wrappers; the native shared library does all tokenization.
    explicit = os.environ.get("NEXALOID_LIB")
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    root = Path(__file__).resolve().parents[4]
    candidates += [
        root / "core" / "zig-out" / "bin" / "nexaloid.dll",
        root / "core" / "zig-out" / "lib" / "libnexaloid.so",
        root / "core" / "zig-out" / "lib" / "libnexaloid.dylib",
        _PACKAGE_DIR / "native" / "nexaloid.dll",
        _PACKAGE_DIR / "native" / "libnexaloid.so",
        _PACKAGE_DIR / "native" / "libnexaloid.dylib",
    ]
    for path in candidates:
        if path.exists():
            return ctypes.CDLL(str(path))
    raise RuntimeError("nexaloid shared library not found; run `zig build` in core or set NEXALOID_LIB")


_LIB = _load_lib()
_LIB.nx_engine_new.argtypes = [ctypes.POINTER(_NxConfig), ctypes.POINTER(ctypes.c_void_p)]
_LIB.nx_engine_new.restype = ctypes.c_int
_LIB.nx_engine_free.argtypes = [ctypes.c_void_p]
_LIB.nx_engine_free.restype = None
_LIB.nx_set_rule_config.argtypes = [
    ctypes.c_void_p,
    ctypes.c_uint32,
    ctypes.POINTER(ctypes.c_float),
    ctypes.c_size_t,
]
_LIB.nx_set_rule_config.restype = ctypes.c_int
_LIB.nx_load_rules_json.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
_LIB.nx_load_rules_json.restype = ctypes.c_int
_LIB.nx_clear_rules.argtypes = [ctypes.c_void_p]
_LIB.nx_clear_rules.restype = ctypes.c_int
_LIB.nx_load_plugin.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
_LIB.nx_load_plugin.restype = ctypes.c_int
_LIB.nx_load_domain_bundle.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
_LIB.nx_load_domain_bundle.restype = ctypes.c_int
_LIB.nx_runtime_version.argtypes = []
_LIB.nx_runtime_version.restype = ctypes.c_char_p
_LIB.nx_core_satisfies.argtypes = [ctypes.c_char_p]
_LIB.nx_core_satisfies.restype = ctypes.c_int
_LIB.nx_plugin_count.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
_LIB.nx_plugin_count.restype = ctypes.c_int
_LIB.nx_plugin_metadata_at.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(_NxPluginMetadata)]
_LIB.nx_plugin_metadata_at.restype = ctypes.c_int
_LIB.nx_plugin_default_config_at.argtypes = [
    ctypes.c_void_p,
    ctypes.c_uint32,
    ctypes.POINTER(ctypes.c_char_p),
]
_LIB.nx_plugin_default_config_at.restype = ctypes.c_int
_LIB.nx_tokenize.argtypes = [
    ctypes.c_void_p,
    ctypes.c_char_p,
    ctypes.c_size_t,
    ctypes.c_int,
    _CALLBACK,
    ctypes.c_void_p,
]
_LIB.nx_tokenize.restype = ctypes.c_int
_LIB.nx_tokenize_batch.argtypes = [
    ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_char_p),
    ctypes.POINTER(ctypes.c_size_t),
    ctypes.c_size_t,
    ctypes.c_int,
    ctypes.c_uint32,
    _BATCH_CALLBACK,
    ctypes.c_void_p,
]
_LIB.nx_tokenize_batch.restype = ctypes.c_int
_LIB.nx_tokenize_batch_alloc.argtypes = [
    ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_char_p),
    ctypes.POINTER(ctypes.c_size_t),
    ctypes.c_size_t,
    ctypes.c_int,
    ctypes.c_uint32,
    ctypes.POINTER(ctypes.c_void_p),
]
_LIB.nx_tokenize_batch_alloc.restype = ctypes.c_int
_LIB.nx_token_batch_token_count.argtypes = [ctypes.c_void_p]
_LIB.nx_token_batch_token_count.restype = ctypes.c_size_t
_LIB.nx_token_batch_tokens.argtypes = [ctypes.c_void_p]
_LIB.nx_token_batch_tokens.restype = ctypes.c_void_p
_LIB.nx_token_batch_text_count.argtypes = [ctypes.c_void_p]
_LIB.nx_token_batch_text_count.restype = ctypes.c_size_t
_LIB.nx_token_batch_spans.argtypes = [ctypes.c_void_p]
_LIB.nx_token_batch_spans.restype = ctypes.POINTER(_NxTokenSpan)
_LIB.nx_token_batch_free.argtypes = [ctypes.c_void_p]
_LIB.nx_token_batch_free.restype = None
_LIB.nx_tokenize_batch_text_blob.argtypes = [
    ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_char_p),
    ctypes.POINTER(ctypes.c_size_t),
    ctypes.c_size_t,
    ctypes.c_int,
    ctypes.c_uint32,
    ctypes.POINTER(ctypes.c_void_p),
]
_LIB.nx_tokenize_batch_text_blob.restype = ctypes.c_int
_LIB.nx_token_text_blob_size.argtypes = [ctypes.c_void_p]
_LIB.nx_token_text_blob_size.restype = ctypes.c_size_t
_LIB.nx_token_text_blob.argtypes = [ctypes.c_void_p]
_LIB.nx_token_text_blob.restype = ctypes.POINTER(ctypes.c_char)
_LIB.nx_token_text_blob_token_count.argtypes = [ctypes.c_void_p]
_LIB.nx_token_text_blob_token_count.restype = ctypes.c_size_t
_LIB.nx_token_text_blob_text_count.argtypes = [ctypes.c_void_p]
_LIB.nx_token_text_blob_text_count.restype = ctypes.c_size_t
_LIB.nx_token_text_blob_spans.argtypes = [ctypes.c_void_p]
_LIB.nx_token_text_blob_spans.restype = ctypes.POINTER(_NxTokenSpan)
_LIB.nx_token_text_blob_free.argtypes = [ctypes.c_void_p]
_LIB.nx_token_text_blob_free.restype = None
_LIB.nx_token_text_blob_offsets.argtypes = [ctypes.c_void_p]
_LIB.nx_token_text_blob_offsets.restype = ctypes.POINTER(ctypes.c_uint32)
_LIB.nx_tokenize_packed_text_blob.argtypes = [
    ctypes.c_void_p,
    ctypes.c_char_p,
    ctypes.c_size_t,
    ctypes.POINTER(ctypes.c_uint32),
    ctypes.c_size_t,
    ctypes.c_int,
    ctypes.c_uint32,
    ctypes.POINTER(ctypes.c_void_p),
]
_LIB.nx_tokenize_packed_text_blob.restype = ctypes.c_int




_LIB.nx_add_word.argtypes = [
    ctypes.c_void_p,
    ctypes.c_char_p,
    ctypes.c_size_t,
    ctypes.c_uint32,
    ctypes.c_float,
    ctypes.c_uint16,
]
_LIB.nx_add_word.restype = ctypes.c_int
_LIB.nx_reload_user_dict.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
_LIB.nx_reload_user_dict.restype = ctypes.c_int
_LIB.nx_status_message.argtypes = [ctypes.c_int]
_LIB.nx_status_message.restype = ctypes.c_char_p
_LIB.nx_pos_tag_name.argtypes = [ctypes.c_uint16]
_LIB.nx_pos_tag_name.restype = ctypes.c_char_p


class NexaloidError(RuntimeError):
    pass


def _normalize_rule_config(rule_config: dict | None) -> tuple[int, list[float]] | None:
    if rule_config is None:
        return None
    enabled_mask = _RULE_ALL_MASK
    scores = list(_RULE_DEFAULT_SCORES)

    def apply_rule(name: str, value) -> None:
        nonlocal enabled_mask
        if name not in _RULE_INDEX:
            raise ValueError(f"unknown rule: {name}")
        bit = 1 << _RULE_INDEX[name]
        if isinstance(value, bool):
            enabled_mask = enabled_mask | bit if value else enabled_mask & ~bit
            return
        if not isinstance(value, dict):
            raise TypeError(f"rule config for {name} must be bool or dict")
        if "enabled" in value:
            enabled_mask = enabled_mask | bit if bool(value["enabled"]) else enabled_mask & ~bit
        if "score" in value:
            score = float(value["score"])
            if not math.isfinite(score):
                raise ValueError(f"rule score for {name} must be finite")
            scores[_RULE_INDEX[name]] = score

    for key, value in rule_config.items():
        if key in ("custom_rules", "version"):
            continue
        if key == "builtin_rules":
            for rule_name, rule_value in value.items():
                apply_rule(rule_name, rule_value)
        elif key == "scores":
            for rule_name, score in value.items():
                apply_rule(rule_name, {"score": score})
        else:
            apply_rule(key, value)
    return enabled_mask, scores


def _custom_rules_json(rule_config: dict | None) -> str | None:
    if not rule_config or "custom_rules" not in rule_config:
        return None
    return json.dumps({"version": rule_config.get("version", 1), "rules": rule_config["custom_rules"]}, ensure_ascii=False)


class TokenTextBatch:
    """Token text for a whole batch, without one Python string per token.

    The core lays the batch out as one NUL-separated UTF-8 buffer plus a start offset per token.
    This object copies that buffer once and decodes on demand, so iterating costs the same as a
    C consumer slicing the same buffer. Building ``list[list[str]]`` costs more by construction,
    which is what :meth:`Tokenizer.tokenize_batch_texts` does.
    """

    __slots__ = ("_blob", "_offsets", "_spans", "_texts")

    def __init__(self, blob: bytes, offsets, spans, texts: int):
        self._blob = blob
        self._offsets = offsets
        self._spans = spans
        self._texts = texts

    def __len__(self) -> int:
        return self._texts

    @property
    def blob(self) -> bytes:
        """The raw NUL-separated buffer, for callers that want to scan it themselves."""
        return self._blob

    @property
    def offsets(self) -> list[int]:
        return self._offsets

    def row(self, index: int) -> list[str]:
        start = self._spans[2 * index]
        count = self._spans[2 * index + 1]
        blob = self._blob
        offsets = self._offsets
        return [blob[offsets[start + i] : offsets[start + i + 1] - 1].decode("utf-8") for i in range(count)]

    def rows(self):
        for index in range(self._texts):
            yield self.row(index)

    def token(self, span_index: int, offset: int) -> str:
        starts = self._offsets
        return self._blob[starts[span_index + offset] : starts[span_index + offset + 1] - 1].decode("utf-8")

    def __iter__(self):
        return self.rows()


class Tokenizer:
    def __init__(
        self,
        dict_path: str | os.PathLike[str] | None = None,
        *,
        domain: str | None = None,
        plugin_dir: str | os.PathLike[str] | None = None,
        plugin_config_json: str | None = None,
        rule_config: dict | None = None,
        preserve_whitespace: bool = False,
    ):
        self._lock = threading.RLock()
        self._closed = False
        self._engine = ctypes.c_void_p()
        self._hmm_engine: ctypes.c_void_p | None = None
        self._hmm_plugin_path: Path | None = None
        self._hmm_config_json: str | None = None
        self._hmm_ready = False
        self._plugins_loaded = False
        self._hmm_search_cache: dict[str, tuple[tuple[int, str], ...]] = {}
        self._words: dict[str, float] = {}
        self._deleted: set[str] = set()

        resolved_dict = _resolve_dict_path(dict_path)
        resolved_domain_dict = _resolve_domain_dict_path(domain)
        self._dict_path = resolved_dict if resolved_dict.exists() else None
        self._user_dict_path = None
        self._domain_dict_path = resolved_domain_dict
        self._rule_config = _normalize_rule_config(rule_config)
        self._rules_json = _custom_rules_json(rule_config)
        self._preserve_whitespace = bool(preserve_whitespace)
        self._engine = self._open_engine()
        try:
            if plugin_dir is not None:
                self.load_plugins(plugin_dir, plugin_config_json)
        except BaseException:
            self.close()
            raise

    def _open_engine(self) -> ctypes.c_void_p:
        engine = ctypes.c_void_p()
        config = _NxConfig()
        resolved_dict = self._dict_path
        resolved_user_dict = self._user_dict_path
        resolved_domain_dict = self._domain_dict_path
        if resolved_dict is not None and resolved_dict.exists():
            config.dict_path = str(resolved_dict).encode("utf-8")
        if resolved_user_dict is not None:
            config.user_dict_path = str(resolved_user_dict).encode("utf-8")
        if resolved_domain_dict is not None:
            config.domain_dict_path = str(resolved_domain_dict).encode("utf-8")
        config.preserve_whitespace = 1 if self._preserve_whitespace else 0
        self._check(_LIB.nx_engine_new(ctypes.byref(config), ctypes.byref(engine)))
        try:
            self._apply_rule_config(engine)
            self._apply_custom_rules(engine)
        except BaseException:
            _LIB.nx_engine_free(engine)
            raise
        return engine

    def _apply_rule_config(self, engine: ctypes.c_void_p) -> None:
        if self._rule_config is None:
            return
        enabled_mask, scores = self._rule_config
        score_array = (ctypes.c_float * len(scores))(*scores)
        self._check(_LIB.nx_set_rule_config(engine, enabled_mask, score_array, len(scores)))

    def _apply_custom_rules(self, engine: ctypes.c_void_p) -> None:
        if self._rules_json is None:
            return
        data = self._rules_json.encode("utf-8")
        self._check(_LIB.nx_load_rules_json(engine, data, len(data)))

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            if self._hmm_engine is not None:
                _LIB.nx_engine_free(self._hmm_engine)
                self._hmm_engine = None
            if self._engine.value is not None:
                _LIB.nx_engine_free(self._engine)
            self._engine = ctypes.c_void_p()
            self._closed = True

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def add_word(self, word: str, freq: float | None = None, tag: str | None = None) -> None:
        with self._lock:
            self._ensure_open()
            if not word:
                raise ValueError("word must not be empty")
            if tag is not None:
                warnings.warn("tag is ignored because Nexaloid does not provide POS tagging", RuntimeWarning, stacklevel=2)
            score = float(freq if freq is not None else 10.0)
            if not math.isfinite(score):
                raise ValueError("word score must be finite")
            self._add_word_score(word, score)

    def _add_word_score(self, word: str, score: float) -> None:
        data = word.encode("utf-8")
        self._check(_LIB.nx_add_word(self._engine, data, len(data), 0, score, 0))
        if self._hmm_engine is not None:
            self._check(_LIB.nx_add_word(self._hmm_engine, data, len(data), 0, score, 0))
        self._words[word] = score
        self._deleted.discard(word)
        self._hmm_search_cache.clear()

    def del_word(self, word: str) -> None:
        with self._lock:
            self._ensure_open()
            if not word:
                raise ValueError("word must not be empty")
            self._add_word_score(word, _DELETED_WORD_SCORE)
            self._deleted.add(word)

    def load_userdict(self, path: str | os.PathLike[str]) -> None:
        with self._lock:
            self._ensure_open()
            resolved = Path(path)
            data = str(resolved).encode("utf-8")
            self._check(_LIB.nx_reload_user_dict(self._engine, data))
            if self._hmm_engine is not None:
                self._check(_LIB.nx_reload_user_dict(self._hmm_engine, data))
            self._user_dict_path = resolved
            self._hmm_search_cache.clear()

    def load_plugin(self, path: str | os.PathLike[str], config_json: str | None = None) -> None:
        with self._lock:
            self._ensure_open()
            path_data = str(Path(path)).encode("utf-8")
            config_data = None if config_json is None else config_json.encode("utf-8")
            self._check(_LIB.nx_load_plugin(self._engine, path_data, config_data))
            self._plugins_loaded = True

    def plugins(self) -> list[dict]:
        """Describe the providers loaded on this engine.

        Each entry reports the plugin's own metadata plus the config defaults it declares,
        so a caller can see which keys exist instead of hardcoding a per-plugin schema.
        """
        with self._lock:
            self._ensure_open()
            count = ctypes.c_uint32(0)
            self._check(_LIB.nx_plugin_count(self._engine, ctypes.byref(count)))
            described: list[dict] = []
            for index in range(count.value):
                metadata = _NxPluginMetadata()
                self._check(_LIB.nx_plugin_metadata_at(self._engine, index, ctypes.byref(metadata)))
                declared = ctypes.c_char_p()
                status = _LIB.nx_plugin_default_config_at(self._engine, index, ctypes.byref(declared))
                defaults = None
                if status == 0 and declared.value:
                    try:
                        defaults = json.loads(declared.value.decode("utf-8"))
                    except ValueError:
                        defaults = None
                described.append(
                    {
                        "index": index,
                        "name": metadata.name.decode("utf-8", "replace") if metadata.name else None,
                        "version": metadata.version.decode("utf-8", "replace") if metadata.version else None,
                        "abi_version": metadata.abi_version,
                        "kind": metadata.kind,
                        "thread_safe": bool(metadata.thread_safe),
                        "default_config": defaults,
                    }
                )
            return described

    def load_domain_bundle(
        self,
        release_dir: str | os.PathLike[str],
        options: dict | None = None,
    ) -> dict:
        """Load a published domain release bundle in one call.

        Reads ``release_dir/release.json``, checks the declared core compatibility, loads
        the domain dictionary with domain provenance, and loads every provider the bundle
        declares. Replaces the manual open-manifest / pick-dictionary / guess-the-plugin-
        config sequence.
        """
        with self._lock:
            self._ensure_open()
            resolved = Path(release_dir)
            if not resolved.is_dir():
                raise NexaloidError(f"domain bundle directory not found: {resolved}")
            manifest_path = resolved / "release.json"
            if not manifest_path.is_file():
                raise NexaloidError(f"domain bundle is missing release.json: {resolved}")
            options_json = json.dumps(options) if options is not None else None
            data = str(resolved).encode("utf-8")
            extra = None if options_json is None else options_json.encode("utf-8")
            self._check(_LIB.nx_load_domain_bundle(self._engine, data, extra))
            self._plugins_loaded = True
            self._hmm_search_cache.clear()
            return json.loads(manifest_path.read_text(encoding="utf-8"))

    def load_plugins(self, path: str | os.PathLike[str], config_json: str | None = None) -> None:
        with self._lock:
            self._ensure_open()
            for plugin_path in _iter_plugin_paths(path):
                self.load_plugin(plugin_path, config_json)

    def load_rules_json(self, json_text: str) -> None:
        with self._lock:
            self._ensure_open()
            data = json_text.encode("utf-8")
            self._check(_LIB.nx_load_rules_json(self._engine, data, len(data)))
            if self._hmm_engine is not None:
                self._check(_LIB.nx_load_rules_json(self._hmm_engine, data, len(data)))
            self._rules_json = json_text
            self._hmm_search_cache.clear()

    def load_rules(self, path: str | os.PathLike[str]) -> None:
        with self._lock:
            self.load_rules_json(Path(path).read_text(encoding="utf-8"))

    def clear_rules(self) -> None:
        with self._lock:
            self._ensure_open()
            self._check(_LIB.nx_clear_rules(self._engine))
            if self._hmm_engine is not None:
                self._check(_LIB.nx_clear_rules(self._hmm_engine))
            self._rules_json = None
            self._hmm_search_cache.clear()

    def suggest_freq(self, segment, tune: bool = False):
        with self._lock:
            self._ensure_open()
            word = "".join(segment) if isinstance(segment, tuple) else str(segment)
            if tune:
                self.add_word(word, freq=20.0)
            return self._words.get(word, 0)

    def _tokenize_with_engine(self, engine: ctypes.c_void_p, text: str, mode: Mode = Mode.ACCURATE) -> list[Token]:
        with self._lock:
            self._ensure_open()
            data = text.encode("utf-8")
            out: list[Token] = []
            callback_error: BaseException | None = None

            @_CALLBACK
            def on_token(token_ptr, text_ptr, text_len, user_data):
                nonlocal callback_error
                del text_ptr, text_len, user_data
                if callback_error is not None:
                    return
                try:
                    token = token_ptr.contents
                    part = data[token.start_byte : token.end_byte].decode("utf-8")
                    if token.source == 2 and token.score <= _DELETED_WORD_SCORE:
                        _append_deleted_fallback(out, part, token)
                        return
                    out.append(
                        Token(
                            text=part,
                            start_byte=token.start_byte,
                            end_byte=token.end_byte,
                            start_char=token.start_char,
                            end_char=token.end_char,
                            pos=_pos_name(int(token.pos_id)),
                            source=_SOURCES.get(token.source, "unknown"),
                            score=float(token.score),
                            flags=int(token.flags),
                        )
                    )
                except BaseException as exc:
                    callback_error = exc

            status = _LIB.nx_tokenize(engine, data, len(data), int(mode), on_token, None)
            if callback_error is not None:
                raise callback_error
            self._check(status)
            return out

    def tokenize(self, text: str, mode: Mode = Mode.ACCURATE) -> list[Token]:
        with self._lock:
            return self._tokenize_with_engine(self._engine, text, mode)

    def tokenize_batch(
        self,
        texts: list[str] | tuple[str, ...],
        mode: Mode = Mode.ACCURATE,
        thread_count: int = 0,
    ) -> list[list[Token]]:
        """Tokenize many texts, optionally across ``thread_count`` workers (0 = core decides).

        The batch is fetched through the flat ABI: one call, one handle, and the tokens are
        converted here instead of receiving a callback per token. When only the token text is
        needed, :meth:`tokenize_batch_texts` skips the object construction.
        """
        with self._lock:
            self._ensure_open()
            if not texts:
                return []
            encoded = [text.encode("utf-8") for text in texts]

            def convert(raws, spans, view, _token_count):
                out: list[list[Token]] = []
                for index, raw in enumerate(raws):
                    start, count = spans[index]
                    row: list[Token] = []
                    for offset in range(count):
                        token = view[start + offset]
                        part = raw[token.start_byte : token.end_byte].decode("utf-8")
                        if token.source == 2 and token.score <= _DELETED_WORD_SCORE:
                            _append_deleted_fallback(row, part, token)
                            continue
                        row.append(
                            Token(
                                text=part,
                                start_byte=token.start_byte,
                                end_byte=token.end_byte,
                                start_char=token.start_char,
                                end_char=token.end_char,
                                pos=_pos_name(int(token.pos_id)),
                                source=_SOURCES.get(token.source, "unknown"),
                                score=float(token.score),
                                flags=int(token.flags),
                            )
                        )
                    out.append(row)
                return out

            return self._with_flat_batch(encoded, mode, thread_count, convert)

    def tokenize_batch_texts(
        self,
        texts: list[str] | tuple[str, ...],
        mode: Mode = Mode.ACCURATE,
        thread_count: int = 0,
    ) -> list[list[str]]:
        """Tokenize many texts and return only their token text.

        The fast path for indexing, statistics or piping into another stage. The core lays the
        whole batch into one NUL-separated buffer, so this costs one copy, one decode and one
        split rather than a Python-level loop over every token.
        """
        with self._lock:
            self._ensure_open()
            if not texts:
                return []
            encoded = [text.encode("utf-8") for text in texts]
            if any(b"\x00" in item for item in encoded):
                raise NexaloidError(
                    "tokenize_batch_texts rejects input containing NUL: it is the token separator"
                )
            text_array = (ctypes.c_char_p * len(encoded))(*encoded)
            len_array = (ctypes.c_size_t * len(encoded))(*(len(item) for item in encoded))
            handle = ctypes.c_void_p()
            self._check(
                _LIB.nx_tokenize_batch_text_blob(
                    self._engine,
                    text_array,
                    len_array,
                    len(encoded),
                    int(mode),
                    max(0, int(thread_count)),
                    ctypes.byref(handle),
                )
            )
            try:
                size = int(_LIB.nx_token_text_blob_size(handle))
                text_count = int(_LIB.nx_token_text_blob_text_count(handle))
                span_ptr = _LIB.nx_token_text_blob_spans(handle)
                spans = [(int(span_ptr[i].start), int(span_ptr[i].count)) for i in range(text_count)]
                if size == 0:
                    return [[] for _ in encoded]
                data = ctypes.string_at(_LIB.nx_token_text_blob(handle), size)
                # Every token is NUL-terminated, so the final split element is the empty tail.
                flat = data.decode("utf-8").split("\x00")[:-1]
                return [flat[start : start + count] for start, count in spans]
            finally:
                _LIB.nx_token_text_blob_free(handle)

    def tokenize_batch_view(
        self,
        texts: list[str] | tuple[str, ...],
        mode: Mode = Mode.ACCURATE,
        thread_count: int = 0,
    ) -> TokenTextBatch:
        """Tokenize a batch and return a view over its text.

        Three bulk copies and no per-token Python work: the blob, the per-token start offsets
        and the per-input spans all move as bytes. That is the same amount of work a C consumer
        does over the same buffer, which is what makes the call cost comparable.
        """
        with self._lock:
            self._ensure_open()
            if not texts:
                return TokenTextBatch(b"", array.array("I", [0]), array.array("I"), 0)
            encoded = [text.encode("utf-8") for text in texts]
            # Pack the inputs into one buffer and describe them with offsets: building an array
            # of 20k pointers through ctypes costs more than the tokenization saves, and the
            # core accepts the packed form directly.
            packed = b"".join(encoded)
            # accumulate runs in C, so the boundary table costs one pass and no Python loop.
            starts = array.array("I", itertools.accumulate(map(len, encoded), initial=0))
            handle = ctypes.c_void_p()
            self._check(
                _LIB.nx_tokenize_packed_text_blob(
                    self._engine,
                    packed,
                    len(packed),
                    ctypes.cast(starts.buffer_info()[0], ctypes.POINTER(ctypes.c_uint32)),
                    len(encoded),
                    int(mode),
                    max(0, int(thread_count)),
                    ctypes.byref(handle),
                )
            )
            try:
                size = int(_LIB.nx_token_text_blob_size(handle))
                text_count = int(_LIB.nx_token_text_blob_text_count(handle))
                token_count = int(_LIB.nx_token_text_blob_token_count(handle))
                spans = array.array("I")
                spans_ptr = _LIB.nx_token_text_blob_spans(handle)
                if text_count:
                    spans.frombytes(ctypes.string_at(spans_ptr, text_count * 8))
                if size == 0:
                    return TokenTextBatch(b"", array.array("I", [0]), spans, text_count)
                blob = ctypes.string_at(_LIB.nx_token_text_blob(handle), size)
                starts = array.array("I")
                offsets_ptr = _LIB.nx_token_text_blob_offsets(handle)
                starts.frombytes(ctypes.string_at(offsets_ptr, (token_count + 1) * 4))
                return TokenTextBatch(blob, starts, spans, text_count)
            finally:
                _LIB.nx_token_text_blob_free(handle)

    def tokenize_packed_view(
        self,
        buffer: bytes,
        offsets,
        mode: Mode = Mode.ACCURATE,
        thread_count: int = 0,
    ) -> TokenTextBatch:
        """Tokenize UTF-8 inputs that the caller already packed into one buffer.

        ``buffer`` is the concatenated input and ``offsets`` holds ``text_count + 1`` byte
        offsets into it. This is the Python equivalent of what a C caller does: no per-input
        encoding, no pointer array, only the tokenization and two table copies.
        """
        with self._lock:
            self._ensure_open()
            if len(buffer) == 0:
                return TokenTextBatch(b"", array.array("I", [0]), array.array("I"), 0)
            if not isinstance(offsets, array.array) or offsets.typecode not in ("I", "L"):
                offsets = array.array("I", offsets)
            text_count = len(offsets) - 1
            if text_count < 1:
                raise NexaloidError("offsets must hold at least two entries")
            handle = ctypes.c_void_p()
            self._check(
                _LIB.nx_tokenize_packed_text_blob(
                    self._engine,
                    buffer,
                    len(buffer),
                    ctypes.cast(offsets.buffer_info()[0], ctypes.POINTER(ctypes.c_uint32)),
                    text_count,
                    int(mode),
                    max(0, int(thread_count)),
                    ctypes.byref(handle),
                )
            )
            try:
                size = int(_LIB.nx_token_text_blob_size(handle))
                text_total = int(_LIB.nx_token_text_blob_text_count(handle))
                token_count = int(_LIB.nx_token_text_blob_token_count(handle))
                spans = array.array("I")
                spans_ptr = _LIB.nx_token_text_blob_spans(handle)
                if text_total:
                    spans.frombytes(ctypes.string_at(spans_ptr, text_total * 8))
                if size == 0:
                    return TokenTextBatch(b"", array.array("I", [0]), spans, text_total)
                blob = ctypes.string_at(_LIB.nx_token_text_blob(handle), size)
                starts = array.array("I")
                starts.frombytes(ctypes.string_at(_LIB.nx_token_text_blob_offsets(handle), (token_count + 1) * 4))
                return TokenTextBatch(blob, starts, spans, text_total)
            finally:
                _LIB.nx_token_text_blob_free(handle)

    def _with_flat_batch(self, encoded, mode, thread_count, consume):
        """Run one flat batch call, hand the raw view to ``consume``, then release the handle.

        ``consume`` must finish reading before it returns: the token array is core-owned memory
        that becomes invalid once the handle is freed, and a ctypes pointer does not keep its
        owner alive.
        """
        text_array = (ctypes.c_char_p * len(encoded))(*encoded)
        len_array = (ctypes.c_size_t * len(encoded))(*(len(item) for item in encoded))
        handle = ctypes.c_void_p()
        self._check(
            _LIB.nx_tokenize_batch_alloc(
                self._engine,
                text_array,
                len_array,
                len(encoded),
                int(mode),
                max(0, int(thread_count)),
                ctypes.byref(handle),
            )
        )
        try:
            text_count = int(_LIB.nx_token_batch_text_count(handle))
            token_count = int(_LIB.nx_token_batch_token_count(handle))
            span_ptr = _LIB.nx_token_batch_spans(handle)
            token_ptr = _LIB.nx_token_batch_tokens(handle)
            spans = [(int(span_ptr[i].start), int(span_ptr[i].count)) for i in range(text_count)]
            view = ctypes.cast(token_ptr, ctypes.POINTER(_NxToken)) if token_count else None
            return consume(encoded, spans, view, token_count)
        finally:
            _LIB.nx_token_batch_free(handle)

    def _token_texts(self, text: str, mode: Mode, HMM: bool = False) -> list[str]:
        with self._lock:
            if HMM and mode == Mode.ACCURATE:
                return self._hmm_overlay_texts(text)
            return [token.text for token in self._tokenize_with_engine(self._engine_for_hmm(HMM), text, mode)]

    def _hmm_overlay_texts(self, text: str) -> list[str]:
        base = self._tokenize_with_engine(self._engine, text, Mode.ACCURATE)
        hmm = self._tokenize_with_engine(self._engine_for_hmm(True), text, Mode.ACCURATE)
        out: list[str] = []
        i = 0
        h = 0
        while i < len(base):
            while h < len(hmm) and hmm[h].end_byte <= base[i].start_byte:
                h += 1
            if h < len(hmm) and hmm[h].start_byte == base[i].start_byte and hmm[h].end_byte > base[i].end_byte:
                j = i
                has_single = False
                while j < len(base) and base[j].end_byte <= hmm[h].end_byte:
                    has_single = has_single or len(base[j].text) == 1
                    j += 1
                if j > i + 1 and base[j - 1].end_byte == hmm[h].end_byte and has_single:
                    out.append(hmm[h].text)
                    i = j
                    h += 1
                    continue
            out.append(base[i].text)
            i += 1
        return out

    def cut(self, text: str, cut_all: bool = False, HMM: bool = False):
        with self._lock:
            words = self._token_texts(text, Mode.FULL if cut_all else Mode.ACCURATE, HMM=HMM)
        yield from words

    def lcut(self, text: str, cut_all: bool = False, HMM: bool = False) -> list[str]:
        with self._lock:
            return self._token_texts(text, Mode.FULL if cut_all else Mode.ACCURATE, HMM=HMM)

    def cut_for_search(self, text: str, HMM: bool = False):
        with self._lock:
            candidates = [
                (token.start_char, token.text)
                for token in self._tokenize_with_engine(self._engine, text, Mode.SEARCH)
                if len(token.text) > 1
            ]
            if HMM:
                candidates.extend(self._cached_hmm_search_terms(text))

            seen: set[str] = set()
            words = []
            for _, word in sorted(candidates, key=lambda item: item[0]):
                if word not in seen:
                    seen.add(word)
                    words.append(word)
        yield from words

    def _cached_hmm_search_terms(self, text: str) -> tuple[tuple[int, str], ...]:
        if len(text) > _MAX_HMM_SEARCH_CHARS:
            return ()
        cached = self._hmm_search_cache.get(text)
        if cached is not None:
            return cached
        terms = tuple(self._hmm_search_terms(text))
        if len(self._hmm_search_cache) >= _MAX_HMM_SEARCH_CACHE:
            self._hmm_search_cache.clear()
        self._hmm_search_cache[text] = terms
        return terms

    def _hmm_search_terms(self, text: str):
        base = self._tokenize_with_engine(self._engine, text, Mode.ACCURATE)
        cache: dict[str, list[str]] = {}
        i = 0
        while i < len(base):
            if len(base[i].text) > 1 and base[i].source != "unknown":
                i += 1
                continue
            start = i
            while i < len(base) and (len(base[i].text) == 1 or base[i].source == "unknown"):
                i += 1
            end = i
            if start > 0 and len(base[start - 1].text) <= 2:
                start -= 1
            snippet = text[base[start].start_char : base[end - 1].end_char]
            if 2 <= len(snippet) <= 8:
                words = cache.get(snippet)
                if words is None:
                    words = self._hmm_overlay_texts(snippet)
                    cache[snippet] = words
                cursor = 0
                for word in words:
                    local_start = snippet.find(word, cursor)
                    if local_start < 0:
                        continue
                    cursor = local_start + len(word)
                    yield base[start].start_char + local_start, word

    def _engine_for_hmm(self, enabled: bool) -> ctypes.c_void_p:
        with self._lock:
            self._ensure_open()
            if not enabled:
                return self._engine
            if self._plugins_loaded:
                return self._engine
            if self._hmm_ready and self._hmm_engine is not None:
                return self._hmm_engine

            plugin_path = _resolve_hmm_plugin_path()
            if not plugin_path.exists():
                raise NexaloidError(f"HMM plugin not found: {plugin_path}")
            config_json = hmm_plugin_config()
            candidate = self._open_engine()
            try:
                for word, score in self._words.items():
                    data = word.encode("utf-8")
                    self._check(_LIB.nx_add_word(candidate, data, len(data), 0, score, 0))
                path_data = str(plugin_path).encode("utf-8")
                config_data = config_json.encode("utf-8")
                self._check(_LIB.nx_load_plugin(candidate, path_data, config_data))
            except BaseException:
                _LIB.nx_engine_free(candidate)
                raise
            self._hmm_engine = candidate
            self._hmm_plugin_path = plugin_path
            self._hmm_config_json = config_json
            self._hmm_ready = True
            return candidate

    def _check(self, status: int) -> None:
        if status != 0:
            msg = _LIB.nx_status_message(status).decode("utf-8", "replace")
            raise NexaloidError(msg)

    def _ensure_open(self) -> None:
        if self._closed:
            raise NexaloidError("tokenizer is closed")
