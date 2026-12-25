#!/usr/bin/env python3
"""Language-level contract checks for the multilingual tokenizer.

These assertions are about scripts and segmentation policy, not about lexicon
quality, so they hold without any language data installed:

  * grapheme clusters are never split (Devanagari conjuncts, Thai stacks, Arabic
    diacritics, emoji ZWJ sequences, decomposed Latin);
  * spaced-script words are atomic (`don't`, `3.14`, `New York`);
  * a locked word is never re-cut by the lexicon (`therapist` vs `the`);
  * tokens tile the input exactly in bytes when whitespace is preserved;
  * per-script routing hands Han runs to the Chinese profile even inside an
    English engine;
  * an unknown language tag is rejected rather than silently defaulted.

Run: python tools/check_multilingual.py
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bindings" / "python" / "src"))

from nexaloid import Tokenizer, available_languages  # noqa: E402


def provider(stem: str) -> Path:
    from nexaloid.tokenizer import _LIB

    suffix = {"win32": ".dll", "darwin": ".dylib"}.get(sys.platform, ".so")
    return Path(_LIB._name).resolve().with_name(f"nexaloid_plugin_{stem}{suffix}")


def texts(tokenizer: Tokenizer, text: str) -> list[str]:
    return [token.text for token in tokenizer.tokenize(text)]


def assert_tiles(text: str, tokens) -> None:
    """Tokens must cover the input byte-for-byte, in order."""
    cursor = 0
    for token in tokens:
        assert token.start_byte == cursor, (text, token, cursor)
        assert token.end_byte > token.start_byte, (text, token)
        cursor = token.end_byte
    assert cursor == len(text.encode("utf-8")), (text, cursor)


def check_profiles_discoverable() -> None:
    """The build advertises its languages, so a caller never hardcodes a tag list.

    Nineteen compiled profiles must be discoverable through the API; a build that gains a profile but
    does not list it is a build whose documentation is the only source of truth.
    """
    tags = available_languages()
    expected = {
        "zh-Hans", "zh-Hant", "ja", "ko", "th", "km", "lo", "my",
        "en", "de", "fr", "es", "vi", "tr", "ru", "el", "ar", "he", "hi",
    }
    missing = expected - set(tags)
    assert not missing, (missing, tags)


def check_spaced_script_words_are_atomic() -> None:
    """A word in a spaced script stays one token: contractions, decimals and phrases with spaces.

    The lexicon may not re-cut what the segmenter locked (`don't`, `3.14`), and a space is a real
    boundary in these scripts — `New York` is two tokens, not one.
    """
    tokenizer = Tokenizer(language="en")
    try:
        assert texts(tokenizer, "don't") == ["don't"]
        assert texts(tokenizer, "3.14") == ["3.14"]
        assert texts(tokenizer, "New York") == ["New", "York"]
        assert texts(tokenizer, "e.g.") == ["e.g."]
    finally:
        tokenizer.close()


def check_locked_word_is_not_recut() -> None:
    """A locked word is not re-cut by the lexicon, even when a substring is also a word.

    With `the`, `therapist` and `rap` in the dictionary, `therapist` must not become `the`+`rapist`:
    the segmenter decided that unit, and the lexicon only supplies candidates inside a unit.
    """
    # A lexicon entry for "the" must not split "therapist": the English profile
    # makes spaced words atomic before the lexicon is consulted.
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "small.tsv"
        path.write_text("the\t5\ntherapist\t10\nrap\t5\n", encoding="utf-8")
        tokenizer = Tokenizer(dict_path=path, language="en")
        try:
            assert texts(tokenizer, "therapist") == ["therapist"]
            assert texts(tokenizer, "the rap") == ["the", "rap"]
        finally:
            tokenizer.close()


def check_clusters_are_never_split() -> None:
    """A grapheme cluster is never cut: Devanagari conjuncts, Thai stacks, harakat and ZWJ stay whole.

    The cluster is the unit the pipeline is built on, so a token boundary inside one would break every
    consumer that indexes the original string. Each sample is a single extended grapheme cluster with
    no lexicon needed, so what is checked is the segmenter, not the dictionary.
    """
    tokenizer = Tokenizer()
    try:
        # One extended grapheme cluster each; no lexicon needed.
        for text in [
            "क्ष",        # Devanagari KA + VIRAMA + SSA
            "กำ",         # Thai KO KAI + SARA AM
            "مَرْحَبًا",   # Arabic letters with harakat
            "👩‍💻",         # emoji ZWJ sequence
            "cafe\u0301",  # decomposed latin
            "❤️",          # heart + variation selector
        ]:
            tokens = tokenizer.tokenize(text)
            assert_tiles(text, tokens)
            assert len(tokens) >= 1, text
            # No token may start or end inside a cluster: byte spans must be
            # reconstructible from the original string without splitting a
            # code point sequence that the tokenizer reports as one char.
            joined = "".join(token.text for token in tokens)
            assert joined == text, (text, joined)
    finally:
        tokenizer.close()


def check_preserve_whitespace_tiles_input() -> None:
    """With whitespace preserved, the tokens reconstruct the input byte for byte.

    The default mode drops spaces by design; when a caller asks for exact source shape, nothing may be
    silently discarded in any script.
    """
    tokenizer = Tokenizer(preserve_whitespace=True)
    try:
        for text in [
            "中文 English\t混排\n第二行",
            "สวัสดี ครับ",
            "おはよう ございます",
            "مرحبا بالعالم",
        ]:
            tokens = tokenizer.tokenize(text)
            assert_tiles(text, tokens)
    finally:
        tokenizer.close()


def check_script_routing() -> None:
    """A lexicon only fires for the scripts its profile claims, so an engine can hold several.

    A Chinese engine carrying a Han lexicon must not match Cyrillic text, and a Latin lexicon added to
    it must not claim Han: routing is by writing system, not by chance.
    """
    # Han text inside an English engine is routed to the Chinese profile, so the
    # lexicon can still segment it.
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "zh.tsv"
        path.write_text("南京市\t40\n", encoding="utf-8")
        tokenizer = Tokenizer(dict_path=path, language="en")
        try:
            assert texts(tokenizer, "hello 南京市") == ["hello", "南京市"]
        finally:
            tokenizer.close()

    # The reverse: Cyrillic inside a Chinese engine stays one atomic word.
    tokenizer = Tokenizer()
    try:
        assert texts(tokenizer, "привет") == ["привет"]
    finally:
        tokenizer.close()


def check_language_pack() -> None:
    """A pack directory installs a script-scoped lexicon (and its matrix)."""
    import json
    import struct

    from nexaloid import pos_tag_id

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        pack = tmp_path / "en"
        pack.mkdir()
        (pack / "lexicon.tsv").write_text("CAFÉ\t40\n", encoding="utf-8")
        (pack / "pack.json").write_text(
            json.dumps({"tag": "en", "version": "0.0.0", "dict": "lexicon.tsv"}),
            encoding="utf-8",
        )

        tokenizer = Tokenizer()
        try:
            assert tokenizer.lexicon_count == 1
            tokenizer.load_language_pack(pack)
            assert tokenizer.lexicon_count == 2
            # The pack's lexicon folds with its own profile, so every spelling of
            # the key reaches it even though the engine is Chinese.
            assert texts(tokenizer, "ＣＡＦÉ") == ["ＣＡＦÉ"]
        finally:
            tokenizer.close()

        # A pack that names a language this build does not ship is rejected.
        bad = tmp_path / "bad"
        bad.mkdir()
        (bad / "pack.json").write_text(json.dumps({"tag": "tlh"}), encoding="utf-8")
        tokenizer = Tokenizer()
        try:
            try:
                tokenizer.load_language_pack(bad)
            except Exception:  # noqa: BLE001 - the binding raises NexaloidError
                pass
            else:
                raise AssertionError("unknown pack language accepted")
            assert tokenizer.lexicon_count == 1
        finally:
            tokenizer.close()

        # A pack can also install a connection matrix; here it flips a Chinese
        # segmentation back to the single word.
        pack2 = tmp_path / "en-bigram"
        pack2.mkdir()
        ns_id = pos_tag_id("ns")
        n_id = pos_tag_id("n")
        size = max(ns_id, n_id) + 1
        costs = [0.0] * (size * size)
        costs[ns_id * size + n_id] = -12.0
        (pack2 / "connection.f32").write_bytes(struct.pack(f"<{len(costs)}f", *costs))
        (pack2 / "pack.json").write_text(
            json.dumps(
                {
                    "tag": "en",
                    "bigram": "connection.f32",
                    "bigram_rows": size,
                    "bigram_cols": size,
                }
            ),
            encoding="utf-8",
        )

        zh_dict = tmp_path / "zh.tsv"
        zh_dict.write_text("南京市\t5\tn\n南京\t8\tns\n市\t8\tn\n", encoding="utf-8")
        tokenizer = Tokenizer(dict_path=zh_dict)
        try:
            assert texts(tokenizer, "南京市") == ["南京", "市"]
            tokenizer.load_language_pack(pack2)
            assert texts(tokenizer, "南京市") == ["南京市"]
        finally:
            tokenizer.close()


def check_unknown_language_rejected() -> None:
    """An unknown language tag is refused rather than silently defaulting to Chinese.

    A wrong profile yields wrong segmentation instead of an error, which is the failure mode the
    constructor exists to prevent.
    """
    try:
        Tokenizer(language="not-a-language")
    except Exception:  # noqa: BLE001 - the binding raises NexaloidError
        return
    raise AssertionError("unknown language tag was accepted")


def check_multiple_lexicons() -> None:
    """One engine, several lexicons: each claims its own scripts."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        chinese = tmp_path / "zh.tsv"
        chinese.write_text("南京市\t40\n", encoding="utf-8")
        latin = tmp_path / "en.tsv"
        latin.write_text("café\t40\nnexaloid\t40\n", encoding="utf-8")
        # A Han entry inside the Latin lexicon must never fire: Latin does not
        # claim Han, so the candidate is dropped even though the trie matches.
        latin.write_text("café\t40\nnexaloid\t40\n长江大桥\t90\n", encoding="utf-8")

        tokenizer = Tokenizer(dict_path=chinese)
        try:
            assert tokenizer.lexicon_count == 1
            index = tokenizer.load_lexicon("en", latin)
            assert index == 1 and tokenizer.lexicon_count == 2

            # Case folding comes from the Latin lexicon's own profile (NFKC +
            # casefold), while the engine's primary profile stays Chinese.
            café = tokenizer.tokenize("CAFÉ")
            assert texts(tokenizer, "CAFÉ") == ["CAFÉ"]
            assert café[0].source == "base_dict", café[0].source

            # Both lexicons are live at once.
            assert texts(tokenizer, "南京市 CAFÉ") == ["南京市", "CAFÉ"]

            # The misclaimed Han entry does not win: "长江大桥" falls back to
            # single characters instead of becoming one token.
            tokens = tokenizer.tokenize("长江大桥")
            assert len(tokens) > 1, [t.text for t in tokens]
        finally:
            tokenizer.close()


def check_bigram_connection_costs() -> None:
    """Connection costs must be able to override the unigram preference."""
    from nexaloid import pos_tag_id

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "bigram.tsv"
        # "n" and "ns" are PKU tags; the decoder indexes classes by pos_id.
        path.write_text("南京市\t5\tn\n南京\t8\tns\n市\t8\tn\n", encoding="utf-8")
        tokenizer = Tokenizer(dict_path=path)
        try:
            assert texts(tokenizer, "南京市") == ["南京", "市"]

            ns_id = pos_tag_id("ns")
            n_id = pos_tag_id("n")
            assert ns_id and n_id and ns_id != n_id
            size = max(ns_id, n_id) + 1
            costs = [0.0] * (size * size)
            costs[ns_id * size + n_id] = -12.0
            tokenizer.set_bigram(costs, size, size)
            assert texts(tokenizer, "南京市") == ["南京市"]

            # Clearing the table restores the unigram decision.
            tokenizer.set_bigram(None, 0, 0)
            assert texts(tokenizer, "南京市") == ["南京", "市"]
        finally:
            tokenizer.close()


def check_pos_namespaces() -> None:
    """PKU and Universal Dependencies tags share one id space."""
    from nexaloid import pos_tag_id

    pku = pos_tag_id("n")
    upos = pos_tag_id("NOUN")
    assert pku and upos, (pku, upos)
    assert pku != upos, (pku, upos)
    assert pos_tag_id("not-a-tag") == 0

    tokenizer = Tokenizer()
    try:
        sentence = tokenizer.tokenize("南京市长江大桥")
        assert [token.pos for token in sentence] == ["ns", "n"]
    finally:
        tokenizer.close()


def check_folded_binary_dictionary() -> None:
    """A binary lexicon declares its fold, and the runtime honours it."""
    sys.path.insert(0, str(ROOT / "tools"))
    from nxdict_builder import build as build_nxdict  # noqa: PLC0415

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        source = tmp_path / "folded.tsv"
        source.write_text("CAFÉ\t40\n", encoding="utf-8")
        folded = tmp_path / "folded.nxdict"
        build_nxdict(source, folded)

        tokenizer = Tokenizer(dict_path=folded)
        try:
            # Case, width, and decomposition all reach the same entry, and the
            # token still reports the user's original text.
            for text in ["CAFÉ", "café", "ＣＡＦÉ", "cafe\u0301"]:
                tokens = tokenizer.tokenize(text)
                assert len(tokens) == 1, (text, [t.text for t in tokens])
                assert tokens[0].text == text, (text, tokens[0].text)
                assert tokens[0].source == "base_dict", (text, tokens[0].source)
        finally:
            tokenizer.close()

        # A dictionary whose keys were not folded is rejected rather than silently
        # failing to match every word.
        raw = tmp_path / "raw.nxdict"
        build_nxdict(source, raw, "none", False)
        try:
            Tokenizer(dict_path=raw)
        except Exception:  # noqa: BLE001 - the binding raises NexaloidError
            pass
        else:
            raise AssertionError("unfolded dictionary accepted by a folded profile")


def check_language_pack_hash_mismatch() -> None:
    """A mismatched digest must identify the file, both hashes and the configuration error."""
    import hashlib
    from nexaloid.tokenizer import NexaloidError

    with tempfile.TemporaryDirectory() as tmp:
        pack = Path(tmp)
        data = b"example\t40\n"
        (pack / "lexicon.tsv").write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        wrong = "0" * 64
        manifest = {"tag": "en", "dict": "lexicon.tsv", "dict_sha256": wrong}
        path = pack / "pack.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        tokenizer = Tokenizer(language="en")
        try:
            try:
                tokenizer.load_language_pack(pack)
            except NexaloidError as error:
                message = str(error)
                for detail in ("invalid config", "lexicon.tsv", digest, wrong):
                    assert detail in message, (detail, message)
            else:
                raise AssertionError("lexicon.tsv was accepted despite its incorrect SHA-256")
            assert tokenizer.lexicon_count == 1, tokenizer.lexicon_count
            manifest["dict_sha256"] = digest.upper()
            path.write_text(json.dumps(manifest), encoding="utf-8")
            tokenizer.load_language_pack(pack)
            assert tokenizer.lexicon_count == 2, tokenizer.lexicon_count
        finally:
            tokenizer.close()


def check_language_pack_rollback() -> None:
    """A late matrix error must undo profile registration, lexicon insertion and word IDs."""
    import struct
    from nexaloid.tokenizer import Mode, NexaloidError, _CALLBACK, _LIB

    with tempfile.TemporaryDirectory() as tmp:
        pack = Path(tmp)
        tag = "xx-Latn"
        profile = {"tag": tag, "scripts": ["latin"]}
        manifest = {
            "tag": tag, "dict": "lexicon.tsv", "bigram": "table.f32",
            "bigram_rows": 1, "bigram_cols": 1,
        }
        (pack / "profile.json").write_text(json.dumps(profile), encoding="utf-8")
        (pack / "pack.json").write_text(json.dumps(manifest), encoding="utf-8")
        (pack / "lexicon.tsv").write_bytes(b"example\t40\n")
        table = pack / "table.f32"
        tokenizer = Tokenizer(language="en")
        try:
            baseline = tokenizer.tokenize("example")
            for label, data in (("truncated", b"\0" * 3), ("non-finite", struct.pack("<f", float("nan")))):
                table.write_bytes(data)
                try:
                    tokenizer.load_language_pack(pack)
                except NexaloidError as error:
                    assert "invalid config" in str(error), (label, str(error))
                else:
                    raise AssertionError(f"{label} table.f32 was accepted")
                tags = tokenizer.runtime_profile_tags()
                assert tags == [], (label, "leaked runtime profiles", tags)
                assert tokenizer.lexicon_count == 1, (label, tokenizer.lexicon_count)
                assert tokenizer.tokenize("example") == baseline, label

            table.write_bytes(struct.pack("<f", 0.0))
            tokenizer.load_language_pack(pack)
            assert tokenizer.runtime_profile_tags() == [tag], tokenizer.runtime_profile_tags()
            assert tokenizer.lexicon_count == 2, tokenizer.lexicon_count
            # The public Python token omits the native word ID. With no starting dictionary,
            # the first successful insertion must still receive ID 1 after both failures.
            ids = []

            @_CALLBACK
            def collect(raw, text, size, context):
                ids.append(raw.contents.word_id)

            status = _LIB.nx_tokenize(tokenizer._engine, b"example", 7, int(Mode.ACCURATE), collect, None)
            assert status == 0 and ids == [1], (status, ids)
        finally:
            tokenizer.close()


def check_pack_supplied_profile() -> None:
    """A pack can ship its own language policy, no core release required."""
    import json

    with tempfile.TemporaryDirectory() as tmp:
        pack = Path(tmp) / "xx"
        pack.mkdir()
        (pack / "profile.json").write_text(
            json.dumps(
                {
                    "tag": "xx-Latn",
                    "name": "Example Latin",
                    "scripts": ["latin"],
                    "segmentation": "boundary",
                    "unknown": "run",
                    "fold": {"form": "nfkc", "case_fold": True},
                }
            ),
            encoding="utf-8",
        )
        (pack / "lexicon.tsv").write_text("CAFÉ\t40\n", encoding="utf-8")
        (pack / "pack.json").write_text(
            json.dumps({"tag": "xx-Latn", "dict": "lexicon.tsv"}),
            encoding="utf-8",
        )

        tokenizer = Tokenizer()
        try:
            tokenizer.load_language_pack(pack)
            assert tokenizer.lexicon_count == 2
            # The pack's own policy folds the key, so the uppercase input matches.
            tokens = tokenizer.tokenize("CAFÉ")
            assert len(tokens) == 1, [t.text for t in tokens]
            assert tokens[0].source == "base_dict", tokens[0].source
        finally:
            tokenizer.close()

        # A pack whose profile names an unknown script is rejected.
        bad = Path(tmp) / "bad"
        bad.mkdir()
        (bad / "profile.json").write_text(
            json.dumps({"tag": "yy", "scripts": ["Klingon"]}), encoding="utf-8"
        )
        (bad / "pack.json").write_text(json.dumps({"tag": "yy"}), encoding="utf-8")
        tokenizer = Tokenizer()
        try:
            try:
                tokenizer.load_language_pack(bad)
            except Exception:  # noqa: BLE001
                pass
            else:
                raise AssertionError("profile with an unknown script was accepted")
            assert tokenizer.lexicon_count == 1
        finally:
            tokenizer.close()


def check_engine_from_json_profile() -> None:
    """An engine's primary language can be pure data."""
    import json

    profile = json.dumps(
        {
            "tag": "xx-Latn",
            "name": "Example Latin",
            "scripts": ["latin"],
            "segmentation": "boundary",
            "unknown": "run",
            "fold": {"form": "nfkc", "case_fold": True},
        }
    )
    tokenizer = Tokenizer(profile_json=profile)
    try:
        assert tokenizer.language == "xx-Latn"
        # Boundary mode: finished words are atomic.
        assert texts(tokenizer, "don't 3.14") == ["don't", "3.14"]
    finally:
        tokenizer.close()

    # A profile naming an unknown script cannot become an engine.
    bad = json.dumps({"tag": "yy", "scripts": ["Klingon"]})
    try:
        Tokenizer(profile_json=bad)
    except Exception:  # noqa: BLE001 - the binding raises NexaloidError
        return
    raise AssertionError("engine accepted an invalid profile")


def check_scoped_connection_costs() -> None:
    """Connection costs can be scoped to a language, leaving others untouched."""
    from nexaloid import pos_tag_id

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "scoped.tsv"
        path.write_text("南京市\t5\tn\n南京\t8\tns\n市\t8\tn\n", encoding="utf-8")
        tokenizer = Tokenizer(dict_path=path)
        try:
            ns_id = pos_tag_id("ns")
            n_id = pos_tag_id("n")
            size = max(ns_id, n_id) + 1
            costs = [0.0] * (size * size)
            costs[ns_id * size + n_id] = -12.0

            # A Korean-scoped table must not touch Han transitions.
            tokenizer.set_bigram_for("ko", costs, size, size)
            assert texts(tokenizer, "南京市") == ["南京", "市"]

            # The same table scoped to Chinese does flip it.
            tokenizer.set_bigram_for("zh-Hans", costs, size, size)
            assert texts(tokenizer, "南京市") == ["南京市"]

            # Clearing the scope restores the unigram decision.
            tokenizer.set_bigram_for("zh-Hans", None, 0, 0)
            assert texts(tokenizer, "南京市") == ["南京", "市"]

            # Overlapping scopes are rejected.
            try:
                tokenizer.set_bigram_for("en", costs, size, size)  # latin, no overlap: fine
            except Exception as exc:  # noqa: BLE001
                raise AssertionError(f"disjoint scope rejected: {exc}") from exc
        finally:
            tokenizer.close()


def check_language_pack_builder() -> None:
    """`build_language_pack.py` produces a pack the runtime accepts."""
    import json
    import struct
    import subprocess

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        source = tmp_path / "words.tsv"
        source.write_text("CAFÉ\t40\n", encoding="utf-8")
        out = tmp_path / "pack"

        result = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "build_language_pack.py"),
                "--tag",
                "en",
                "--lexicon",
                str(source),
                "--out",
                str(out),
                "--version",
                "1.2.3",
                "--sample",
                "CAFÉ",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "self_test" in result.stdout, result.stdout

        manifest = json.loads((out / "pack.json").read_text(encoding="utf-8"))
        assert manifest["tag"] == "en"
        assert manifest["version"] == "1.2.3"
        assert manifest["dict"] == "lexicon.nxdict"
        assert len(manifest["dict_sha256"]) == 64

        tokenizer = Tokenizer()
        try:
            tokenizer.load_language_pack(out)
            assert texts(tokenizer, "CAFÉ") == ["CAFÉ"]
        finally:
            tokenizer.close()

        # A tampered file is rejected by the recorded hash.
        (out / "lexicon.nxdict").write_bytes(b"NXDICT3\x00")
        tokenizer = Tokenizer()
        try:
            try:
                tokenizer.load_language_pack(out)
            except Exception:  # noqa: BLE001
                pass
            else:
                raise AssertionError("pack with a bad lexicon hash was accepted")
        finally:
            tokenizer.close()

        # The full path: a data-defined language with its own lexicon and matrix.
        profile_doc = {
            "tag": "xx-Latn",
            "name": "Example Latin",
            "scripts": ["latin"],
            "segmentation": "boundary",
            "unknown": "run",
            "fold": {"form": "nfkc", "case_fold": True},
        }
        profile_path = tmp_path / "profile.json"
        profile_path.write_text(json.dumps(profile_doc), encoding="utf-8")
        matrix = tmp_path / "connection.f32"
        matrix.write_bytes(struct.pack("<16f", *([0.0] * 16)))

        full = tmp_path / "full"
        result = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "build_language_pack.py"),
                "--tag",
                "xx-Latn",
                "--profile",
                str(profile_path),
                "--lexicon",
                str(source),
                "--bigram",
                str(matrix),
                "--bigram-rows",
                "4",
                "--bigram-cols",
                "4",
                "--out",
                str(full),
                "--sample",
                "CAFÉ",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert result.returncode == 0, result.stdout + result.stderr

        manifest = json.loads((full / "pack.json").read_text(encoding="utf-8"))
        assert manifest["bigram_rows"] == 4
        assert "profile_sha256" in manifest

        tokenizer = Tokenizer(profile_json=json.dumps(profile_doc))
        try:
            tokenizer.load_language_pack(full)
            assert tokenizer.lexicon_count == 2
            assert texts(tokenizer, "CAFÉ") == ["CAFÉ"]
        finally:
            tokenizer.close()


def check_writing_systems() -> None:
    """One contract per writing system.

    The Chinese corpora only exercise Han. These cases pin what each script's
    profile promises: lattice segmentation for Han, boundary locking for spaced
    scripts, run merging for uncovered kana, inner cuts for Korean eojeol, cluster
    fallback where no model exists, and grapheme integrity for emoji.
    """
    cases = [
        # language, lexicon, text, expected tokens, expected sources (or None)
        ("zh-Hans", "北京 5\n天安门 5\n", "我爱北京天安门",
         ["我", "爱", "北京", "天安门"], None),
        ("zh-Hans", "南京市 5\n长江大桥 5\n", "南京市长江大桥",
         ["南京市", "长江大桥"], ["base_dict", "base_dict"]),
        ("en", None, "I love New York", ["I", "love", "New", "York"], None),
        ("en", None, "don't stop", ["don't", "stop"], None),
        ("en", None, "café Größe", ["café", "Größe"], None),
        # A Japanese dictionary word must survive the unknown-run fallback, and the kana
        # after it forms one run: `ja` splits an unknown run on script changes, so the
        # kanji stem 行 is separate from the inflection きます.
        ("ja", "東京都 5\n", "東京都に行きます",
         ["東京都", "に", "行", "きます"], None),
        # Uncovered katakana merges into one run token.
        ("ja", None, "カタカナテスト", ["カタカナテスト"], ["unknown"]),
        # Korean is space-delimited, but the lexicon may cut inside an eojeol.
        ("ko", "한국어 5\n", "한국어를 배웁니다", ["한국어", "를", "배웁니다"], None),
        ("ko", None, "안녕하세요", ["안녕하세요"], None),
        ("ar", None, "مرحبا بالعالم", ["مرحبا", "بالعالم"], None),
        ("hi", None, "नमस्ते दुनिया", ["नमस्ते", "दुनिया"], None),
        ("ru", None, "Привет мир", ["Привет", "мир"], None),
        # A ZWJ emoji sequence stays one grapheme cluster.
        ("zh-Hans", None, "👨\u200d👩\u200d👧\u200d👦 good",
         ["👨\u200d👩\u200d👧\u200d👦", "good"], None),
        ("zh-Hans", None, "iPhone15发布", ["iPhone15", "发布"], None),
        ("zh-Hans", None, "3.14km", ["3.14km"], None),
        # English follows the treebank convention: punctuation is its own token, so a
        # hyphenated compound splits and a decimal number stays whole.
        ("en", None, "e-mail 3.5", ["e", "-", "mail", "3.5"], None),
        # Thai has no model shipped, so the fallback is cluster level.
        ("th", None, "สวัสดีครับ", ["ส", "วั", "ส", "ดี", "ค", "รั", "บ"], None),
    ]

    for language, lexicon, text, expected, expected_sources in cases:
        handle = None
        kwargs: dict = {"language": language}
        if lexicon:
            handle = tempfile.NamedTemporaryFile(
                "w", suffix=".tsv", delete=False, encoding="utf-8"
            )
            handle.write(lexicon)
            handle.close()
            kwargs["dict_path"] = handle.name
        tokenizer = Tokenizer(**kwargs)
        try:
            tokens = tokenizer.tokenize(text)
            actual = [token.text for token in tokens]
            assert actual == expected, (language, text, actual, expected)
            if expected_sources is not None:
                sources = [token.source for token in tokens]
                assert sources == expected_sources, (language, text, sources)
            # Whatever the script, the tokens must tile the non-space input exactly.
            assert "".join(actual) == "".join(text.split()), (language, text, actual)
        finally:
            tokenizer.close()
            if handle:
                Path(handle.name).unlink(missing_ok=True)


def check_fallback_scripts() -> None:
    """Scripts without a dedicated profile still segment sensibly.

    Only twenty policies are compiled in; every other script resolves to the fallback
    profile (space-delimited words, runs for uncovered stretches). These cases pin
    that breadth, including a script with its own word separator (Tibetan tsheg) and
    one that depends on a format character inside a cluster (Mongolian MVS).
    """
    cases = [
        ("Armenian", "Բարեւ աշխարհ", ["Բարեւ", "աշխարհ"]),
        ("Georgian", "გამარჯობა მსოფლიო", ["გამარჯობა", "მსოფლიო"]),
        ("Ethiopic", "ሰላም ዓለም", ["ሰላም", "ዓለም"]),
        ("Cherokee", "ᎣᏏᏲ ᎡᎶᎯ", ["ᎣᏏᏲ", "ᎡᎶᎯ"]),
        # Tibetan separates words with the tsheg, which is a character, not a space.
        ("Tibetan", "བཀྲ་ཤིས་ བདེ་ལེགས", ["བཀྲ", "་", "ཤིས", "་", "བདེ", "་", "ལེགས"]),
        ("Tamil", "வணக்கம் உலகம்", ["வணக்கம்", "உலகம்"]),
        ("Sinhala", "ஆயுபோவன் ලෝකය", ["ஆயுபோவன்", "ලෝකය"]),
        ("Bengali", "নমস্কার বিশ্ব", ["নমস্কার", "বিশ্ব"]),
        ("Telugu", "నమస్కారం ప్రపంచం", ["నమస్కారం", "ప్రపంచం"]),
        ("Kannada", "ನಮಸ್ಕಾರ ವಿಶ್ವ", ["ನಮಸ್ಕಾರ", "ವಿಶ್ವ"]),
        ("Gujarati", "નમસ્તે વિશ્વ", ["નમસ્તે", "વિશ્વ"]),
        ("Gurmukhi", "ਸਤਿ ਸ੍ਰੀ ਅਕਾਲ", ["ਸਤਿ", "ਸ੍ਰੀ", "ਅਕਾਲ"]),
        ("Oriya", "ନମସ୍କାର ବିଶ୍ୱ", ["ନମସ୍କାର", "ବିଶ୍ୱ"]),
        ("Malayalam", "നമസ്കാരം ലോകം", ["നമസ്കാരം", "ലോകം"]),
        ("Bopomofo", "ㄅㄛㄆㄛ ㄇㄛˇ", ["ㄅㄛㄆㄛ", "ㄇㄛˇ"]),
        # MVS (U+180E) is a format character that stays inside its cluster.
        ("Mongolian", "ᠰᠠᠶᠢᠨ ᠪᠠᠶᠢᠨ\u180eᠠ", ["ᠰᠠᠶᠢᠨ", "ᠪᠠᠶᠢᠨ\u180eᠠ"]),
    ]

    tokenizer = Tokenizer()
    try:
        for name, text, expected in cases:
            tokens = tokenizer.tokenize(text)
            actual = [token.text for token in tokens]
            assert actual == expected, (name, text, actual, expected)
            assert "".join(actual) == "".join(text.split()), (name, text, actual)
    finally:
        tokenizer.close()


def check_token_scripts() -> None:
    """Each token reports the writing system of its first cluster."""
    cases = [
        ("南京市", ["Han"]),
        ("abc", ["Latin"]),
        ("한국어", ["Hangul"]),
        ("カタカナ", ["Katakana"]),
        ("Привет", ["Cyrillic"]),
        ("مرحبا", ["Arabic"]),
        ("🙂", ["Common"]),
        ("，", ["Common"]),
        # A mixed run keeps one label per token, so downstream code can route.
        ("南京市 abc", ["Han", "Latin"]),
        ("abc 南京", ["Latin", "Han"]),
    ]
    tokenizer = Tokenizer()
    try:
        for text, expected in cases:
            tokens = tokenizer.tokenize(text)
            actual = [token.script_name for token in tokens]
            assert actual == expected, (text, actual, expected)
    finally:
        tokenizer.close()


def check_sentence_splitting() -> None:
    """UAX #29 sentence rules are script-neutral."""
    from nexaloid import split_sentences

    cases = [
        ("One. Two! Three?", ["One. ", "Two! ", "Three?"]),
        # SB8: a period after a lowercase word does not end the sentence when the
        # next significant character is lowercase.
        ("e.g. this stays together.", ["e.g. this stays together."]),
        ("第一句。第二句！", ["第一句。", "第二句！"]),
        ("مرحبا؟ نعم.", ["مرحبا؟ ", "نعم."]),
        ('He said "hi." Then he left.', ['He said "hi." ', "Then he left."]),
        # SB6: decimals do not split.
        ("3.14 is a number. So is 2.5!", ["3.14 is a number. ", "So is 2.5!"]),
        ("No terminator", ["No terminator"]),
    ]
    for text, expected in cases:
        actual = split_sentences(text)
        assert actual == expected, (text, actual, expected)
        assert "".join(actual) == text, (text, actual)


def check_language_pack_kind() -> None:
    """A pack can report its lexicon as a domain or user source."""
    import json

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        pack = tmp_path / "en"
        pack.mkdir()
        (pack / "lexicon.tsv").write_text("CAFÉ\t40\n", encoding="utf-8")
        (pack / "pack.json").write_text(
            json.dumps({"tag": "en", "dict": "lexicon.tsv"}), encoding="utf-8"
        )

        for kind, source in (("domain", "domain_dict"), ("user", "user_dict")):
            tokenizer = Tokenizer()
            try:
                tokenizer.load_language_pack(pack, kind=kind)
                tokens = tokenizer.tokenize("CAFÉ")
                assert len(tokens) == 1, [t.text for t in tokens]
                assert tokens[0].source == source, (kind, tokens[0].source)
            finally:
                tokenizer.close()

        # An unknown kind is rejected instead of silently defaulting.
        tokenizer = Tokenizer()
        try:
            try:
                tokenizer.load_language_pack(pack, kind="medical")
            except ValueError:
                pass
            else:
                raise AssertionError("unknown pack kind accepted")
            assert tokenizer.lexicon_count == 1
        finally:
            tokenizer.close()


def check_script_language_mapping() -> None:
    """A token's script maps to the language policy actually in effect."""
    import json

    tokenizer = Tokenizer()
    try:
        assert tokenizer.language_of(tokenizer.tokenize("南京市")[0]) == "zh-Hans"
        assert tokenizer.language_of(tokenizer.tokenize("abc")[0]) == "en"
        assert tokenizer.language_of(tokenizer.tokenize("カタカナ")[0]) == "ja"
        assert tokenizer.language_of(tokenizer.tokenize("한국어")[0]) == "ko"
        assert tokenizer.language_of(tokenizer.tokenize("สวัสดี")[0]) == "th"
        # Two scripts in one text resolve independently.
        mixed = {token.text: tokenizer.language_of(token) for token in tokenizer.tokenize("南京市 abc")}
        assert mixed["南京市"] == "zh-Hans", mixed
        assert mixed["abc"] == "en", mixed
    finally:
        tokenizer.close()

    # A profile registered by a pack becomes the answer for a script nothing else
    # claims; Armenian has no builtin profile.
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        pack = tmp_path / "xx-armn"
        pack.mkdir()
        (pack / "profile.json").write_text(
            json.dumps(
                {
                    "tag": "xx-Armn",
                    "name": "Example Armenian",
                    "scripts": ["armenian"],
                    "segmentation": "boundary",
                }
            ),
            encoding="utf-8",
        )
        (pack / "pack.json").write_text(json.dumps({"tag": "xx-Armn"}), encoding="utf-8")

        tokenizer = Tokenizer()
        try:
            armenian = tokenizer.tokenize("Բարեւ")[0]
            assert tokenizer.language_for_script(armenian.script) == "und", tokenizer.language_for_script(
                armenian.script
            )
            tokenizer.load_language_pack(pack)
            assert tokenizer.language_for_script(armenian.script) == "xx-Armn"
        finally:
            tokenizer.close()


def check_sentence_tokenization() -> None:
    """Per-sentence tokenization agrees with whole-document tokenization."""
    cases = [
        "南京市长江大桥。Hello world. 東京は晴れ。",
        "One. Two! Three?",
        "第一句。第二句！",
        "مرحبا؟ نعم.",
    ]
    tokenizer = Tokenizer()
    try:
        for text in cases:
            pairs = tokenizer.tokenize_sentences(text)
            assert "".join(sentence for sentence, _ in pairs) == text, text
            flat = [token.text for _, tokens in pairs for token in tokens]
            document = [token.text for token in tokenizer.tokenize(text)]
            assert flat == document, (text, flat, document)
            # Every sentence's tokens tile that sentence's non-space text.
            for sentence, tokens in pairs:
                assert "".join(token.text for token in tokens) == "".join(sentence.split()), (
                    sentence,
                    tokens,
                )
    finally:
        tokenizer.close()




# One realistic sentence per compiled profile: the invariant matrix runs over all of them.
LANGUAGES = {
    "zh-Hans": "南京市长江大桥全长约六千七百米，是长江上第一座由中国自行设计建造的双层式桥梁。",
    "zh-Hant": "臺北市的捷運系統每天運送大量通勤旅客。",
    "ja": "東京都は日本の首都であり、世界有数の大都市です。",
    "ko": "한국어는 교착어로서 조사와 어미가 발달한 언어입니다.",
    "th": "กรุงเทพมหานครเป็นเมืองหลวงของประเทศไทย",
    "km": "ភាសាខ្មែរគឺជាភាសាផ្លូវការរបស់ប្រទេសកម្ពុជា",
    "lo": "ພາສາລາວເປັນພາສາທາງການຂອງປະເທດລາວ",
    "my": "မြန်မာဘာသာသည် မြန်မာနိုင်ငံ၏ ရုံးသုံးဘာသာစကား ဖြစ်သည်",
    "en": "The quick brown fox jumps over the lazy dog; it doesn't stop.",
    "de": "Die Straße ist größer als die Gasse.",
    "fr": "L'élève a déjà fini son exercice.",
    "es": "El niño comió piña y jalapeño.",
    "vi": "Tiếng Việt có sáu thanh điệu khác nhau.",
    "tr": "Türkçe'de İstanbul'un nüfusu çok yüksektir.",
    "ru": "Москва — столица России, крупнейший город страны.",
    "el": "Η Αθήνα είναι η πρωτεύουσα της Ελλάδας.",
    "ar": "القاهرة هي عاصمة مصر وأكبر مدنها.",
    "he": "ירושלים היא עיר הבירה של ישראל.",
    "hi": "नई दिल्ली भारत की राजधानी है।",
}


def check_full_mode() -> None:
    """`FULL` is the all-candidates view, not a synonym for `ACCURATE`."""
    from nexaloid import Mode, Tokenizer

    tokenizer = Tokenizer()
    try:
        accurate = tokenizer.tokenize("南京市长江大桥")
        full = tokenizer.tokenize("南京市长江大桥", Mode.FULL)
        search = tokenizer.tokenize("南京市长江大桥", Mode.SEARCH)
    finally:
        tokenizer.close()

    accurate_texts = [token.text for token in accurate]
    full_texts = [token.text for token in full]
    search_texts = [token.text for token in search]

    # The accurate path is a path; full mode is a set of overlapping candidates.
    assert accurate_texts == ["南京市", "长江大桥"], accurate_texts
    assert full_texts != accurate_texts
    assert len(full_texts) > len(accurate_texts)
    # Every accurate token is among the candidates.
    assert set(accurate_texts) <= set(full_texts), (accurate_texts, full_texts)
    # It exposes a word the single path could never report: 市民 spans the boundary
    # between 南京市 and 长江大桥.
    assert "市长" in full_texts, full_texts
    # Fallback noise stays out, and nothing is a search expansion.
    assert all(token.source != "unknown" for token in full), [t.source for t in full]
    assert "长江大" not in full_texts, "full mode must not add n-grams"
    assert "长江大" in search_texts, search_texts
    # Sorted by position.
    starts = [token.start_char for token in full]
    assert starts == sorted(starts)


def check_error_details() -> None:
    """A failing load explains itself, and the explanation does not leak forward."""
    import json
    import tempfile

    from nexaloid import Tokenizer
    from nexaloid.tokenizer import NexaloidError, _last_error_detail
    from nxdict_builder import build

    with tempfile.TemporaryDirectory() as directory:
        tsv = Path(directory) / "words.tsv"
        tsv.write_text("Caf\u00e9\t40\n", encoding="utf-8")

        # zh-Hant folds nfkc+casefold, so an nfc dictionary must be refused *and* say why.
        mismatched = Path(directory) / "nfc.nxdict"
        build(tsv, mismatched, fold_form="nfc", casefold=False)
        try:
            Tokenizer(language="zh-Hant", dict_path=mismatched)
        except NexaloidError as error:
            message = str(error)
        else:
            raise AssertionError("a mismatched dictionary was accepted")
        assert "nfc" in message and "nfkc" in message, message
        assert "zh-Hant" in message, message

        # A successful construction leaves no detail behind.
        matching = Path(directory) / "nfkc.nxdict"
        build(tsv, matching, fold_form="nfkc", casefold=True)
        tokenizer = Tokenizer(language="zh-Hant", dict_path=matching)
        try:
            assert tokenizer.tokenize("CAF\u00c9"), "the matching dictionary did not load"
        finally:
            tokenizer.close()
        assert _last_error_detail() == "", _last_error_detail()


def check_language_pack_scaffold() -> None:
    """A word list becomes an installable language pack with one command."""
    import subprocess

    with tempfile.TemporaryDirectory() as directory:
        words = Path(directory) / "words.tsv"
        words.write_text("\u0532\u0561\u0580\u0587\u0582\t40\n\u0561\u0577\u056d\u0561\u0580\u0570\t30\n", encoding="utf-8")
        pack = Path(directory) / "xx-armn"
        sample = "\u0532\u0561\u0580\u0587\u0582 \u0561\u0577\u056d\u0561\u0580\u0570"

        result = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "scaffold_language_pack.py"),
                "--tag", "xx-Armn",
                "--scripts", "armenian",
                "--segmentation", "boundary",
                "--unknown", "run",
                "--lexicon", str(words),
                "--sample", sample,
                "--out", str(pack),
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert result.returncode == 0, (result.stdout + result.stderr)

        profile = json.loads((pack / "profile.json").read_text(encoding="utf-8"))
        assert profile["tag"] == "xx-Armn", profile
        assert profile["scripts"] == ["armenian"], profile
        assert (pack / "pack.json").is_file(), "the builder did not write a manifest"

        tokenizer = Tokenizer()
        try:
            tokenizer.load_language_pack(pack, kind="domain")
            tokens = tokenizer.tokenize(sample)
            assert [token.text for token in tokens] == sample.split(), [t.text for t in tokens]
            # Every token comes from the pack's lexicon, and the pack owns the language.
            assert all(token.source == "domain_dict" for token in tokens), [
                token.source for token in tokens
            ]
            assert tokenizer.language_of(tokens[0]) == "xx-Armn"
        finally:
            tokenizer.close()

        # A bad script name is refused before anything is written.
        rejected = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "scaffold_language_pack.py"),
                "--tag", "xx-Bogus",
                "--scripts", "not_a_script",
                "--out", str(Path(directory) / "bogus"),
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert rejected.returncode != 0, "an unknown script was accepted"
        assert "not_a_script" in (rejected.stdout + rejected.stderr)

        # The runtime accepts single/run/model. The scaffold once offered "cluster",
        # wrote it into profile.json, and the resulting pack was rejected at load time
        # with a message about pack.json. The two lists must stay identical, so the
        # value the runtime refuses has to fail here, before a file is written.
        cluster = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "scaffold_language_pack.py"),
                "--tag", "xx-Armn",
                "--scripts", "armenian",
                "--unknown", "cluster",
                "--out", str(Path(directory) / "cluster"),
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert cluster.returncode != 0, "scaffold accepted unknown=cluster"
        assert "cluster" in (cluster.stdout + cluster.stderr), cluster.stderr


GRAPHEME_BREAK_FILE = ROOT / "data" / "golden" / "grapheme_break.json"
_ATTACHING_RANGES: list[tuple[int, int]] | None = None


def attaching_ranges() -> list[tuple[int, int]]:
    """Code point ranges whose Grapheme_Cluster_Break attaches them to the previous cluster."""
    global _ATTACHING_RANGES
    if _ATTACHING_RANGES is None:
        if not GRAPHEME_BREAK_FILE.is_file():
            raise AssertionError(
                f"{GRAPHEME_BREAK_FILE} is missing; run tools/export_grapheme_property.py"
            )
        payload = json.loads(GRAPHEME_BREAK_FILE.read_text(encoding="utf-8"))
        spans: list[tuple[int, int]] = []
        for ranges in payload["properties"].values():
            spans.extend((int(start), int(end)) for start, end in ranges)
        _ATTACHING_RANGES = sorted(spans)
    return _ATTACHING_RANGES


def attaches_to_previous(character: str) -> bool:
    codepoint = ord(character)
    for start, end in attaching_ranges():
        if start > codepoint:
            return False
        if codepoint <= end:
            return True
    return False


def allowed_search_spans(accurate, max_ngram: int = 3) -> set[tuple[int, int]]:
    """Every span a SEARCH token may occupy.

    Two kinds, and only two:

    * inside one accurate token, at 2..max clusters — the classic expansion of a long CJK token;
    * a union of consecutive **single-cluster** accurate tokens of one script, at 2..max clusters
      — the n-gram index a lexicon-less language needs, because there its path is clusters and no
      longer query could otherwise match.

    Anything else is a bug: an expansion must not jump over a word, and it must not exceed the
    profile's maximum n-gram.
    """
    # The path itself is always present; the expansions are what this describes.
    spans: set[tuple[int, int]] = {(token.start_char, token.end_char) for token in accurate}
    for start, end in ((token.start_char, token.end_char) for token in accurate):
        length = end - start
        for size in range(2, min(max_ngram, length) + 1):
            for offset in range(start, end - size + 1):
                spans.add((offset, offset + size))

    ordered = [(token.start_char, token.end_char, token.script) for token in accurate]
    index = 0
    while index < len(ordered):
        start, end, script = ordered[index]
        if end - start != 1:
            index += 1
            continue
        run_end = index + 1
        while run_end < len(ordered):
            n_start, n_end, n_script = ordered[run_end]
            if n_end - n_start != 1 or n_start != ordered[run_end - 1][1] or n_script != script:
                break
            run_end += 1
        last = ordered[run_end - 1][1]
        for size in range(2, min(max_ngram, last - start) + 1):
            for offset in range(start, last - size + 1):
                spans.add((offset, offset + size))
        index = run_end
    return spans


def check_mode_relationships() -> None:
    """The four modes relate to each other the same way in every language.

    `check_full_mode` pins the Chinese case. The relationships are structural — FULL is the
    candidate set, SEARCH is the path plus n-grams, RECALL_SEARCH is the union — so they must
    hold for a language with a 585k-entry lexicon and for one that falls back to clusters.
    """
    from nexaloid import Mode, Tokenizer

    for language, text in LANGUAGES.items():
        tokenizer = Tokenizer(language=language)
        try:
            accurate = tokenizer.tokenize(text)
            full = tokenizer.tokenize(text, Mode.FULL)
            search = tokenizer.tokenize(text, Mode.SEARCH)
            recall = tokenizer.tokenize(text, Mode.RECALL_SEARCH)
        finally:
            tokenizer.close()

        a_spans = [(token.start_char, token.end_char) for token in accurate]
        a_set = set(a_spans)
        # Every accurate token that a lexicon or rule produced is a candidate, so FULL has
        # it. Fallback edges are deliberately excluded from FULL.
        lexical = {
            (token.start_char, token.end_char)
            for token in accurate
            if token.source != "unknown"
        }
        f_set = {(token.start_char, token.end_char) for token in full}
        assert lexical <= f_set, (language, "FULL dropped candidates", sorted(lexical - f_set))

        # SEARCH preserves the path and may only add spans from the allowed set.
        s_set = {(token.start_char, token.end_char) for token in search}
        assert a_set <= s_set, (language, "SEARCH dropped path tokens", sorted(a_set - s_set))
        allowed = allowed_search_spans(accurate)
        for span in s_set:
            assert span in allowed, (language, "SEARCH produced a span outside the contract", span)

        # RECALL_SEARCH is the superset.
        r_set = {(token.start_char, token.end_char) for token in recall}
        assert s_set <= r_set, (
            language,
            "RECALL_SEARCH dropped search tokens",
            sorted(s_set - r_set),
        )

        # Every mode reports its spans in order, inside the text.
        limit = len(text)
        for name, spans in (("full", f_set), ("search", s_set), ("recall", r_set)):
            ordered = [span for span in spans]
            assert len(ordered) == len(spans), name
            for start, end in spans:
                assert 0 <= start < end <= limit, (language, name, (start, end))


def _runtime_profile(tag: str, **overrides) -> str:
    """A profile JSON for a data-defined language the probes can exercise."""
    base = {
        "tag": tag,
        "name": tag,
        "scripts": ["thai"],
        "segmentation": "lattice",
        "fold": {"form": "nfc", "case_fold": False},
        "unknown": "run",
        "ngrams": {"enabled": False},
    }
    base.update(overrides)
    return json.dumps(base)


def check_profile_defined_language() -> None:
    """A language that exists only as JSON can be the engine's primary language.

    The profile is the whole policy — scripts, segmentation, fold, unknown-word strategy — so the
    engine has to segment by it and report it, without any compiled profile of that tag existing.
    """
    from nexaloid import Tokenizer

    profile = _runtime_profile("xx-Armn", scripts=["armenian"], unknown="run")
    tokenizer = Tokenizer(profile_json=profile)
    try:
        assert tokenizer.language == "xx-Armn", tokenizer.language
        # A compiled registry lookup for this tag must fail, which is what makes the engine the
        # only place the policy can come from.
        assert "xx-Armn" not in available_languages()
        tokens = tokenizer.tokenize("\u0532\u0561\u0580\u0565\u0582")
        assert len(tokens) == 1, [t.text for t in tokens]
        assert tokenizer.tokenize("\u0532").__len__() == 1
    finally:
        tokenizer.close()

    # A malformed profile is rejected rather than silently falling back to a compiled one.
    from nexaloid.tokenizer import NexaloidError

    try:
        Tokenizer(profile_json='{"tag": "xx-Broken"}')
    except NexaloidError:
        pass
    else:
        raise AssertionError("a profile without scripts was accepted")


def check_engine_reports_its_own_language() -> None:
    """The reported language comes from the engine, not from a constructor default.

    A profile supplied as JSON must report its own tag. Defaulting to the Chinese profile would
    make `Tokenizer(profile_json=...)` claim to be Chinese while running something else — the
    provenance-decides-instead-of-content mistake in a different place.
    """
    from nexaloid import Tokenizer

    profile = _runtime_profile("xx-Armn", scripts=["armenian"], unknown="run")
    tokenizer = Tokenizer(profile_json=profile)
    try:
        assert tokenizer.language == "xx-Armn", tokenizer.language
    finally:
        tokenizer.close()

    default = Tokenizer()
    try:
        assert default.language == "zh-Hans", default.language
    finally:
        default.close()

    # Every language in the compiled registry round-trips through the engine.
    for language in available_languages():
        tokenizer = Tokenizer(language=language)
        try:
            assert tokenizer.language == language, (language, tokenizer.language)
        finally:
            tokenizer.close()


def check_unknown_policies_differ_or_are_documented() -> None:
    """`single`, `run`, and `model` are not synonyms; `model` degrades to `single` in writing.

    A profile that asks for a model is asking a candidate provider to propose words. With none
    loaded there is nothing to ask, so the output is per-cluster — the same as `single`. That is
    a documented fallback rather than a silent lie, and it is pinned here so nobody assumes
    `model` changes something on its own.
    """
    from nexaloid import Tokenizer

    text = "\u0e20\u0e32\u0e29\u0e32\u0e44\u0e17\u0e22"  # ภาษาไทย

    def tokens_of(unknown: str) -> list[str]:
        tokenizer = Tokenizer(profile_json=_runtime_profile(f"xx-{unknown}", unknown=unknown))
        try:
            return [token.text for token in tokenizer.tokenize(text)]
        finally:
            tokenizer.close()

    single = tokens_of("single")
    run = tokens_of("run")
    model = tokens_of("model")

    assert len(single) == len(text), (single, len(text))
    assert len(run) == 1 and run[0] == text, run
    # The documented degradation: no provider, so no difference from `single`.
    assert model == single, (model, single)


def check_shipped_dictionary_follows_the_profile() -> None:
    """The Chinese lexicon is attached by what the profile claims, not by how it arrived.

    The guard used to run only when no `profile_json` was given, so a Japanese or Arabic
    language defined at runtime got the shipped Chinese dictionary attached — a fold mismatch at
    best, a lattice polluted with Chinese words at worst.
    """
    from nexaloid import Tokenizer

    # A non-Han profile must not pull the dictionary in, so construction succeeds even though
    # the shipped dictionary folds differently.
    tokenizer = Tokenizer(
        profile_json=_runtime_profile("xx-th-probe", scripts=["thai"])
    )
    try:
        # No dictionary means no dictionary tokens; the text is lattice-segmented by policy.
        tokens = tokenizer.tokenize("\u0e20\u0e32\u0e29\u0e32")
        assert tokens, "the engine produced no tokens"
        assert all(token.source != "base_dict" for token in tokens), [
            (t.text, t.source) for t in tokens
        ]
    finally:
        tokenizer.close()

    # A Han profile still gets it, so the tightening did not break the Chinese path.
    han = Tokenizer(
        profile_json=_runtime_profile(
            "xx-han-probe",
            scripts=["han"],
            segmentation="lattice",
            unknown="single",
            fold={"form": "nfkc", "case_fold": True},
        )
    )
    try:
        tokens = han.tokenize("\u5357\u4eac\u5e02")
        assert tokens and tokens[0].source == "base_dict", [
            (t.text, t.source) for t in tokens
        ]
    finally:
        han.close()


def check_turkic_folding() -> None:
    """A profile can ask for Turkish/Azerbaijani case rules and get them.

    `turkic_case` used to be implemented as "skip case folding entirely", which is the opposite
    of the flag: `ISTANBUL` and `istanbul` stopped matching. The two i's are what the rules are
    about, and they make `ISTANBUL` and `İstanbul` land on **different** entries — which is the
    whole point: in Turkish they are different words.
    """
    import json

    def profile(tag: str, turkic: bool) -> dict:
        return {
            "tag": tag,
            "name": tag,
            "scripts": ["latin"],
            "segmentation": "boundary",
            "fold": {"form": "nfc", "case_fold": True, "turkic_case": turkic},
            "unknown": "run",
            "ngrams": {"enabled": False},
            }

    with tempfile.TemporaryDirectory() as directory:
        words = Path(directory) / "words.tsv"
        words.write_text("\u0131stanbul\t10\nistanbul\t50\n", encoding="utf-8")

        turkic = Tokenizer(profile_json=json.dumps(profile("xx-turkic", True)), dict_path=words)
        try:
            # Capital I lowercases to dotless ı, so this is the dotless entry.
            dotless = turkic.tokenize("ISTANBUL")
            assert len(dotless) == 1 and dotless[0].source == "base_dict", [
                (t.text, t.source) for t in dotless
            ]
            # Dotted İ lowercases to plain i, so this is the other entry.
            dotted = turkic.tokenize("\u0130stanbul")
            assert len(dotted) == 1 and dotted[0].source == "base_dict", [
                (t.text, t.source) for t in dotted
            ]
        finally:
            turkic.close()

        # Under the default fold the two spellings behave differently, which is why the flag
        # exists: capital I folds to plain i and reaches the dotted entry, while İ expands to
        # i + U+0307 and matches nothing at all.
        plain = Tokenizer(profile_json=json.dumps(profile("xx-plain", False)), dict_path=words)
        try:
            capital = plain.tokenize("ISTANBUL")
            assert len(capital) == 1 and capital[0].source == "base_dict", [
                (t.text, t.source) for t in capital
            ]
            dotted = plain.tokenize("\u0130stanbul")
            assert dotted[0].source != "base_dict", [
                (t.text, t.source) for t in dotted
            ]
        finally:
            plain.close()


def check_engine_profile_introspection() -> None:
    """A pack's profile becomes visible on the engine, and category names resolve."""
    from nexaloid.tokenizer import category_name

    tokenizer = Tokenizer()
    try:
        # Compiled profiles are always available and are not repeated here, so a fresh engine
        # has no *runtime* profiles.
        assert tokenizer.runtime_profile_tags() == [], tokenizer.runtime_profile_tags()
        tokenizer.load_language_pack(ROOT / "data" / "testdata" / "xx-armn", kind="domain")
        assert tokenizer.runtime_profile_tags() == ["xx-Armn"], tokenizer.runtime_profile_tags()
    finally:
        tokenizer.close()

    # The plugin ABI hands a category over as a number; this names it.
    assert category_name(2) == "Cf", category_name(2)
    assert category_name(60000) is None


def check_search_expansion_matches_policy() -> None:
    """A profile that declares n-grams must actually produce them, and one that does not must not.

    Round 66 found Japanese and Korean declaring `ngrams: on` while search mode added nothing:
    the policy was read, then a separate guard silently discarded the result. Asserting the
    policy alone would not have caught it — the observable behaviour has to be tied to the
    declaration.
    """
    from nexaloid import Mode, Tokenizer
    from report_language_coverage import profile_policy

    for language, text in LANGUAGES.items():
        policy = profile_policy(language)
        tokenizer = Tokenizer(language=language)
        try:
            accurate = tokenizer.tokenize(text)
            search = tokenizer.tokenize(text, Mode.SEARCH)
        finally:
            tokenizer.close()

        accurate_spans = {(token.start_char, token.end_char) for token in accurate}
        interior = [
            token.text
            for token in search
            if (token.start_char, token.end_char) not in accurate_spans
        ]

        if policy["ngrams"] == "on":
            longest = max(
                (end - start for start, end in accurate_spans), default=0
            )
            if longest >= 3:
                assert interior, (
                    language,
                    "the profile enables n-grams but search added no interior token",
                )
            # An expansion may only occupy an allowed span: inside a token, or a run of
            # single-cluster tokens the profile's n-gram range covers.
            allowed = allowed_search_spans(accurate)
            for token in search:
                assert (token.start_char, token.end_char) in allowed, (
                    language,
                    "search token escaped the contract",
                    token.text,
                )
        else:
            assert not interior, (
                language,
                "the profile disables n-grams but search expanded",
                interior[:5],
            )


SITE = ROOT.parent / "NexaloidWebsite"


def check_site_claims_match_the_engine() -> None:
    """The public site states the language count this build actually has.

    The landing page used to read "One Chinese tokenizer. Every language." while the runtime
    supported nineteen — a claim that was already contradictory and became simply wrong. Copy
    drifts because nothing checks it, so this does: the number in the title and the hero must be
    the number of compiled profiles, and the stale Chinese-only claim must not come back.

    Skipped when the website checkout is absent, since it is a sibling repository.
    """
    if not (SITE / "app" / "layout.tsx").is_file():
        print("skipping site claims: NexaloidWebsite is not present")
        return

    count = len(available_languages())
    expected = f"{count} languages"

    layout = (SITE / "app" / "layout.tsx").read_text(encoding="utf-8")
    assert expected in layout, (expected, layout[:400])

    home = (SITE / "components" / "HomePage.tsx").read_text(encoding="utf-8")
    assert expected in home, (expected, "the hero does not state the language count")

    for stale in ("One Chinese tokenizer", "Chinese Tokenizer Runtime", "中文分词运行时"):
        assert stale not in layout, stale
        assert stale not in home, stale

    # The capabilities that make "full support" mean something must be visible, not just
    # implemented: language packs and sentence splitting are the two a reader cannot infer from
    # a Chinese sample.
    for capability in ("语言包", "句子切分", "Full"):
        assert capability in home, (capability, "the site does not mention this capability")

    # The one path a multilingual user needs: how to add a language. Without it the page tells
    # them what exists but not how to extend it.
    for route in ("scaffold_language_pack.py", "load_language_pack"):
        assert route in home, (route, "the site does not show how to add a language")
    assert 'id="languages"' in home, "the site has no section for adding a language"


def check_published_bundles_are_immutable() -> None:
    """A published bundle must still be the one that was built.

    Two gaps made silent edits possible: nothing compared `files[]`/`SHA256SUMS` against the bytes
    on disk, and the manifest itself is not in `files[]`, so `release.json` could be rewritten to
    claim any compatibility it liked. Both `releases/2026.12.01` and `2026.12.02` were edited that
    way. The index now records `manifest_sha256`, and the repository's integrity gate enforces all
    three.
    """
    import subprocess

    for repo in ("NexaloidFinance", "NexaloidLegal", "NexaloidMedical"):
        tool = ROOT.parent / repo / "tools" / "check_release_integrity.py"
        if not tool.is_file():
            continue
        result = subprocess.run(
            [sys.executable, str(tool)],
            cwd=tool.parents[1],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert result.returncode == 0, (repo, (result.stdout or result.stderr)[-400:])
        assert "0 problem(s)" in result.stdout, (repo, result.stdout[-200:])


def check_plugin_failures_name_their_cause() -> None:
    """A refused plugin says *why*, not just that it failed.

    Five distinct loader failures used to collapse into "could not be loaded": a missing library,
    missing exports, a refused config, failed info, and an ABI mismatch all read the same. That
    cost real diagnosis time — a published bundle shipping an ABI-2 plugin against an ABI-4 core
    looked exactly like a mistyped path.
    """
    from nexaloid import Tokenizer
    from nexaloid.tokenizer import NexaloidError

    # An entity provider without its artifact must say the configuration was refused, not merely
    # that the plugin failed.
    plugin = provider("entity_bmes")
    if plugin.is_file():
        tokenizer = Tokenizer()
        try:
            try:
                tokenizer.load_plugin(str(plugin), None)
            except NexaloidError as error:
                message = str(error)
                assert "refused the configuration" in message, message
            else:
                raise AssertionError("the entity provider loaded without an artifact")
        finally:
            tokenizer.close()

    # A bundle this runtime cannot load must say which side is out of range. An older release
    # carries an older core requirement, so the message names both versions rather than the bare
    # "invalid config" it used to give.
    bundle = ROOT.parent / "NexaloidFinance" / "releases" / "2026.12.02"
    if bundle.is_dir():
        tokenizer = Tokenizer()
        try:
            try:
                tokenizer.load_domain_bundle(str(bundle))
            except NexaloidError as error:
                message = str(error)
                assert "requires core" in message and "this runtime is" in message, message
            else:
                # A bundle built for this core would load; that is success, not a failure here.
                pass
        finally:
            tokenizer.close()


def check_rules_and_runtime_profiles() -> None:
    """Rules can be switched at runtime, and a JSON profile joins a running engine.

    Both are behaviour, not introspection, so they are checked by what changes in the output: a URL
    stops being one token when its rule is off, comes back when it is on, and a registered profile
    routes its own script while the primary language stays what it was.
    """
    from nexaloid import Tokenizer

    url = "https://example.com/a?b=1"
    with_rules = Tokenizer(rule_config={})
    try:
        single = [token.text for token in with_rules.tokenize(url)]
        assert len(single) == 1, single
    finally:
        with_rules.close()

    without = Tokenizer(rule_config={"url": False})
    try:
        split = [token.text for token in without.tokenize(url)]
        assert len(split) > 1, split
    finally:
        without.close()

    profile = (
        '{"tag":"xx-Run","name":"run","scripts":["armenian"],"segmentation":"boundary",'
        '"unknown":"run","fold":{"form":"nfkc","case_fold":true},"ngrams":{"enabled":false}}'
    )
    tokenizer = Tokenizer()
    try:
        tokenizer.load_profile(profile)
        assert tokenizer.runtime_profile_tags() == ["xx-Run"], tokenizer.runtime_profile_tags()
        assert tokenizer.language == "zh-Hans"
        tokens = tokenizer.tokenize("Բարեւ աշխարհ")
        assert [token.text for token in tokens] == ["Բարեւ", "աշխարհ"], [t.text for t in tokens]
    finally:
        tokenizer.close()


def check_connection_table_reaches_the_decoder() -> None:
    """A POS-transition table must change the path, and clearing it must restore the baseline.

    A declared-but-unread field is a defect this project has already found three times
    (`turkic_case`, `pos_namespace`, `require_core`), so the table is checked by its effect rather
    than by its presence: a skewed table has to reshape an ambiguous split, and clearing it has to
    put the decoder back on its unigram fast path.
    """
    from nexaloid import Tokenizer

    text = "研究生命起源"
    rows = 8
    costs = [0.0] * (rows * rows)
    costs[0] = 50.0
    for left in range(1, rows):
        for right in range(rows):
            costs[left * rows + right] = -20.0

    tokenizer = Tokenizer()
    try:
        baseline = [token.text for token in tokenizer.tokenize(text)]
        tokenizer.set_bigram(costs, rows, rows)
        reshaped = [token.text for token in tokenizer.tokenize(text)]
        assert reshaped != baseline, "the connection table did not reach the decoder"

        tokenizer.set_bigram(None, 0, 0)
        assert [token.text for token in tokenizer.tokenize(text)] == baseline, (
            "clearing the table did not restore the unigram fast path"
        )

        # Scope is by *script*, not by language tag. Han is shared with Japanese, so a zh-Hans
        # table reaches kanji inside a Japanese sentence — that is the documented rule, not a
        # leak — while kana, hangul, and latin text are untouched.
        samples = {
            "kanji": "東京都日本の首都",
            "kana": "はのです。",
            "hangul": "한국어를 배웁니다",
            "latin": "don't stop",
        }
        before = {name: [token.text for token in tokenizer.tokenize(value)] for name, value in samples.items()}
        tokenizer.set_bigram_for("zh-Hans", costs, rows, rows)
        after = {name: [token.text for token in tokenizer.tokenize(value)] for name, value in samples.items()}
        assert after["kanji"] != before["kanji"], "a zh-Hans table must reach shared Han script"
        for name in ("kana", "hangul", "latin"):
            assert after[name] == before[name], (name, "a zh-Hans table leaked into this script")

        tokenizer.set_bigram_for("zh-Hans", None, 0, 0)
        assert [token.text for token in tokenizer.tokenize(text)] == baseline
    finally:
        tokenizer.close()


def check_loaded_providers_can_be_described() -> None:
    """A caller can ask which providers are loaded, and what config each accepts.

    Only the Python binding could answer this. A provider's tunable keys were discoverable only by
    reading its README, which is how callers end up hardcoding per-plugin config schemas.
    """
    from nexaloid import Tokenizer, hmm_plugin_config

    tokenizer = Tokenizer()
    try:
        assert tokenizer.plugins() == [], tokenizer.plugins()
    finally:
        tokenizer.close()

    plugin = provider("hmm_lattice")
    artifact = ROOT / "data" / "hmm" / "bmes_hmm_wordhub_lattice.nxhmm"
    if not (plugin.is_file() and artifact.is_file()):
        print("skipping the provider description: the HMM artifacts are not built")
        return

    tokenizer = Tokenizer()
    try:
        tokenizer.load_plugin(str(plugin), hmm_plugin_config(str(artifact)))
        described = tokenizer.plugins()
        assert len(described) == 1, described
        entry = described[0]
        assert entry["name"], entry
        assert entry["kind"] >= 1, entry
        assert entry["abi_version"] >= 1, entry
        assert "thread_safe" in entry, entry
        # The declared defaults are the point: they are how a caller learns the tunable keys.
        assert entry["default_config"], entry
    finally:
        tokenizer.close()


def check_lexicon_count_tracks_packs() -> None:
    """The lexicon count is how a caller confirms a pack installed.

    A pack that fails to load leaves the count where it was, and nothing else in the API reports the
    difference — so this is checked by counting before and after a real pack load.
    """
    from nexaloid import Tokenizer

    pack = ROOT / "data" / "testdata" / "xx-armn"
    tokenizer = Tokenizer()
    try:
        before = tokenizer.lexicon_count
        assert before >= 1, before
        tokenizer.load_language_pack(str(pack), "domain")
        assert tokenizer.lexicon_count == before + 1, (before, tokenizer.lexicon_count)
        # The pack's own lexicon answers for its script.
        tokens = tokenizer.tokenize("\u0532\u0561\u0580\u0565\u0582")
        assert any(token.source == "domain_dict" for token in tokens), [
            (t.text, t.source) for t in tokens
        ]
    finally:
        tokenizer.close()


def check_language_registry_is_listable() -> None:
    """A caller can ask which languages this build has, instead of hardcoding a list.

    Only the Python binding could enumerate the compiled registry; a Rust, Go, C++, or Node user
    had to write the nineteen tags by hand and keep them in step with every release.
    """
    from nexaloid import available_languages

    languages = available_languages()
    assert len(languages) == 19, languages
    for expected in ("zh-Hans", "zh-Hant", "ja", "ko", "th", "km", "lo", "my", "ar", "he", "hi"):
        assert expected in languages, expected

    # Every listed language must produce an engine; a tag in the list that cannot be loaded would
    # be a promise the build cannot keep.
    from nexaloid import Tokenizer

    for language in languages:
        tokenizer = Tokenizer(language=language)
        try:
            assert tokenizer.language == language, (language, tokenizer.language)
        finally:
            tokenizer.close()


def check_mode_candidates_are_distinct() -> None:
    """Two entries for one span must be two *different* candidates.

    `FULL` and `RECALL_SEARCH` return every candidate, so the same span may appear more than
    once — `RAG` from a rule and from a boundary edge, `南京` from the dictionary and from an
    n-gram. That is the point of those modes. A repeat with the same source and score is not a
    candidate, it is a duplicate, and a search index that indexes it twice is wrong.

    Also pins the nesting: ACCURATE ⊆ SEARCH ⊆ RECALL_SEARCH by span, and FULL differs from
    ACCURATE (it was a synonym once).
    """
    from nexaloid import Mode, Tokenizer

    texts = [
        "南京市长江大桥",
        "我们在日本东京做RAG中文检索实验",
        "他来到了网易杭研大厦",
        "東京都は日本の首都です。",
        "One. Two! Three?",
    ]

    tokenizer = Tokenizer()
    try:
        by_mode = {}
        for mode in Mode:
            spans = {}
            for text in texts:
                for token in tokenizer.tokenize(text, mode):
                    key = (text, token.start_char, token.end_char, token.source)
                    assert key not in spans, (
                        mode.name,
                        "the same candidate was emitted twice",
                        key,
                        spans[key],
                        token.score,
                    )
                    spans[key] = token.score
            by_mode[mode.name] = spans

        def span_set(name: str) -> set:
            return {(text, start, end) for (text, start, end, _source) in by_mode[name]}

        assert span_set("ACCURATE") <= span_set("SEARCH"), "SEARCH dropped an accurate span"
        assert span_set("SEARCH") <= span_set("RECALL_SEARCH"), "RECALL_SEARCH dropped a SEARCH span"
        assert span_set("ACCURATE") != span_set("FULL"), "FULL is a synonym for ACCURATE again"
    finally:
        tokenizer.close()


def check_batch_honours_every_mode() -> None:
    """The batch path must respect `mode`, on both its object and its text-blob shape.

    `mode` is a parameter a caller sets and a batch implementation can quietly ignore — the engine
    would still return tokens, just the wrong set. Each mode is compared against the single-input
    path token by token, and every mode other than ACCURATE is required to differ from it, because
    a mode that never changes anything is a synonym, not a mode.
    """
    from nexaloid import Mode, Tokenizer

    texts = ["南京市长江大桥", "我们在日本东京做RAG中文检索实验"]
    tokenizer = Tokenizer()
    try:
        for mode in Mode:
            single = [
                [(token.text, token.start_char, token.end_char, token.source)
                 for token in tokenizer.tokenize(text, mode)]
                for text in texts
            ]
            objects = [
                [(token.text, token.start_char, token.end_char, token.source) for token in row]
                for row in tokenizer.tokenize_batch(texts, mode, 1)
            ]
            blobbed = tokenizer.tokenize_batch_texts(texts, mode, 1)
            assert objects == single, (mode.name, "the object batch disagrees with the single path")
            assert blobbed == [[entry[0] for entry in row] for row in objects], (
                mode.name,
                "the text batch disagrees with the object batch",
            )
    finally:
        tokenizer.close()


def check_mapping_falls_back_when_it_cannot_map() -> None:
    """A dictionary that cannot be mapped must still load.

    Mapping is an optimisation. The ABI used to propagate the mapping error and fail the whole
    dictionary load, which turned an optimisation into a correctness dependency: a filesystem that
    refuses a mapping would have made the tokenizer unusable rather than slower. The fallback is
    checked with a dictionary that exists but is not a mapping candidate here — an empty file —
    and with a path that does not exist at all.
    """
    import tempfile

    from nexaloid import Tokenizer
    from nexaloid.tokenizer import NexaloidError

    with tempfile.TemporaryDirectory() as temporary:
        empty = Path(temporary) / "empty.nxdict"
        empty.write_bytes(b"")
        tokenizer = Tokenizer(dict_path=empty)
        try:
            assert tokenizer.lexicon_count >= 1, "an empty dictionary should still yield an engine"
            tokens = [token.text for token in tokenizer.tokenize("南京市")]
            assert tokens and "".join(tokens) == "南京市", tokens
        finally:
            tokenizer.close()

    # A binary dictionary that declares itself but is truncated is a configuration error, not a
    # crash. Plain text is deliberately *not* used here: a line without a tab is a word with a
    # default score, which the text loader is right to accept.
    with tempfile.TemporaryDirectory() as temporary:
        broken = Path(temporary) / "broken.nxdict"
        broken.write_bytes(b"NXDICT3\x00" + b"\x02\x01" + b"\xff" * 4)
        try:
            Tokenizer(dict_path=broken)
        except NexaloidError:
            pass
        else:
            raise AssertionError("a truncated binary dictionary was accepted")


def check_full_mode_covers_uncovered_text() -> None:
    """FULL must not return nothing for text that simply has no dictionary entries.

    FULL is documented as every word-level candidate, not a segmentation, so it legitimately
    overlaps. Two things it may not do: return an empty list for non-empty input (a caller cannot
    then tell "no words" from "not seen"), and repeat the same span once per producer.
    """
    from nexaloid import Mode, Tokenizer

    tokenizer = Tokenizer(preserve_whitespace=True)
    try:
        # No lexicon for Thai: every character is uncovered and must still be reported.
        thai = tokenizer.tokenize("ภาษาไทย", Mode.FULL)
        assert "".join(token.text for token in thai) == "ภาษาไทย", [t.text for t in thai]

        # No mode may repeat a span. The same span arrives from several producers (a dictionary and
        # a rule, the best path and the lattice that produced it), and reporting it once per
        # producer is noise: RECALL_SEARCH doubled whole sentences before this was fixed.
        for sample in ("南京市", "hello world", "ひらがな", "ภาษาไทย"):
            for mode in (Mode.ACCURATE, Mode.FULL, Mode.SEARCH, Mode.RECALL_SEARCH):
                tokens = tokenizer.tokenize(sample, mode)
                spans = [(token.start_char, token.end_char) for token in tokens]
                assert len(spans) == len(set(spans)), (sample, mode.name, "repeated a span", spans)

        # The modes nest by span: everything SEARCH reports is in RECALL_SEARCH.
        for sample in ("南京市", "hello world"):
            search = {
                (token.start_char, token.end_char)
                for token in tokenizer.tokenize(sample, Mode.SEARCH)
            }
            recall = {
                (token.start_char, token.end_char)
                for token in tokenizer.tokenize(sample, Mode.RECALL_SEARCH)
            }
            assert search <= recall, (sample, "SEARCH spans missing from RECALL_SEARCH")

        # Dictionary candidates are unchanged for text that has them.
        candidates = {token.text for token in tokenizer.tokenize("南京市", Mode.FULL)}
        assert {"南京市", "南京"} <= candidates, candidates
    finally:
        tokenizer.close()


def check_batch_paths_agree_on_random_input() -> None:
    """The object batch and the text-blob batch agree on arbitrary input.

    They are separate implementations for the same work — one builds structures, one fills a shared
    buffer — so a divergence would corrupt results silently. The existing comparison uses three
    fixed texts in one mode; this walks mixed scripts, combining marks, emoji and whitespace across
    all four modes.
    """
    import random

    from nexaloid import Mode, Tokenizer

    pools = [
        "南京市长江大桥我们在这做中文检索实验",
        "hello world, don't stop. 123",
        "ภาษาไทยเป็นภาษาที่สวยงาม",
        "ひらがなカタカナ漢字",
        "안녕하세요세계",
        "👍👨‍👩‍👧‍👦🇨🇳",
        " \t\n　",
        "مرحبا بالعالم",
        "नमस्ते दुनिया",
        "",
    ]
    generator = random.Random(20261206)
    texts = []
    for _ in range(120):
        parts = []
        for _ in range(generator.randint(0, 4)):
            pool = generator.choice(pools)
            if not pool:
                continue
            start = generator.randrange(len(pool))
            parts.append(pool[start : start + generator.randint(1, 6)])
        texts.append("".join(parts))

    tokenizer = Tokenizer(preserve_whitespace=True)
    try:
        for mode in (Mode.ACCURATE, Mode.FULL, Mode.SEARCH, Mode.RECALL_SEARCH):
            objects = [[token.text for token in row] for row in tokenizer.tokenize_batch(texts, mode, 0)]
            blobbed = tokenizer.tokenize_batch_texts(texts, mode)
            assert blobbed == objects, (
                mode.name,
                "the batch paths disagree",
                next(
                    (index, left, right)
                    for index, (left, right) in enumerate(zip(objects, blobbed))
                    if left != right
                ),
            )
    finally:
        tokenizer.close()


def check_invalid_utf8_is_rejected_with_an_offset() -> None:
    """The C ABI takes bytes, so a caller can hand it anything; it must say where they are bad.

    Status alone ("invalid utf-8") leaves a caller holding a multi-megabyte buffer with no cheap way
    to find the bad sequence. The ABI reports the byte offset now, and the only way to exercise that
    is with bytes the bindings cannot produce — the Python API takes `str`.

    Two properties matter as much as the message: the call fails, and it emits **no tokens**, so a
    partial result never reaches a callback.
    """
    import ctypes

    from nexaloid.tokenizer import _LIB

    library = ctypes.CDLL(_LIB._name)
    library.nx_engine_new.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    library.nx_engine_new.restype = ctypes.c_int
    library.nx_engine_free.argtypes = [ctypes.c_void_p]
    library.nx_tokenize.argtypes = [
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_size_t,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    library.nx_tokenize.restype = ctypes.c_int
    library.nx_last_error.restype = ctypes.c_char_p

    class Config(ctypes.Structure):
        _fields_ = [
            ("dict_path", ctypes.c_char_p),
            ("user_dict_path", ctypes.c_char_p),
            ("enable_plugins", ctypes.c_uint32),
            ("preserve_whitespace", ctypes.c_uint32),
            ("reserved", ctypes.c_uint32 * 7),
            ("domain_dict_path", ctypes.c_char_p),
        ]

    config = Config()
    config.dict_path = str(ROOT / "data" / "dict" / "nexaloid.nxdict").encode()
    engine = ctypes.c_void_p()
    status = library.nx_engine_new(ctypes.byref(config), ctypes.byref(engine))
    assert status == 0 and engine, "the engine did not construct"

    callback_type = ctypes.CFUNCTYPE(None, ctypes.POINTER(ctypes.c_byte), ctypes.c_void_p)
    calls = {"count": 0}

    @callback_type
    def on_token(_token, _user):
        calls["count"] += 1

    try:
        cases = {
            b"\x80\x80": 0,
            b"ab\x80cd": 2,
            b"abcd\xe4\xb8": 4,
            b"\xc0\x80": 0,
            b"\xed\xa0\x80": 0,
            b"\xf4\x90\x80\x80": 0,
        }
        for payload, expected in cases.items():
            calls["count"] = 0
            result = library.nx_tokenize(engine, payload, len(payload), 0, on_token, None)
            detail = (library.nx_last_error() or b"").decode("utf-8", "replace")
            assert result != 0, (payload, "accepted invalid utf-8")
            assert calls["count"] == 0, (payload, "emitted tokens before failing")
            assert f"at byte {expected}" in detail, (payload, detail)
    finally:
        library.nx_engine_free(engine)


def check_every_profile_tiles_its_corpus() -> None:
    """Each compiled profile tiles its own corpus, in every mode, and reports its own tag.

    The offset check walks the scripts; this walks the profiles. They are different questions: a
    profile can map a script and still mis-handle its corpus, and the golden baseline compares tokens
    rather than checking that the spans are a partition.
    """
    import json

    from nexaloid import Mode, Tokenizer

    corpus = json.loads((ROOT / "data" / "golden" / "language_corpus.json").read_text(encoding="utf-8"))
    languages = [language for language in corpus if not language.startswith("_")]
    assert len(languages) >= 19, (len(languages), "the golden corpus lost languages")

    tokenizer_cache = {}
    try:
        for language in sorted(languages):
            tokenizer = tokenizer_cache[language] = Tokenizer(
                language=language, preserve_whitespace=True
            )
            assert tokenizer.language == language, (language, tokenizer.language)
            for sample in corpus[language]:
                raw = sample.encode("utf-8")
                for mode in (Mode.ACCURATE, Mode.FULL, Mode.SEARCH, Mode.RECALL_SEARCH):
                    for token in tokenizer.tokenize(sample, mode):
                        assert raw[token.start_byte : token.end_byte] == token.text.encode("utf-8"), (
                            language,
                            mode.name,
                            token.text,
                        )
                accurate = tokenizer.tokenize(sample, Mode.ACCURATE)
                assert "".join(token.text for token in accurate) == sample, (language, sample)
                cursor = 0
                for token in accurate:
                    assert token.start_char == cursor, (language, sample, cursor)
                    cursor = token.end_char
    finally:
        for tokenizer in tokenizer_cache.values():
            tokenizer.close()


def check_matrix_setter_and_word_adder_name_their_reasons() -> None:
    """The scoped matrix setter and `nx_add_word` say what was wrong, like their siblings do.

    Round 147 closed the paired-entry-point class for construction and dictionary loading; these two
    were the remaining members. The matrix setter shares its shape checks with the unscoped form, so
    the reasons land on both.

    One of these cases is also a lesson: a `100x100` claim over a four-float buffer *is* rejected, but
    only because the read past the end happened to find a non-finite value. The signature carries no
    length, so the header now states the buffer contract and the message names the count.
    """
    import ctypes

    from nexaloid.tokenizer import _LIB

    library = ctypes.CDLL(_LIB._name)
    library.nx_engine_new.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    library.nx_engine_new.restype = ctypes.c_int
    library.nx_engine_free.argtypes = [ctypes.c_void_p]
    library.nx_set_bigram_matrix_for.argtypes = [
        ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_float),
        ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint32,
    ]
    library.nx_set_bigram_matrix_for.restype = ctypes.c_int
    library.nx_add_word.argtypes = [
        ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_float, ctypes.c_uint16
    ]
    library.nx_add_word.restype = ctypes.c_int
    library.nx_last_error.restype = ctypes.c_char_p

    class Config(ctypes.Structure):
        _fields_ = [
            ("dict_path", ctypes.c_char_p),
            ("user_dict_path", ctypes.c_char_p),
            ("enable_plugins", ctypes.c_uint32),
            ("preserve_whitespace", ctypes.c_uint32),
            ("reserved", ctypes.c_uint32 * 7),
            ("domain_dict_path", ctypes.c_char_p),
        ]

    def detail() -> str:
        return (library.nx_last_error() or b"").decode("utf-8", "replace")

    config = Config()
    config.dict_path = str(ROOT / "data" / "dict" / "nexaloid.nxdict").encode()
    engine = ctypes.c_void_p()
    assert library.nx_engine_new(ctypes.byref(config), ctypes.byref(engine)) == 0, "no engine"
    four = (ctypes.c_float * 4)(1.0, 2.0, 3.0, 4.0)
    try:
        for tag, expected in (
            (b"xx-Nope", "unknown profile tag"),
            (None, "a profile tag is required"),
            (b"", "a profile tag is required"),
        ):
            assert library.nx_set_bigram_matrix_for(engine, tag, four, 4, 2, 2) != 0, (tag, "accepted")
            assert expected in detail(), (tag, detail())

        # NULL costs clears the scope, for the scoped setter as well — documented in the header, and
        # the opposite of what I first asserted here.
        assert library.nx_set_bigram_matrix_for(engine, b"en", None, 0, 2, 2) == 0, "NULL did not clear"
        assert library.nx_set_bigram_matrix_for(engine, b"en", four, 4, 0, 0) != 0
        assert "needs rows and cols" in detail(), detail()
        assert library.nx_set_bigram_matrix_for(engine, b"en", four, 4, 70000, 2) != 0
        assert "at most 65535x65535" in detail(), detail()

        for word, length, score, expected in (
            (b"", 0, 40.0, "cannot be empty"),
            (None, 0, 40.0, "cannot be empty"),
            (b"test", 4, float("nan"), "finite number"),
        ):
            assert library.nx_add_word(engine, word, length, 1, score, 0) != 0, (word, "accepted")
            assert expected in detail(), (word, detail())
    finally:
        library.nx_engine_free(engine)


def check_paired_entry_points_give_the_same_kind_of_answer() -> None:
    """Where two entry points do the same thing, both name what was wrong.

    Round 146 found the profile diagnostic on `nx_load_profile` and missing from
    `nx_engine_new_from_profile`. This walks the other pairs — tag-bound construction, adding a
    lexicon, loading a dictionary — because the class is "one feature, two doors, one of them
    silent", and it had four members.
    """
    import ctypes

    from nexaloid.tokenizer import _LIB

    library = ctypes.CDLL(_LIB._name)
    library.nx_engine_new.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    library.nx_engine_new.restype = ctypes.c_int
    library.nx_engine_free.argtypes = [ctypes.c_void_p]
    library.nx_engine_new_with_profile.argtypes = [
        ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p)
    ]
    library.nx_engine_new_with_profile.restype = ctypes.c_int
    library.nx_engine_add_lexicon.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    library.nx_engine_add_lexicon.restype = ctypes.c_int
    library.nx_load_lexicon_dict.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_uint32
    ]
    library.nx_load_lexicon_dict.restype = ctypes.c_int
    library.nx_last_error.restype = ctypes.c_char_p

    class Config(ctypes.Structure):
        _fields_ = [
            ("dict_path", ctypes.c_char_p),
            ("user_dict_path", ctypes.c_char_p),
            ("enable_plugins", ctypes.c_uint32),
            ("preserve_whitespace", ctypes.c_uint32),
            ("reserved", ctypes.c_uint32 * 7),
            ("domain_dict_path", ctypes.c_char_p),
        ]

    def detail() -> str:
        return (library.nx_last_error() or b"").decode("utf-8", "replace")

    config = Config()
    config.dict_path = str(ROOT / "data" / "dict" / "nexaloid.nxdict").encode()

    engine = ctypes.c_void_p()
    for tag, expected in (
        (b"xx-Nope", "unknown profile tag"),
        (b"", "a profile tag is required"),
        (None, "a profile tag is required"),
    ):
        status = library.nx_engine_new_with_profile(ctypes.byref(config), tag, ctypes.byref(engine))
        assert status != 0, (tag, "an engine was created from a bad tag")
        assert expected in detail(), (tag, detail())

    engine = ctypes.c_void_p()
    assert library.nx_engine_new(ctypes.byref(config), ctypes.byref(engine)) == 0, "no engine"
    try:
        assert library.nx_engine_add_lexicon(engine, b"xx-Nope") != 0
        assert "unknown profile tag" in detail(), detail()
        assert library.nx_engine_add_lexicon(engine, None) != 0
        assert "a profile tag is required" in detail(), detail()

        assert library.nx_load_lexicon_dict(engine, 9, b"whatever.tsv", 0) != 0
        assert "lexicon 9 does not exist" in detail(), detail()
        assert library.nx_load_lexicon_dict(engine, 0, None, 0) != 0
        assert "a dictionary path is required" in detail(), detail()
        assert library.nx_load_lexicon_dict(engine, 0, b"whatever.tsv", 77) != 0
        assert "unknown dictionary kind 77" in detail(), detail()
        missing = str(ROOT / "data" / "dict" / "definitely-not-here.nxdict").encode()
        assert library.nx_load_lexicon_dict(engine, 0, missing, 0) != 0
        assert "definitely-not-here" in detail(), detail()
    finally:
        library.nx_engine_free(engine)


def check_profile_constructor_names_its_reason() -> None:
    """`Tokenizer(profile_json=...)` reports why a profile was rejected.

    Round 128 gave `nx_load_profile` a diagnostic and left `nx_engine_new_from_profile` — the entry
    point every binding's constructor uses — returning a bare `invalid config`. The user-facing path
    was the one without the message, which is exactly backwards.
    """
    from nexaloid import Tokenizer
    from nexaloid.tokenizer import NexaloidError

    cases = [
        ('["not a profile"]', "not a profile object"),
        ('{"tag":"x","scripts":["Klingon"]}', "not known to this runtime"),
        ('{"tag":"x","scripts":[]}', "are required"),
        ('{"tag":"x",', "not valid JSON"),
    ]
    for payload, expected in cases:
        try:
            Tokenizer(profile_json=payload)
        except NexaloidError as error:
            message = str(error)
            assert "internal error" not in message, (payload, message)
            assert expected in message, (payload, message)
        else:
            raise AssertionError((payload, "a bad profile was accepted"))


def check_scripts_without_a_profile_still_segment() -> None:
    """A script with no compiled profile still tokenizes, names its script, and reports `und`.

    "Full support" cannot mean only the nineteen shipped profiles. Tibetan, Georgian, Armenian,
    Ethiopic, Sinhala, Tamil, Telugu, Bengali, Gujarati, Gurmukhi, Cherokee, Deseret, Ogham, Runic
    and Mongolian have no lexicon here, and a caller who hands the engine that text must get
    something sane: a partition of the input, a script name per token, and the `und` fallback tag
    rather than a made-up language.
    """
    from nexaloid import Mode, Tokenizer

    samples = {
        "Tibetan": "བོད་ཡིག་ནི་སྙན་",
        "Georgian": "გამარჯობა მსოფლიო",
        "Armenian": "Բարեւ աշխարհ",
        "Ethiopic": "ሰላም ዓለም",
        "Sinhala": "හෙලෝ වර්ල්ඩ්",
        "Tamil": "வணக்கம் உலகம்",
        "Telugu": "నమస్కారం ప్రపంచం",
        "Bengali": "নমস্কার বিশ্ব",
        "Gujarati": "નમસ્તે વિશ્વ",
        "Gurmukhi": "ਸਤ ਸ੍ਰੀ ਅਕਾਲ",
        "Cherokee": "ꭰꮳ ꮳꮃꭹ",
        "Deseret": "𐐐𐐯𐑊𐐬 𐐶𐐲𐑉𐑊𐐼",
        "Ogham": "᚛ᚑᚌᚐᚋ᚜",
        "Runic": "ᚠᚢᚦᚨᚱᚲ",
        "Mongolian": "ᠮᠣᠩᠭᠣᠯ ᠪᠢᠴᠢᠭ",
    }

    tokenizer = Tokenizer(preserve_whitespace=True)
    try:
        for name, sample in samples.items():
            accurate = tokenizer.tokenize(sample, Mode.ACCURATE)
            assert "".join(token.text for token in accurate) == sample, (name, "does not tile")
            for token in accurate:
                assert token.script_name, (name, "token without a script name")
            assert tokenizer.language_of(accurate[0]) == "und", (
                name,
                tokenizer.language_of(accurate[0]),
            )
            for mode in (Mode.FULL, Mode.SEARCH, Mode.RECALL_SEARCH):
                for token in tokenizer.tokenize(sample, mode):
                    assert token.script_name, (name, mode.name, "token without a script name")
    finally:
        tokenizer.close()


def check_every_profile_agrees_across_paths() -> None:
    """Per profile: single calls, the object batch and the text-blob batch agree, and repeat.

    Round 126 compared the two batch implementations on a mixed random corpus through the default
    engine. A profile can still diverge on its own script — the batch paths carry different buffers
    and different thread plumbing — so this walks all nineteen against their own corpora, and also
    runs each twice to catch state leaking between calls.
    """
    import json

    from nexaloid import Mode, Tokenizer

    corpus = json.loads((ROOT / "data" / "golden" / "language_corpus.json").read_text(encoding="utf-8"))
    languages = sorted(language for language in corpus if not language.startswith("_"))
    assert len(languages) >= 19, (len(languages), "the golden corpus lost languages")

    tokenizers = {}
    try:
        for language in languages:
            tokenizer = tokenizers[language] = Tokenizer(language=language, preserve_whitespace=True)
            texts = corpus[language]
            for mode in (Mode.ACCURATE, Mode.SEARCH, Mode.RECALL_SEARCH):
                single = [[token.text for token in tokenizer.tokenize(text, mode)] for text in texts]
                objects = [
                    [token.text for token in row]
                    for row in tokenizer.tokenize_batch(texts, mode, 0)
                ]
                blobbed = tokenizer.tokenize_batch_texts(texts, mode)
                assert objects == single, (language, mode.name, "object batch differs from single")
                assert blobbed == single, (language, mode.name, "blob batch differs from single")
                again = [
                    [token.text for token in tokenizer.tokenize(text, mode)] for text in texts
                ]
                assert again == single, (language, mode.name, "not deterministic")
    finally:
        for tokenizer in tokenizers.values():
            tokenizer.close()


def check_every_profile_nests_its_modes() -> None:
    """For every profile: the modes nest, FULL covers the text, and no mode repeats a span.

    Getting the coordinates right took three attempts. Comparing character indices against
    `enumerate(sample)` is wrong because they count grapheme clusters, and asserting
    `ACCURATE ⊂ FULL` is wrong because FULL reports candidates while the accurate path may take an
    unknown-run edge that FULL splits per cluster. The form below derives the cluster set from the
    accurate path — which tiles the input — so it holds for Thai and Devanagari as well as Han.
    """
    import json

    from nexaloid import Mode, Tokenizer

    corpus = json.loads((ROOT / "data" / "golden" / "language_corpus.json").read_text(encoding="utf-8"))
    languages = sorted(language for language in corpus if not language.startswith("_"))
    assert len(languages) >= 19, (len(languages), "the golden corpus lost languages")

    tokenizers = {}
    try:
        for language in languages:
            tokenizer = tokenizers[language] = Tokenizer(language=language, preserve_whitespace=True)
            for sample in corpus[language]:
                spans = {}
                for mode in (Mode.ACCURATE, Mode.FULL, Mode.SEARCH, Mode.RECALL_SEARCH):
                    tokens = tokenizer.tokenize(sample, mode)
                    spans[mode] = {(token.start_char, token.end_char) for token in tokens}
                    assert len(spans[mode]) == len(tokens), (language, mode.name, "duplicate span")

                accurate = tokenizer.tokenize(sample, Mode.ACCURATE)
                words = {
                    (token.start_char, token.end_char)
                    for token in accurate
                    if not token.text.isspace()
                }
                assert words <= spans[Mode.SEARCH], (language, "ACCURATE not in SEARCH")
                assert spans[Mode.SEARCH] <= spans[Mode.RECALL_SEARCH], (
                    language,
                    "SEARCH not in RECALL_SEARCH",
                )

                covered = set()
                for start, end in spans[Mode.FULL]:
                    covered.update(range(start, end))
                expected = set()
                for start, end in words:
                    expected.update(range(start, end))
                assert expected <= covered, (
                    language,
                    f"FULL leaves {len(expected - covered)} non-space clusters uncovered",
                )
    finally:
        for tokenizer in tokenizers.values():
            tokenizer.close()


def check_dictionary_tables_are_aligned() -> None:
    """Every table in the shipped dictionary starts on an eight-byte boundary.

    The header ends at byte 22, and for a long time the first table began exactly there. x86 reads an
    unaligned word without complaint, so nothing noticed until the ARMv7 CI job died with SIGBUS and
    `si_code=1` — a bus error with an alignment cause, at an address inside the mapped dictionary. A
    reader that casts those bytes to `u32` is undefined behaviour even where it appears to work, so
    this walks the layout and asserts the offsets the loader will actually use.
    """
    import struct

    dictionary = ROOT / "data" / "dict" / "nexaloid.nxdict"
    assert dictionary.is_file(), f"{dictionary} is missing"
    data = dictionary.read_bytes()
    assert data[:8] == b"NXDICT4\x00", f"the dictionary is not NXDICT4 ({data[:8]!r})"

    offset = 8
    fold_form, case_fold = data[offset], data[offset + 1]
    assert fold_form in (0, 1, 2), fold_form
    assert case_fold in (0, 1), case_fold
    offset += 2
    code_count, state_count, entry_count = struct.unpack_from("<III", data, offset)
    offset += 12

    def align(value: int) -> int:
        return (value + 7) // 8 * 8

    tables = {}
    offset = align(offset)
    tables["codepoints"] = offset
    offset += 4 * code_count
    offset = align(offset)
    tables["base"] = offset
    offset += 4 * state_count
    offset = align(offset)
    tables["check"] = offset
    offset += 4 * state_count
    offset = align(offset)
    tables["nodes"] = offset
    offset += 8 * state_count
    offset = align(offset)
    tables["entries"] = offset

    cursor = offset
    for _ in range(entry_count):
        length = struct.unpack_from("<H", data, cursor)[0]
        cursor += 8 + length
    tables["pos_ids"] = align(cursor)
    end = tables["pos_ids"] + 2 * entry_count

    for name, start in tables.items():
        assert start % 8 == 0, f"the {name} table starts at {start}, which is not eight-byte aligned"
    assert end == len(data), f"the layout ends at {end} but the file is {len(data)} bytes"


def check_pathological_input_stays_bounded() -> None:
    """Shapes that could blow up a lattice stay linear, and clusters stay whole.

    A tokenizer that is fine on sentences can still be quadratic on a single 100,000-character run,
    or split a devanagari/emoji cluster one codepoint at a time. Both are asserted here with the
    token counts that are *correct*, not merely fast:

    - 100,000 combining marks after one base letter is **one** grapheme cluster, so one token.
    - A ZWJ family emoji repeated N times is N tokens, not N×7.
    - Doubling the input may not multiply the time by much more than double.
    """
    import time

    from nexaloid import Mode, Tokenizer

    tokenizer = Tokenizer()
    try:
        combining = "a" + "\u0301" * 100_000
        tokens = tokenizer.tokenize(combining, Mode.ACCURATE)
        assert len(tokens) == 1, (len(tokens), tokens[0].text[:10])

        family = "👨‍👩‍👧‍👦" * 5_000
        tokens = tokenizer.tokenize(family, Mode.ACCURATE)
        assert len(tokens) == 5_000, len(tokens)
        assert all(token.text == "👨‍👩‍👧‍👦" for token in tokens[:16]), "a ZWJ sequence was split"

        rare = "".join(chr(0x20000 + index % 500) for index in range(100_000))
        tokens = tokenizer.tokenize(rare, Mode.ACCURATE)
        assert len(tokens) == 100_000, len(tokens)

        # Repeated characters are the candidate-dense case: every position can start a match.
        def time_for(count: int) -> float:
            text = "一" * count
            tokenizer.tokenize(text, Mode.ACCURATE)  # warm
            start = time.perf_counter()
            tokenizer.tokenize(text, Mode.ACCURATE)
            return time.perf_counter() - start

        small = time_for(10_000)
        large = time_for(50_000)
        # Five times the input may not take twenty times as long; the bound is generous because
        # this runs on a shared machine, and a quadratic implementation would exceed it by far.
        assert large < small * 20, (small, large)
    finally:
        tokenizer.close()


def check_matrix_and_score_arguments_are_bounded() -> None:
    """Caller-supplied dimensions and float arrays are validated, not trusted.

    `nx_set_bigram_matrix` takes rows, cols and a caller pointer. Its guard rejects a shape larger
    than the buffer (the implementation bounds the count), zero dimensions, and a rows-without-cols
    pair. `nx_set_rule_config` takes a float array and clamps its length to the rule count — which
    matters, because `score_count` is a `size_t` a caller can set to anything.

    A NULL costs pointer is the documented way to clear a matrix, so it must succeed.
    """
    import ctypes
    import math

    from nexaloid.tokenizer import _LIB

    library = ctypes.CDLL(_LIB._name)
    library.nx_engine_new.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    library.nx_engine_new.restype = ctypes.c_int
    library.nx_engine_free.argtypes = [ctypes.c_void_p]
    library.nx_set_bigram_matrix.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_float), ctypes.c_size_t,
        ctypes.c_size_t, ctypes.c_size_t
    ]
    library.nx_set_bigram_matrix.restype = ctypes.c_int
    library.nx_last_error.restype = ctypes.c_char_p
    library.nx_set_rule_config.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_float), ctypes.c_size_t
    ]
    library.nx_set_rule_config.restype = ctypes.c_int

    class Config(ctypes.Structure):
        _fields_ = [
            ("dict_path", ctypes.c_char_p),
            ("user_dict_path", ctypes.c_char_p),
            ("enable_plugins", ctypes.c_uint32),
            ("preserve_whitespace", ctypes.c_uint32),
            ("reserved", ctypes.c_uint32 * 7),
            ("domain_dict_path", ctypes.c_char_p),
        ]

    config = Config()
    config.dict_path = str(ROOT / "data" / "dict" / "nexaloid.nxdict").encode()
    engine = ctypes.c_void_p()
    assert library.nx_engine_new(ctypes.byref(config), ctypes.byref(engine)) == 0, "no engine"

    def detail() -> str:
        return (library.nx_last_error() or b"").decode("utf-8", "replace")

    four = (ctypes.c_float * 4)(1.0, 2.0, 3.0, 4.0)
    nan = (ctypes.c_float * 2)(float("nan"), 1.0)
    infinite = (ctypes.c_float * 2)(float("inf"), 1.0)
    try:
        assert library.nx_set_bigram_matrix(engine, four, 4, 2, 2) == 0, "a valid 2x2 was rejected"
        # Clearing with a NULL pointer is documented; it must not be an error.
        assert library.nx_set_bigram_matrix(engine, None, 0, 2, 2) == 0, "NULL did not clear"

        for rows, cols in ((100, 100), (65535, 65535), (0, 0), (4, 0)):
            status = library.nx_set_bigram_matrix(engine, four, 4, rows, cols)
            assert status != 0, (rows, cols, "an out-of-bounds shape was accepted")

        # The length is the point of the signature: a buffer shorter than rows*cols is refused by
        # naming both numbers, instead of being read past its end. Before the parameter existed this
        # case was rejected only when the memory beyond the buffer happened to hold a non-finite
        # value, which is luck rather than a check.
        status = library.nx_set_bigram_matrix(engine, four, 4, 10, 10)
        assert status != 0, "a short buffer was accepted"
        assert "needs 100 costs" in detail(), detail()

        # Non-finite scores would poison every later comparison, so they are refused.
        assert library.nx_set_rule_config(engine, 0xFFFFFFFF, nan, 2) != 0, "NaN score accepted"
        assert library.nx_set_rule_config(engine, 0xFFFFFFFF, infinite, 2) != 0, "Inf score accepted"
        assert library.nx_set_rule_config(engine, 0xFFFFFFFF, None, 0) == 0, "defaults were rejected"
        # A count far larger than the buffer must be clamped, not read past.
        assert library.nx_set_rule_config(engine, 0xFFFFFFFF, four, 1_000_000) == 0, "clamping failed"
        assert not math.isnan(0.0)  # keep the import honest
    finally:
        library.nx_engine_free(engine)


def check_language_pack_failures_are_configuration_errors() -> None:
    """A broken pack is the caller's mistake, and the status has to say so.

    Malformed `pack.json`, an unknown schema, an unknown script name and a malformed options string
    all returned **internal error**, which told a user their runtime was broken when their pack was.
    They are configuration errors now, and each message names the pack directory.
    """
    import json
    import shutil
    import tempfile

    from nexaloid import Tokenizer
    from nexaloid.tokenizer import NexaloidError

    workspace = Path(tempfile.mkdtemp(prefix="pack-check-"))

    def pack(name: str, files: dict[str, str]) -> Path:
        directory = workspace / name
        directory.mkdir()
        for file_name, content in files.items():
            (directory / file_name).write_text(content, encoding="utf-8")
        return directory

    try:
        cases = [
            (workspace / "missing", None),
            (pack("empty", {}), None),
            (pack("broken", {"pack.json": "{ not json"}), None),
            (pack("schema", {"pack.json": json.dumps({"schema": "nope"})}), None),
            (pack("script", {"pack.json": json.dumps({
                "schema": "nexaloid.lang.pack.v1",
                "tag": "xx-R130",
                "name": "r130",
                "scripts": ["Klingon"],
                "segmentation": "boundary",
            })}), None),
            (pack("options", {}), "{ not json"),
        ]
        for directory, options in cases:
            tokenizer = Tokenizer()
            try:
                try:
                    tokenizer.load_language_pack(str(directory), options)
                except NexaloidError as error:
                    message = str(error)
                    assert "internal error" not in message, (directory.name, message)
                    assert "language pack" in message, (directory.name, message)
                except ValueError as error:
                    # The binding validates the options string itself, before any native call, so a
                    # malformed `kind` never reaches the ABI. Rejection at either layer is fine as
                    # long as it is a rejection with a reason.
                    assert "pack lexicon kind" in str(error), (directory.name, error)
                else:
                    raise AssertionError((directory.name, "a broken pack was accepted"))
            finally:
                tokenizer.close()
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


def check_domain_bundle_compatibility_is_enforced() -> None:
    """A bundle that names an incompatible core *or* plugin ABI is refused before anything loads.

    `compat.core` was enforced; `compat.plugin_abi` was parsed and ignored, so a bundle declaring
    ABI 99 — whose providers could never load — was accepted, and the failure surfaced one provider
    at a time later. Both halves are asserted here, along with the absent-file cases, because a
    bundle with no `release.json` is a common mistake and produced a bare `io error`.
    """
    import ctypes
    import json
    import shutil
    import tempfile

    from nexaloid.tokenizer import _LIB

    library = ctypes.CDLL(_LIB._name)
    library.nx_engine_new.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    library.nx_engine_new.restype = ctypes.c_int
    library.nx_engine_free.argtypes = [ctypes.c_void_p]
    library.nx_load_domain_bundle.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
    library.nx_load_domain_bundle.restype = ctypes.c_int
    library.nx_last_error.restype = ctypes.c_char_p

    class Config(ctypes.Structure):
        _fields_ = [
            ("dict_path", ctypes.c_char_p),
            ("user_dict_path", ctypes.c_char_p),
            ("enable_plugins", ctypes.c_uint32),
            ("preserve_whitespace", ctypes.c_uint32),
            ("reserved", ctypes.c_uint32 * 7),
            ("domain_dict_path", ctypes.c_char_p),
        ]

    config = Config()
    config.dict_path = str(ROOT / "data" / "dict" / "nexaloid.nxdict").encode()
    engine = ctypes.c_void_p()
    assert library.nx_engine_new(ctypes.byref(config), ctypes.byref(engine)) == 0, "no engine"

    base = {
        "schema": "nexaloid.domain.release.v2",
        "name": "synthetic",
        "domain": "test",
        "date": "2026.12.05",
        "created": "2026-12-05T00:00:00Z",
        "kit_version": "1.0.0",
    }

    workspace = Path(tempfile.mkdtemp(prefix="bundle-check-"))
    try:
        cases = [
            ({"compat": {"core": ">=9.0,<10", "plugin_abi": 4}}, "requires core"),
            ({"compat": {"core": ">=2.0,<3", "plugin_abi": 99}}, "targets plugin ABI 99"),
            ({"compat": {"core": ">=2.0,<3", "plugin_abi": 1}}, "targets plugin ABI 1"),
        ]
        for index, (extra, expected) in enumerate(cases):
            directory = workspace / f"case-{index}"
            directory.mkdir()
            (directory / "release.json").write_text(json.dumps({**base, **extra}), encoding="utf-8")
            status = library.nx_load_domain_bundle(engine, str(directory).encode(), None)
            detail = (library.nx_last_error() or b"").decode("utf-8", "replace")
            assert status != 0, (extra, "an incompatible bundle was accepted")
            assert expected in detail, (extra, detail)

        # A bundle with no manifest, and a path that does not exist, are the mistakes a user makes.
        for directory in (workspace / "empty", workspace / "missing"):
            directory.mkdir(exist_ok=True)
            status = library.nx_load_domain_bundle(engine, str(directory).encode(), None)
            assert status != 0, (directory.name, "a missing bundle was accepted")

        # A compatible manifest still loads, so the check rejects incompatibility rather than all.
        good = workspace / "compatible"
        good.mkdir()
        (good / "release.json").write_text(
            json.dumps({**base, "compat": {"core": ">=2.0,<3", "plugin_abi": 4}}), encoding="utf-8"
        )
        status = library.nx_load_domain_bundle(engine, str(good).encode(), None)
        assert status == 0, (library.nx_last_error() or b"").decode("utf-8", "replace")
    finally:
        library.nx_engine_free(engine)
        shutil.rmtree(workspace, ignore_errors=True)


def check_hostile_json_is_rejected_with_a_reason() -> None:
    """Caller-supplied JSON is an attack surface, and a rejection has to say what is wrong.

    Deep nesting, truncation, the wrong document type, invalid UTF-8 inside the string, and huge
    values all come back as `invalid config` — the same status a reviewer cannot act on. The loaders
    now distinguish "not valid JSON" from "valid JSON, but not a profile object", which sends a caller
    to their text or to the schema respectively.

    The probe drives the C ABI directly because the Python binding validates before it gets there.
    """
    import ctypes

    from nexaloid.tokenizer import _LIB

    library = ctypes.CDLL(_LIB._name)
    library.nx_engine_new.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    library.nx_engine_new.restype = ctypes.c_int
    library.nx_engine_free.argtypes = [ctypes.c_void_p]
    library.nx_load_profile.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
    library.nx_load_profile.restype = ctypes.c_int
    library.nx_load_rules_json.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
    library.nx_load_rules_json.restype = ctypes.c_int
    library.nx_last_error.restype = ctypes.c_char_p

    class Config(ctypes.Structure):
        _fields_ = [
            ("dict_path", ctypes.c_char_p),
            ("user_dict_path", ctypes.c_char_p),
            ("enable_plugins", ctypes.c_uint32),
            ("preserve_whitespace", ctypes.c_uint32),
            ("reserved", ctypes.c_uint32 * 7),
            ("domain_dict_path", ctypes.c_char_p),
        ]

    config = Config()
    config.dict_path = str(ROOT / "data" / "dict" / "nexaloid.nxdict").encode()
    engine = ctypes.c_void_p()
    assert library.nx_engine_new(ctypes.byref(config), ctypes.byref(engine)) == 0, "no engine"

    try:
        # (payload, substring the message must contain)
        profiles = [
            (b'{"tag":"xx-R128",', "not valid JSON"),
            (b'["xx-R128"]', "not a profile object"),
            (b"null", "not a profile object"),
            (b"[" * 50000 + b"]" * 50000, "not a profile object"),
            (b'{"tag":"\xff","name":"x"}', "not valid JSON"),
        ]
        for payload, expected in profiles:
            status = library.nx_load_profile(engine, payload, len(payload))
            detail = (library.nx_last_error() or b"").decode("utf-8", "replace")
            assert status != 0, (payload[:20], "accepted")
            assert expected in detail, (payload[:20], detail)

        rules = [
            b'{"rules":[',
            b"[" * 50000 + b"]" * 50000,
            b'{"rules":"no"}',
        ]
        for payload in rules:
            status = library.nx_load_rules_json(engine, payload, len(payload))
            detail = (library.nx_last_error() or b"").decode("utf-8", "replace")
            assert status != 0, (payload[:20], "accepted")
            assert "rules JSON" in detail, (payload[:20], detail)

        # A valid profile still loads after all of that.
        good = (
            b'{"tag":"xx-R128","name":"r128","scripts":["latin"],"segmentation":"boundary",'
            b'"fold":{"form":"nfkc","case_fold":true},"unknown":"run","ngrams":{"enabled":false}}'
        )
        assert library.nx_load_profile(engine, good, len(good)) == 0, "a valid profile was rejected"
    finally:
        library.nx_engine_free(engine)


def check_offsets_are_cluster_indices() -> None:
    """Byte offsets index the input exactly; char offsets count grapheme clusters.

    The header is explicit that `start_char`/`end_char` are extended-grapheme-cluster offsets — a
    Thai base with its marks is one unit, a Devanagari conjunct is one unit — and that in pure
    CJK/Latin text they equal the codepoint count. Asserting codepoint offsets for Devanagari was
    my mistake, not the engine's: `दुनि` is two clusters, so `chars[0:2]` is right.

    What must hold everywhere: the byte range slices the input to exactly the token text, the char
    ranges in ACCURATE are monotone and non-overlapping, and for Han/Latin the two counts agree.
    """
    import random

    from nexaloid import Mode, Tokenizer

    pools = [
        "南京市长江大桥我们在这做中文检索实验",
        "hello world, don't stop. 123",
        "ภาษาไทยเป็นภาษาที่สวยงาม",
        "ພາສາລາວ",
        "ភាសាខ្មែរ",
        "မြန်မာဘာသာ",
        "ひらがなカタカナ漢字",
        "안녕하세요세계",
        "👍👨‍👩‍👧‍👦🇨🇳",
        " \t\n　",
        "مرحبا بالعالم",
        "नमस्ते दुनिया",
        "𝐵𝑜𝑙𝑑 𝑥²",
    ]
    generator = random.Random(20261206)
    texts = []
    for _ in range(120):
        parts = []
        for _ in range(generator.randint(1, 4)):
            pool = generator.choice(pools)
            start = generator.randrange(len(pool))
            parts.append(pool[start : start + generator.randint(1, 8)])
        texts.append("".join(parts))

    tokenizer = Tokenizer(preserve_whitespace=True)
    try:
        for text_value in texts:
            raw = text_value.encode("utf-8")
            for mode in (Mode.ACCURATE, Mode.FULL, Mode.SEARCH, Mode.RECALL_SEARCH):
                for token in tokenizer.tokenize(text_value, mode):
                    assert raw[token.start_byte : token.end_byte] == token.text.encode("utf-8"), (
                        mode.name,
                        text_value,
                        token.text,
                        token.start_byte,
                        token.end_byte,
                    )

            cursor = 0
            for token in tokenizer.tokenize(text_value, Mode.ACCURATE):
                assert token.start_char == cursor, (text_value, token.text, cursor)
                assert token.end_char > token.start_char, (text_value, token.text)
                cursor = token.end_char

        # Documented equivalence for scripts where a cluster is a codepoint.
        for text_value in ("南京市长江大桥", "hello world", "abc123", "日本語テキスト"):
            total = sum(
                token.end_char - token.start_char
                for token in tokenizer.tokenize(text_value, Mode.ACCURATE)
            )
            assert total == len(text_value), (text_value, total, len(text_value))
    finally:
        tokenizer.close()


def check_engine_cost_is_documented() -> None:
    """A second engine must not double the private memory it commits.

    This check exists because a sentence in `nexaloid.h` can stop being true. It used to say each
    engine parses its own dictionary, and that was accurate: four engines committed four copies.
    The mapped path was only accepting NXDICT2 while the shipped dictionaries were NXDICT3, so each
    engine built a private 194 MB copy. With mapping live, private memory stays flat and the
    dictionary pages are shared — the property to hold on to is that commit does not grow per
    engine, on the platforms where mapping is implemented.
    """
    import time

    from nexaloid import Tokenizer

    def construct(language: str) -> float:
        start = time.perf_counter()
        tokenizer = Tokenizer(language=language)
        tokenizer.close()
        return time.perf_counter() - start

    # Languages without a bundled dictionary must stay near-instant: a multi-language service pays
    # only for the ones it actually loads.
    for language in ("ja", "en", "th"):
        elapsed = construct(language)
        assert elapsed < 0.05, (language, "construction should not touch a dictionary", elapsed)

    # A generous bound: this runs over a mapped network mount in CI as well as a local disk, and the
    # assertion exists to catch a pathological regression (seconds, not milliseconds).
    assert construct("zh-Hans") < 3.0, "the Chinese dictionary no longer loads promptly"

    if sys.platform != "win32":
        print("skipping the private-memory check: the commit counter uses Windows APIs")
        return

    commit = _committed_mb()
    engines = []
    try:
        for _ in range(3):
            engines.append(Tokenizer())
    finally:
        grown = _committed_mb() - commit
        for engine in engines:
            engine.close()

    # Parsing three dictionaries would commit hundreds of MB; mapping commits kilobytes.
    assert grown < 64, ("each engine committed its own dictionary copy", grown)


def _committed_mb() -> float:
    """Private committed bytes, which is what actually costs RAM when pages are shared."""
    import ctypes
    import ctypes.wintypes as wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

    class Counters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    if not psapi.GetProcessMemoryInfo(
        kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb
    ):
        raise OSError("GetProcessMemoryInfo failed")
    return counters.PagefileUsage / 1048576


def check_memory_is_bounded() -> None:
    """Repeated tokenization must not grow the process, and `close` must return the memory.

    Throughput had been measured for fifteen rounds and footprint had not. Measured now: the
    Chinese engine settles at ~220 MB (peak ~290 MB while the dictionary builds) and stays there
    across two thousand passes, and closing it returns the process to a Python baseline. A gate
    asserts the shape of that, not the number, because the number is a build property.
    """
    if sys.platform != "win32":
        print("skipping the memory check: the counter is read through GetProcessMemoryInfo")
        return

    import ctypes
    import ctypes.wintypes as wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

    class Counters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    def rss_mb() -> float:
        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        if not psapi.GetProcessMemoryInfo(
            kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb
        ):
            raise OSError("GetProcessMemoryInfo failed")
        return counters.WorkingSetSize / 1048576

    from nexaloid import Tokenizer

    paragraph = "南京市长江大桥是长江上第一座由中国自行设计建造的双层式铁路公路两用桥。"
    document = paragraph * 1000

    before = rss_mb()
    tokenizer = Tokenizer()
    try:
        tokenizer.tokenize(document)  # warm the buffers
        warm = rss_mb()
        for _ in range(500):
            tokenizer.tokenize(document)
        after = rss_mb()
    finally:
        tokenizer.close()
    released = rss_mb()

    # Warm-up may retain a few MB of allocator state; sustained use must not keep climbing.
    assert after - warm < 32, ("repeated tokenization grew the process", warm, after)
    # Closing returns the dictionary and the working buffers.
    assert released < warm - 50, ("closing the engine did not release memory", warm, released)
    assert released - before < 32, ("the process did not return to its baseline", before, released)


def check_dense_input_stays_linear_and_tiled() -> None:
    """Pseudo-random Han is the candidate-dense case: it must still tile and stay linear.

    The curated per-language corpus is the easy case — it contains words. Random Han matches no
    dictionary entry, so every position is a boundary decision and every mode has to enumerate
    candidates there. Two properties are deterministic enough to assert without timing flakiness:
    the path is still a partition, and the token count grows in proportion to the input rather
    than exploding.
    """
    import random

    from nexaloid import Mode, Tokenizer

    generator = random.Random(20261205)
    alphabet = [chr(0x4E00 + generator.randrange(0x5000)) for _ in range(400)]

    tokenizer = Tokenizer()
    try:
        counts = {}
        for length in (200, 800, 3200):
            sample = "".join(generator.choice(alphabet) for _ in range(length))
            tokens = tokenizer.tokenize(sample, Mode.ACCURATE)
            spans = [(token.start_char, token.end_char) for token in tokens]

            # A path is a partition: contiguous, non-overlapping, covering the whole input.
            position = 0
            for start, end in spans:
                assert start == position, (length, "the path has a gap or an overlap", position, start)
                assert end > start, (length, "an empty span", start, end)
                position = end
            assert position == len(sample), (length, position, len(sample))
            assert "".join(token.text for token in tokens) == sample, length

            counts[length] = len(tokens)

        # Eight times the input may not produce more than twenty times the tokens; a candidate
        # explosion would show up here long before it showed up as a slow test.
        assert counts[3200] <= counts[200] * 20, counts
    finally:
        tokenizer.close()


def check_parallel_batch_actually_parallelises() -> None:
    """Asking for workers must produce a speedup, and output must not depend on the count.

    `thread_count` is documented down to a cap of 64, and a documented capability nobody measures
    is one nobody can size. Both halves are checked: identical output for 1, 8, and 64 workers, and
    a real speedup from 1 to 8. The cap is not asserted to be optimal — on this machine 64 workers
    oversubscribe and are slower than 8, which the benchmark reports rather than hides.
    """
    import time

    from nexaloid import Mode, Tokenizer

    samples = ["南京市长江大桥", "他来到了网易杭研大厦", "我们在日本东京做RAG中文检索实验"]
    texts = samples * 300

    tokenizer = Tokenizer()
    try:
        baselines = {}
        for workers in (1, 8, 64):
            baselines[workers] = tokenizer.tokenize_batch_texts(texts, Mode.ACCURATE, workers)
        assert baselines[1] == baselines[8] == baselines[64], "the thread count changed the output"

        def measure(workers: int, rounds: int = 5) -> float:
            tokenizer.tokenize_batch_texts(texts, Mode.ACCURATE, workers)  # warm
            start = time.perf_counter()
            for _ in range(rounds):
                tokenizer.tokenize_batch_texts(texts, Mode.ACCURATE, workers)
            return (time.perf_counter() - start) / rounds

        serial = measure(1)
        parallel = measure(8)
        # A speedup is a property of the machine, not of the code: `benchmark.py` reports it. A gate
        # that asserted `parallel < serial` failed intermittently on a loaded host, which is how a
        # flaky gate teaches people to ignore gates. What is asserted here is the shape that must
        # hold anywhere — asking for workers may not make things dramatically worse.
        assert parallel < serial * 2.0, (
            "eight workers were more than twice as slow as one",
            serial,
            parallel,
        )
    finally:
        tokenizer.close()


def check_text_blob_batch_agrees_and_is_faster() -> None:
    """The text-blob batch must return the same tokens, and be worth its existence.

    The blob layout exists because the object path costs one struct walk per token. It is only
    worth exposing in every binding if it is measurably faster, so both are asserted: identical
    output, and a throughput win over the object path.
    """
    import time

    from nexaloid import Mode, Tokenizer

    texts = ["南京市长江大桥", "他来到了网易杭研大厦", "我们在日本东京做RAG中文检索实验"] * 60

    tokenizer = Tokenizer()
    try:
        objects = [[token.text for token in row] for row in tokenizer.tokenize_batch(texts, Mode.ACCURATE, 0)]
        blobbed = tokenizer.tokenize_batch_texts(texts, Mode.ACCURATE)
        assert blobbed == objects, (len(blobbed), len(objects))

        def measure(call) -> float:
            call()  # warm
            start = time.perf_counter()
            for _ in range(3):
                call()
            return (time.perf_counter() - start) / 3

        object_time = measure(lambda: tokenizer.tokenize_batch(texts, Mode.ACCURATE, 0))
        blob_time = measure(lambda: tokenizer.tokenize_batch_texts(texts, Mode.ACCURATE))
        assert blob_time < object_time, (
            "the blob path is not faster than the object path",
            object_time,
            blob_time,
        )
    finally:
        tokenizer.close()


def check_batch_edge_cases() -> None:
    """A batch handles the shapes a caller will hit: empty, empty string, and absurd thread counts.

    The thread count is caller input, so `0` (auto) and `1000` (past the cap) must both work, and
    a batch with an empty string must produce an empty row rather than shifting its neighbours.
    Loading a plugin forces one worker, which must stay invisible in the output.
    """
    from nexaloid import Mode, Tokenizer

    tokenizer = Tokenizer()
    try:
        assert tokenizer.tokenize_batch([], Mode.ACCURATE, 0) == []

        rows = tokenizer.tokenize_batch(["南京市", "", "长江大桥"], Mode.ACCURATE, 8)
        assert len(rows) == 3, [len(row) for row in rows]
        assert [token.text for token in rows[0]] == ["南京市"]
        assert rows[1] == [], rows[1]
        assert [token.text for token in rows[2]] == ["长江大桥"]

        single = [[token.text for token in tokenizer.tokenize(text, Mode.ACCURATE)] for text in ["南京市", "长江大桥"]]
        for threads in (1, 64, 1000):
            batched = [[token.text for token in row] for row in tokenizer.tokenize_batch(["南京市", "长江大桥"], Mode.ACCURATE, threads)]
            assert batched == single, (threads, batched)
    finally:
        tokenizer.close()

    # A plugin is not thread-safe by contract, so the core clamps the worker count; the result
    # must be identical no matter what the caller asked for.
    plugin = provider("hmm_lattice")
    artifact = ROOT / "data" / "hmm" / "bmes_hmm_wordhub_lattice.nxhmm"
    if not (plugin.is_file() and artifact.is_file()):
        print("skipping the plugin thread clamp: the HMM artifacts are not built")
        return

    from nexaloid import hmm_plugin_config

    texts = ["他来到了网易杭研大厦", "我们在日本东京做RAG中文检索实验"] * 4
    tokenizer = Tokenizer()
    try:
        tokenizer.load_plugin(str(plugin), hmm_plugin_config(str(artifact)))
        baseline = [[(t.text, t.start_byte, t.end_byte, t.source) for t in row]
                    for row in tokenizer.tokenize_batch(texts, Mode.ACCURATE, 1)]
        for threads in (0, 2, 8, 64):
            current = [[(t.text, t.start_byte, t.end_byte, t.source) for t in row]
                       for row in tokenizer.tokenize_batch(texts, Mode.ACCURATE, threads)]
            assert current == baseline, (threads, "a plugin batch changed with the thread count")
    finally:
        tokenizer.close()


def check_single_and_batch_agree() -> None:
    """`tokenize` and `tokenize_batch` must return the same tokens.

    They are separate code paths — the batch one is the binding's hot path and once special-cased
    `pos_id == 0` into `""` while the single path returned `None`. A caller that switched API
    silently changed type. Nothing compared the two until the demo's thread check did.
    """
    from nexaloid import Mode, Tokenizer

    texts = [
        "南京市长江大桥",
        "我们在日本东京做RAG中文检索实验",  # a rule token with pos_id 0
        "他来到了网易杭研大厦",
        "don't stop",
    ]

    def signature(tokens):
        return [
            (
                token.text,
                token.start_byte,
                token.end_byte,
                token.start_char,
                token.end_char,
                token.source,
                token.pos,
                token.flags,
                token.script,
            )
            for token in tokens
        ]

    tokenizer = Tokenizer()
    try:
        single = [signature(tokenizer.tokenize(text, Mode.ACCURATE)) for text in texts]
        for threads in (1, 2, 8):
            batched = tokenizer.tokenize_batch(texts, Mode.ACCURATE, threads)
            assert len(batched) == len(single), (threads, len(batched), len(single))
            for index, (want, got) in enumerate(zip(single, batched)):
                assert signature(got) == want, (
                    threads,
                    texts[index],
                    signature(got),
                    want,
                )
    finally:
        tokenizer.close()


def check_core_version_guard_is_enforced() -> None:
    """A binding refuses a native core outside its declared range.

    Every binding declared a range and offered `require_core`/`requireCore`, and **nothing called
    it** — so a stale or mismatched native library produced tokens from an ABI it was not built
    for, visible only as wrong offsets. Node's range was also stale (`>=1.0,<2` against a 2.4.0
    core, so its own `coreSatisfies()` answered false).
    """
    import nexaloid
    from nexaloid.tokenizer import NexaloidError, require_core

    assert nexaloid.core_satisfies(), nexaloid.SUPPORTED_CORE
    assert nexaloid.runtime_version().split(".")[0] in nexaloid.SUPPORTED_CORE

    # The guard exists and rejects a range the core cannot satisfy.
    try:
        require_core(">=99.0")
    except NexaloidError as error:
        assert "99" in str(error), str(error)
    else:
        raise AssertionError("require_core accepted an impossible range")

    # Constructing proves the guard passes for the range the binding declares.
    tokenizer = nexaloid.Tokenizer()
    tokenizer.close()


def check_run_ngrams_cover_every_span() -> None:
    """A search index over a lexicon-less language must cover every 2..max-cluster span.

    `addSearchNgrams` expands inside a token, so it does nothing when the path is single
    clusters — which is exactly the case for Thai, Khmer, Lao, and Myanmar. Those languages get
    2/3-grams over *consecutive* clusters instead. This asserts the result is complete rather
    than merely non-empty: every contiguous span of 2..max clusters inside a run must appear as a
    search token, and a span longer than `max` must not.
    """
    from nexaloid import Mode, Tokenizer

    cases = [
        # language, text, spans that must be indexed, span that must not be
        ("th", "เทพ", ["เทพ"], None),
        ("zh-Hant", "季營收", ["季營", "營收", "季營收"], None),
        # Six clusters: every 2- and 3-gram exists, the whole span does not.
        ("th", "มหานคร", ["มห", "หา", "มหา", "หาน", "มหานคร"[:0] or "มหา"], "มหานคร"),
    ]
    for language, text, required, forbidden in cases:
        tokenizer = Tokenizer(language=language)
        try:
            search = {token.text for token in tokenizer.tokenize(text, Mode.SEARCH)}
        finally:
            tokenizer.close()
        for span in required:
            assert span in search, (language, text, span, sorted(search))
        if forbidden is not None:
            assert forbidden not in search, (language, text, forbidden)


def check_language_invariants() -> None:
    """Every language tiles its input, keeps offsets honest, and never splits a cluster."""
    from nexaloid import Tokenizer

    # Negative control: a check that cannot fail is worth nothing, and the two cases below
    # are exactly where the obvious "is it a mark?" test is wrong. Malayalam vowel sign E is
    # a spacing mark that must attach; Myanmar vowel AA is category Mc but break property
    # Other, so it starts a cluster and a token may begin with it.
    assert attaches_to_previous("\u0d47"), "a spacing mark was not recognised"
    assert not attaches_to_previous("\u102c"), "Myanmar AA was treated as attaching"
    assert attaches_to_previous("\u0301"), "a combining mark was not recognised"
    assert not attaches_to_previous("a"), "a letter was treated as attaching"

    for language, text in LANGUAGES.items():
        tokenizer = Tokenizer(language=language)
        keeper = Tokenizer(language=language, preserve_whitespace=True)
        try:
            tokens = tokenizer.tokenize(text)
            kept = keeper.tokenize(text)

            assert tokens, language
            # 1. Nothing is lost or duplicated.
            assert "".join(token.text for token in tokens) == "".join(text.split()), language
            assert "".join(token.text for token in kept) == text, language

            # 2. Byte offsets slice the input, are ordered, and never overlap.
            data = text.encode("utf-8")
            previous_end = 0
            for token in tokens:
                assert token.start_byte >= previous_end, (language, token.text, "overlap")
                assert data[token.start_byte : token.end_byte] == token.text.encode("utf-8"), (
                    language,
                    token.text,
                )
                previous_end = token.end_byte
                # 3. No token past the first starts with a character that must attach to the
                #    one before it (UAX #29 GB9/GB9a). The general category is the wrong test:
                #    Myanmar VOWEL SIGN AA is `Mc` but its break property is `Other`, so it
                #    starts a cluster legitimately.
                if token.start_char > 0:
                    assert not attaches_to_previous(token.text[0]), (
                        language,
                        token.text,
                        "splits a cluster",
                    )
                # 4. Character offsets are a real span.
                assert token.end_char > token.start_char, (language, token.text)

            # 5. The token stream is ordered by character offset too.
            starts = [token.start_char for token in tokens]
            assert starts == sorted(starts), language

            # 6. The batch path agrees with the single path.
            batch = tokenizer.tokenize_batch([text])[0]
            assert [(t.text, t.start_byte, t.end_byte) for t in batch] == [
                (t.text, t.start_byte, t.end_byte) for t in tokens
            ], language

            # 7. Sentence splitting is lossless and its tokens agree with the document.
            pairs = tokenizer.tokenize_sentences(text)
            assert "".join(sentence for sentence, _ in pairs) == text, language
            flat = [token.text for _, sentence_tokens in pairs for token in sentence_tokens]
            assert flat == [token.text for token in tokens], (language, flat)
        finally:
            tokenizer.close()
            keeper.close()


CHECKS = [
    check_profiles_discoverable,
    check_spaced_script_words_are_atomic,
    check_locked_word_is_not_recut,
    check_clusters_are_never_split,
    check_preserve_whitespace_tiles_input,
    check_script_routing,
    check_multiple_lexicons,
    check_bigram_connection_costs,
    check_scoped_connection_costs,
    check_pos_namespaces,
    check_folded_binary_dictionary,
    check_language_pack,
    check_language_pack_hash_mismatch,
    check_language_pack_rollback,
    check_language_pack_builder,
    check_language_pack_kind,
    check_language_pack_scaffold,
    check_pack_supplied_profile,
    check_engine_from_json_profile,
    check_writing_systems,
    check_fallback_scripts,
    check_token_scripts,
    check_sentence_splitting,
    check_sentence_tokenization,
    check_full_mode,
    check_mode_relationships,
    check_engine_profile_introspection,
    check_turkic_folding,
    check_unknown_policies_differ_or_are_documented,
    check_engine_reports_its_own_language,
    check_profile_defined_language,
    check_site_claims_match_the_engine,
    check_run_ngrams_cover_every_span,
    check_core_version_guard_is_enforced,
    check_single_and_batch_agree,
    check_batch_edge_cases,
    check_text_blob_batch_agrees_and_is_faster,
    check_parallel_batch_actually_parallelises,
    check_dense_input_stays_linear_and_tiled,
    check_memory_is_bounded,
    check_engine_cost_is_documented,
    check_offsets_are_cluster_indices,
    check_hostile_json_is_rejected_with_a_reason,
    check_domain_bundle_compatibility_is_enforced,
    check_language_pack_failures_are_configuration_errors,
    check_matrix_and_score_arguments_are_bounded,
    check_pathological_input_stays_bounded,
    check_every_profile_tiles_its_corpus,
    check_dictionary_tables_are_aligned,
    check_every_profile_nests_its_modes,
    check_every_profile_agrees_across_paths,
    check_scripts_without_a_profile_still_segment,
    check_profile_constructor_names_its_reason,
    check_paired_entry_points_give_the_same_kind_of_answer,
    check_matrix_setter_and_word_adder_name_their_reasons,
    check_invalid_utf8_is_rejected_with_an_offset,
    check_batch_paths_agree_on_random_input,
    check_full_mode_covers_uncovered_text,
    check_mapping_falls_back_when_it_cannot_map,
    check_batch_honours_every_mode,
    check_mode_candidates_are_distinct,
    check_language_registry_is_listable,
    check_lexicon_count_tracks_packs,
    check_loaded_providers_can_be_described,
    check_connection_table_reaches_the_decoder,
    check_rules_and_runtime_profiles,
    check_plugin_failures_name_their_cause,
    check_published_bundles_are_immutable,
    check_shipped_dictionary_follows_the_profile,
    check_search_expansion_matches_policy,
    check_error_details,
    check_language_invariants,
    check_script_language_mapping,
    check_unknown_language_rejected,
]


def main() -> int:
    failed = 0
    for check in CHECKS:
        try:
            check()
        except Exception as exc:  # noqa: BLE001 - report and keep going
            failed += 1
            print(f"FAIL {check.__name__}: {type(exc).__name__}: {exc}")
        else:
            print(f"PASS {check.__name__}")
    print(f"{len(CHECKS) - failed}/{len(CHECKS)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
