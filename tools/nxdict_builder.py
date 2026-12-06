from __future__ import annotations

import argparse
import math
import os
import struct
import sys
import tempfile
import unicodedata
from collections import deque
from pathlib import Path


MAGIC = b"NXDICT4\0"
# Legacy magics the runtime still reads: v1/v2 declare no fold (identity keys).
LEGACY_MAGIC_V1 = b"NXDICT1\0"
LEGACY_MAGIC_V2 = b"NXDICT2\0"
FOLD_FORMS = {"none": 0, "nfc": 1, "nfkc": 2}
# Must match the default language profile in core/src/lang/profile.zig.
DEFAULT_FOLD = "nfkc"
DEFAULT_CASEFOLD = True
MAX_FILE_BYTES = 512 * 1024 * 1024
MAX_LINE_BYTES = 1024 * 1024
MAX_WORD_BYTES = 0xFFFF
MAX_CODEPOINTS = 0x110000
MAX_STATES = 16_000_000
MAX_ENTRIES = 4_000_000
MAX_FLOAT32 = 3.4028234663852886e38

# Must match core/src/pos_tags.zig: IDs are part of the NXDICT ABI. Append only.
POS_TAGS = (
    "", "a", "ad", "ag", "an", "b", "c", "d", "df", "dg", "e", "f", "g", "h", "i",
    "j", "k", "l", "m", "mg", "mq", "n", "ng", "nr", "nrfg", "nrt", "ns", "nt",
    "nz", "nx", "o", "p", "q", "r", "rg", "rr", "rz", "s", "t", "tg", "u", "ud",
    "ug", "uj", "ul", "uv", "uz", "v", "vd", "vg", "vi", "vn", "vq", "w", "x", "y",
    "z", "zg",
    # Universal Dependencies block; must match core/src/pos_tags.zig `upos_base`.
    "ADJ", "ADP", "ADV", "AUX", "CCONJ", "DET", "INTJ", "NOUN", "NUM", "PART",
    "PRON", "PROPN", "PUNCT", "SCONJ", "SYM", "VERB", "X",
)
POS_INDEX = {tag: index for index, tag in enumerate(POS_TAGS) if tag}


def fold_key(word: str, form: str = "none", casefold: bool = False) -> str:
    """Match key for a dictionary word.

    This must agree with `Profile.foldText` in the core: case folding, then
    canonical or compatibility normalization. Composition never crosses a grapheme
    cluster boundary, so normalizing the whole word is equivalent to the per-cluster
    pass the runtime performs.
    """
    key = word.casefold() if casefold else word
    if form != "none":
        key = unicodedata.normalize(form.upper(), key)
    return key


def read_rows(path: Path):
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError(f"{path}: input exceeds {MAX_FILE_BYTES} bytes")
    seen: set[str] = set()
    with path.open("rb") as f:
        line_no = 0
        first_line = True
        while raw_bytes := f.readline(MAX_LINE_BYTES + 1):
            line_no += 1
            if len(raw_bytes) > MAX_LINE_BYTES:
                raise ValueError(f"{path}:{line_no}: line exceeds {MAX_LINE_BYTES} bytes")
            # A UTF-8 BOM is not part of the first word. Windows PowerShell's
            # `Set-Content -Encoding UTF8` writes one by default, and if it reaches the trie
            # the entry becomes unmatchable while looking perfectly fine in an editor.
            if first_line and raw_bytes.startswith(b"\xef\xbb\xbf"):
                raw_bytes = raw_bytes[3:]
                print(f"{path}: stripped a UTF-8 BOM from the first line", file=sys.stderr)
            first_line = False
            try:
                raw = raw_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValueError(f"{path}:{line_no}: invalid UTF-8") from exc
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            tag = ""
            if "\t" in raw:
                fields = raw.rstrip("\r\n").split("\t")
                word = fields[0].strip()
                score_text = fields[1].strip() if len(fields) > 1 else ""
                score_text = score_text or "1.0"
                tag = fields[2].strip() if len(fields) > 2 else ""
            else:
                parts = line.split()
                word = parts[0] if parts else ""
                score_text = parts[1] if len(parts) > 1 else "1.0"
                tag = parts[2] if len(parts) > 2 else ""
            if not word:
                raise ValueError(f"{path}:{line_no}: empty word")
            if word in seen:
                raise ValueError(f"{path}:{line_no}: duplicate word {word!r}")
            try:
                score = float(score_text)
            except ValueError as exc:
                raise ValueError(f"{path}:{line_no}: invalid score {score_text!r}") from exc
            if not math.isfinite(score) or abs(score) > MAX_FLOAT32:
                raise ValueError(f"{path}:{line_no}: score must be a finite float32")
            data = word.encode("utf-8")
            if len(data) > MAX_WORD_BYTES:
                raise ValueError(f"{path}:{line_no}: word exceeds {MAX_WORD_BYTES} UTF-8 bytes")
            seen.add(word)
            if len(seen) > MAX_ENTRIES:
                raise ValueError(f"{path}:{line_no}: entry count exceeds {MAX_ENTRIES}")
            yield word, data, score, POS_INDEX.get(tag, 0)


def apply_fold(rows, form: str, casefold: bool):
    """Rewrite keys through the profile fold, merging collisions.

    Folding can bring distinct source words onto the same key (`APP` and `app`, or
    a fullwidth and a halfwidth form). The lexicon keeps one entry per key: the
    highest-scoring one, so the merge never weakens a term that was already strong.
    """
    merged: dict[str, tuple[str, float, int]] = {}
    order: list[str] = []
    for word, data, score, pos_id in rows:
        key = fold_key(word, form, casefold)
        if not key:
            continue
        if key in merged:
            _, best_score, best_pos = merged[key]
            if score > best_score:
                merged[key] = (key.encode("utf-8"), score, pos_id)
            continue
        order.append(key)
        merged[key] = (key.encode("utf-8"), score, pos_id)
    out = []
    for key in order:
        data, score, pos_id = merged[key]
        if len(data) > MAX_WORD_BYTES:
            raise ValueError(f"folded word exceeds {MAX_WORD_BYTES} UTF-8 bytes: {key!r}")
        out.append((key, data, score, pos_id))
    return out


def build_trie(rows):
    nodes = [{"word_id": 0, "score": 0.0, "children": {}}]
    entries = []
    for word_id, (word, data, score, pos_id) in enumerate(rows, 1):
        node = 0
        for ch in word:
            children = nodes[node]["children"]
            cp = ord(ch)
            if cp not in children:
                if len(nodes) >= MAX_STATES:
                    raise ValueError(f"trie state count exceeds {MAX_STATES}")
                children[cp] = len(nodes)
                nodes.append({"word_id": 0, "score": 0.0, "children": {}})
            node = children[cp]
        nodes[node]["word_id"] = word_id
        nodes[node]["score"] = score
        entries.append((data, pos_id, score))
    return nodes, entries


def find_base(child_codes, used, start):
    base = start
    while True:
        for code in child_codes:
            pos = base + code
            if pos < len(used) and used[pos]:
                break
        else:
            return base
        base += 1


def ensure_len(items, size, fill):
    if len(items) < size:
        items.extend([fill] * (size - len(items)))


def build_dat(nodes):
    codepoints = sorted({cp for node in nodes for cp in node["children"]})
    if len(codepoints) > MAX_CODEPOINTS:
        raise ValueError(f"codepoint count exceeds {MAX_CODEPOINTS}")
    code_id = {cp: i + 1 for i, cp in enumerate(codepoints)}
    trie_to_dat = {0: 0}
    base = [0]
    check = [0]
    used = [True]
    q = deque([0])
    next_base = 1

    while q:
        trie_node = q.popleft()
        dat_state = trie_to_dat[trie_node]
        children = nodes[trie_node]["children"]
        if not children:
            continue
        child_codes = sorted(code_id[cp] for cp in children)
        b = find_base(child_codes, used, next_base)
        next_base = b
        ensure_len(base, dat_state + 1, 0)
        base[dat_state] = b
        for cp, child in children.items():
            target = b + code_id[cp]
            if target >= MAX_STATES:
                raise ValueError(f"double-array state count exceeds {MAX_STATES}")
            ensure_len(base, target + 1, 0)
            ensure_len(check, target + 1, 0)
            ensure_len(used, target + 1, False)
            used[target] = True
            check[target] = dat_state + 1
            trie_to_dat[child] = target
            q.append(child)

    state_count = len(base)
    meta = [(0, 0.0)] * state_count
    for trie_node, dat_state in trie_to_dat.items():
        node = nodes[trie_node]
        meta[dat_state] = (node["word_id"], node["score"])
    return codepoints, base, check, meta


def build(in_path: Path, out_path: Path, fold_form: str = DEFAULT_FOLD, casefold: bool = DEFAULT_CASEFOLD) -> tuple[int, int, int]:
    rows = list(read_rows(in_path))
    if fold_form != "none" or casefold:
        rows = apply_fold(rows, fold_form, casefold)
    nodes, entries = build_trie(rows)
    codepoints, base, check, meta = build_dat(nodes)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile("wb", dir=out_path.parent, delete=False) as f:
            temp_path = Path(f.name)
            f.write(MAGIC)
            # Declared fold: the runtime rejects a dictionary whose keys were folded
            # differently from the profile loading it.
            f.write(struct.pack("<BB", FOLD_FORMS[fold_form], 1 if casefold else 0))
            f.write(struct.pack("<III", len(codepoints), len(base), len(entries)))

            # Every table starts on an eight-byte boundary. The header ends at byte 22, which left
            # the first table two bytes off; x86 tolerates an unaligned load and ARMv7 raises
            # SIGBUS, which is how this was found. Aligning every table also covers element types
            # that need more than four bytes.
            def pad_to(eight: int = 8) -> None:
                f.write(b"\x00" * (-f.tell() % eight))

            pad_to()
            for cp in codepoints:
                f.write(struct.pack("<I", cp))
            pad_to()
            for item in base:
                f.write(struct.pack("<I", item))
            pad_to()
            for item in check:
                f.write(struct.pack("<I", item))
            pad_to()
            for word_id, score in meta:
                f.write(struct.pack("<If", word_id, score))
            pad_to()
            for data, pos_id, score in entries:
                f.write(struct.pack("<HHf", len(data), pos_id, score))
                f.write(data)
            pad_to()
            for _, pos_id, _ in entries:
                f.write(struct.pack("<H", pos_id))
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, out_path)
        temp_path = None
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
    return len(entries), len(base), len(codepoints)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--fold",
        choices=["none", "nfc", "nfkc"],
        default=DEFAULT_FOLD,
        help="fold dictionary keys with this normalization form; must match the "
        "runtime language profile that will load the dictionary",
    )
    parser.add_argument(
        "--casefold",
        action=argparse.BooleanOptionalAction,
        default=DEFAULT_CASEFOLD,
        help="case-fold dictionary keys; must match the runtime profile",
    )
    args = parser.parse_args()

    entries, states, codes = build(args.input, args.output, args.fold, args.casefold)
    print(f"wrote\tentries={entries}\tstates={states}\tcodes={codes}\t{args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
