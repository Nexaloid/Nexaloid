from .token import Token
from .normalization import NormalizedText, NormalizedToken, NormalizationError, normalize_with_offsets, tokenize_normalized
from .tokenizer import (
    Mode,
    TokenTextBatch,
    Tokenizer,
    entity_artifact_path,
    entity_manifest,
    entity_manifest_path,
    entity_plugin_config,
    entity_plugin_path,
    entity_runtime_params,
    hmm_artifact_path,
    hmm_manifest,
    hmm_manifest_path,
    hmm_plugin_config,
    hmm_runtime_params,
    SUPPORTED_CORE,
    core_satisfies,
    require_core,
    runtime_version,
)

try:
    from importlib.metadata import PackageNotFoundError, version

    __version__ = version("nexaloid")
except PackageNotFoundError:
    __version__ = "0.0.0.dev0"

__all__ = [
    "Mode",
    "Token",
    "NormalizedText",
    "NormalizedToken",
    "NormalizationError",
    "normalize_with_offsets",
    "tokenize_normalized",
    "Tokenizer",
    "entity_artifact_path",
    "entity_manifest",
    "entity_manifest_path",
    "entity_plugin_config",
    "entity_plugin_path",
    "entity_runtime_params",
    "hmm_artifact_path",
    "hmm_manifest",
    "hmm_manifest_path",
    "hmm_plugin_config",
    "hmm_runtime_params",
    "SUPPORTED_CORE",
    "core_satisfies",
    "require_core",
    "runtime_version",
    "__version__",
]
