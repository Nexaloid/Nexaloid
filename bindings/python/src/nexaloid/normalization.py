"""Opt-in Unicode normalization with conservative source offset mapping.

Normalization is deliberately outside the native tokenizer path: callers can
normalize for matching while preserving an exact mapping back to the original
string. Mapping is per source run (a starter plus combining marks), so one
normalized character may cover several original codepoints.
"""
from __future__ import annotations

from dataclasses import dataclass
import unicodedata
from typing import Iterable

from .token import Token

_ALLOWED = {"NFC", "NFD", "NFKC", "NFKD"}


class NormalizationError(ValueError):
    pass


@dataclass(frozen=True)
class NormalizedToken:
    token: Token
    normalized_text: str
    original_text: str


@dataclass(frozen=True)
class NormalizedText:
    original: str
    text: str
    form: str
    source_spans: tuple[tuple[int, int], ...]
    original_char_to_byte: tuple[int, ...]
    normalized_char_to_byte: tuple[int, ...]

    def map_char_span(self, start: int, end: int) -> tuple[int, int]:
        if not (0 <= start <= end <= len(self.text)):
            raise NormalizationError("normalized character span is out of range")
        if start == end:
            boundary = 0 if not self.source_spans else (self.source_spans[start][0] if start < len(self.source_spans) else len(self.original))
            return boundary, boundary
        spans = self.source_spans[start:end]
        return min(a for a, _ in spans), max(b for _, b in spans)

    def map_byte_span(self, start: int, end: int) -> tuple[int, int]:
        if not (0 <= start <= end <= len(self.text.encode("utf-8"))):
            raise NormalizationError("normalized byte span is out of range")
        raw = self.text.encode("utf-8")
        if start == end:
            return self.map_char_span(len(raw[:start].decode("utf-8", "ignore")), len(raw[:start].decode("utf-8", "ignore")))
        prefix = raw[:start].decode("utf-8", "strict")
        body = raw[start:end].decode("utf-8", "strict")
        char_start = len(prefix)
        char_end = char_start + len(body)
        orig_start, orig_end = self.map_char_span(char_start, char_end)
        return self.original_char_to_byte[orig_start], self.original_char_to_byte[orig_end]

    def original_slice(self, start: int, end: int) -> str:
        a, b = self.map_char_span(start, end)
        return self.original[a:b]


def normalize_with_offsets(text: str, form: str = "NFKC", *, casefold: bool = False) -> NormalizedText:
    if not isinstance(text, str):
        raise NormalizationError("text must be str")
    if form not in _ALLOWED:
        raise NormalizationError(f"unsupported normalization form: {form}")
    original_offsets = [0]
    for ch in text:
        original_offsets.append(original_offsets[-1] + len(ch.encode("utf-8")))
    out: list[str] = []
    spans: list[tuple[int, int]] = []
    i = 0
    while i < len(text):
        start = i
        i += 1
        while i < len(text) and unicodedata.combining(text[i]):
            i += 1
        run = text[start:i]
        normalized = unicodedata.normalize(form, run)
        if casefold:
            normalized = normalized.casefold()
        out.extend(normalized)
        spans.extend([(start, i)] * len(normalized))
    normalized_text = "".join(out)
    norm_offsets = [0]
    for ch in normalized_text:
        norm_offsets.append(norm_offsets[-1] + len(ch.encode("utf-8")))
    return NormalizedText(text, normalized_text, form, tuple(spans), tuple(original_offsets), tuple(norm_offsets))


def tokenize_normalized(tokenizer, text: str, mode=None, *, form: str = "NFKC", casefold: bool = False, strict: bool = True) -> list[NormalizedToken]:
    mapped = normalize_with_offsets(text, form, casefold=casefold)
    tokens = tokenizer.tokenize(mapped.text, mode) if mode is not None else tokenizer.tokenize(mapped.text)
    result: list[NormalizedToken] = []
    for token in tokens:
        a, b = mapped.map_char_span(token.start_char, token.end_char)
        original = text[a:b]
        if strict:
            start_partial = token.start_char > 0 and mapped.source_spans[token.start_char - 1] == mapped.source_spans[token.start_char]
            end_partial = token.end_char < len(mapped.source_spans) and mapped.source_spans[token.end_char - 1] == mapped.source_spans[token.end_char]
            if start_partial or end_partial:
                raise NormalizationError("token boundary falls inside a normalization source span")
        result.append(NormalizedToken(token, mapped.text[token.start_char:token.end_char], original))
    return result
