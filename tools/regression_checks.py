from __future__ import annotations

import os
import subprocess
import sys
import hashlib
import json
import tempfile
import threading
import time
import warnings
from importlib import metadata
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if sys.platform == "win32":
    os.environ.setdefault("NEXALOID_LIB", str(ROOT / "core" / "zig-out" / "bin" / "nexaloid.dll"))
elif sys.platform == "darwin":
    os.environ.setdefault("NEXALOID_LIB", str(ROOT / "core" / "zig-out" / "lib" / "libnexaloid.dylib"))
else:
    os.environ.setdefault("NEXALOID_LIB", str(ROOT / "core" / "zig-out" / "lib" / "libnexaloid.so"))

PY_SRC = ROOT / "bindings" / "python" / "src"
if str(PY_SRC) not in sys.path:
    sys.path.insert(0, str(PY_SRC))
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from nexaloid import Mode, Tokenizer  # noqa: E402
import nexaloid.compat_jieba as compat_jieba  # noqa: E402
import nexaloid.tokenizer as tokenizer_module  # noqa: E402
from nexaloid.tokenizer import _resolve_dict_path, _resolve_domain_dict_path  # noqa: E402
from nexaloid.tokenizer import NexaloidError  # noqa: E402
from check_hmm_artifact import main as check_hmm_artifact_main  # noqa: E402
from check_multilingual import main as multilingual_main  # noqa: E402
from hmm_score_audit import main as hmm_score_audit_main  # noqa: E402
from nxdict_builder import MAX_LINE_BYTES, build as build_nxdict, read_rows as read_nxdict_rows  # noqa: E402
from plugin_integration_checks import build_hmm_plugin, hmm_plugin_name, main as plugin_integration_main  # noqa: E402
from rule_audit import main as rule_audit_main  # noqa: E402


def expect_error(fn, text: str) -> None:
    try:
        fn()
    except Exception as exc:
        if text in str(exc):
            return
        raise AssertionError(f"expected {text!r}, got {exc!r}") from exc
    raise AssertionError(f"expected error containing {text!r}")


def assert_token_coverage(text: str, tokens) -> None:
    cursor = 0
    raw = text.encode("utf-8")
    for token in tokens:
        if token.start_byte < cursor:
            raise AssertionError(f"overlapping token at byte {token.start_byte}")
        if raw[cursor : token.start_byte].decode("utf-8").strip():
            raise AssertionError(f"uncovered span: {raw[cursor:token.start_byte]!r}")
        cursor = token.end_byte
    if raw[cursor:].decode("utf-8").strip():
        raise AssertionError(f"uncovered tail: {raw[cursor:]!r}")


class Skipped(Exception):
    """The check cannot run here, and says what is missing.

    A skip is printed and not counted, which is the difference between "this environment lacks the
    artefact" and "the gate passed". CI runs a fresh clone with no staged natives and no sibling
    domain repositories, so the gates that need them are skipped there and enforced on a machine that
    has them.
    """


def check_python_close_guard() -> None:
    tokenizer = Tokenizer()
    tokenizer.close()
    expect_error(lambda: tokenizer.tokenize("南京市长江大桥"), "closed")
    expect_error(lambda: tokenizer.add_word("测试"), "closed")
    expect_error(lambda: tokenizer.load_userdict("missing.tsv"), "closed")


def check_python_constructor_cleanup() -> None:
    original_apply = Tokenizer._apply_custom_rules
    original_free = tokenizer_module._LIB.nx_engine_free
    freed = []

    def fail_rules(self, engine):
        del self, engine
        raise RuntimeError("injected rule failure")

    def track_free(engine):
        freed.append(engine.value)
        original_free(engine)

    Tokenizer._apply_custom_rules = fail_rules
    tokenizer_module._LIB.nx_engine_free = track_free
    try:
        expect_error(Tokenizer, "injected rule failure")
        assert len(freed) == 1 and freed[0] is not None
    finally:
        Tokenizer._apply_custom_rules = original_apply
        tokenizer_module._LIB.nx_engine_free = original_free


def check_python_callback_exception_propagation() -> None:
    original_token = tokenizer_module.Token

    class CallbackFailure(RuntimeError):
        pass

    # The binding constructs tokens positionally (ten fields, no keywords) because that is
    # measurably cheaper per token, so a stand-in must accept both forms. What this check
    # exercises is exception propagation out of the conversion loop, not the call shape.
    def fail_token(*args, **kwargs):
        del args, kwargs
        raise CallbackFailure("injected callback failure")

    tokenizer = Tokenizer()
    tokenizer_module.Token = fail_token
    try:
        expect_error(lambda: tokenizer.tokenize("南京市长江大桥"), "injected callback failure")
        expect_error(
            lambda: tokenizer.tokenize_batch(["南京市长江大桥"], thread_count=1),
            "injected callback failure",
        )
    finally:
        tokenizer_module.Token = original_token
        tokenizer.close()


def check_python_concurrent_close() -> None:
    tokenizer = Tokenizer()
    start = threading.Barrier(9)
    unexpected = []

    def tokenize_worker() -> None:
        start.wait()
        for _ in range(25):
            try:
                tokenizer.tokenize("南京市长江大桥")
            except NexaloidError as exc:
                if "closed" not in str(exc):
                    unexpected.append(exc)
                return
            except BaseException as exc:
                unexpected.append(exc)
                return

    threads = [threading.Thread(target=tokenize_worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    start.wait()
    tokenizer.close()
    for thread in threads:
        thread.join()
    assert not unexpected, unexpected


def check_missing_dict_path() -> None:
    """A dict_path typo must raise, not produce an engine with no lexicon.

    The engine used to accept the path and silently drop it, so `Tokenizer(dict_path=".../typo")`
    returned one token per character with no error at all.
    """
    with tempfile.TemporaryDirectory() as tmp:
        missing = Path(tmp) / "no-such-dict.nxdict"
        try:
            Tokenizer(dict_path=missing)
        except FileNotFoundError as error:
            message = str(error)
            assert str(missing) in message, message
            assert "NEXALOID_DATA_DIR" in message or "nexaloid-data" in message, message
        else:
            raise AssertionError("Tokenizer accepted a missing dict_path")
        empty = Path(tmp) / "empty.nxdict"
        empty.write_bytes(b"")
        # An existing file with no words stays legitimate: mapping is an optimisation, packs and
        # plugins can fill the lexicon later, and check_mapping_falls_back_when_it_cannot_map
        # relies on this. The fatal mistake is the missing path above.
        tokenizer = Tokenizer(dict_path=empty)
        try:
            assert [token.text for token in tokenizer.tokenize("南京市")] == ["南", "京", "市"]
        finally:
            tokenizer.close()
        # A file that declares an NXDICT header but is truncated is a configuration error, not an
        # empty engine.
        broken = Path(tmp) / "broken.nxdict"
        broken.write_bytes(b"NXDICT3\x00" + b"\x02\x01" + b"\xff" * 4)
        try:
            Tokenizer(dict_path=broken)
        except Exception:  # noqa: BLE001 - the status is what matters
            pass
        else:
            raise AssertionError("Tokenizer accepted a truncated binary dictionary")


def check_domain_dict_path_guard() -> None:
    old_root = os.environ.get("NEXALOID_DOMAIN_DICT_DIR")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            finance = root / "finance.tsv"
            finance.write_text("金融词\t10\n", encoding="utf-8")
            os.environ["NEXALOID_DOMAIN_DICT_DIR"] = str(root)
            assert _resolve_domain_dict_path("finance") == finance.resolve()
            tokenizer = Tokenizer(domain="finance")
            try:
                tagged = tokenizer.tokenize("金融词")
                assert len(tagged) == 1 and tagged[0].source == "domain_dict", tagged
            finally:
                tokenizer.close()
            for value in ("../outside", "nested/name", "x" * 65, ""):
                expect_error(lambda value=value: _resolve_domain_dict_path(value), "domain")
    finally:
        if old_root is None:
            os.environ.pop("NEXALOID_DOMAIN_DICT_DIR", None)
        else:
            os.environ["NEXALOID_DOMAIN_DICT_DIR"] = old_root


def check_cli_smoke() -> None:
    """`python -m nexaloid` tokenizes, reports a missing dictionary on one line, and has --doctor.

    The CLI is shipped surface: it must work from a bare interpreter with nothing but PYTHONPATH,
    and it must not answer a bad path with a traceback.
    """
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PY_SRC)

    def run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "nexaloid", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            cwd=str(ROOT),
        )

    good = run("南京市长江大桥")
    assert good.returncode == 0, good.stderr[-500:]
    assert good.stdout.strip() == "南京市 长江大桥", good.stdout

    doctor = run("--doctor")
    assert doctor.returncode == 0, doctor.stderr[-500:]
    assert "native runtime" in doctor.stdout and "profiles" in doctor.stdout, doctor.stdout[:300]

    bad = run("--dict", "no/such/dictionary.nxdict", "南京市")
    assert bad.returncode == 1, (bad.returncode, bad.stderr[-300:])
    assert "dictionary not found" in bad.stderr, bad.stderr[-300:]
    assert "Traceback" not in bad.stderr, bad.stderr[-300:]


def check_python_core_declaration() -> None:
    """The package must accept the runtime it ships with.

    The binding declares SUPPORTED_CORE and the native library reports its own version; moving one
    without the other produced a wheel whose own `core_satisfies()` returned False. Compare them
    here instead of waiting for a user to hit the refusal.
    """
    from nexaloid import SUPPORTED_CORE, core_satisfies, runtime_version

    version = runtime_version()
    assert version, "runtime_version() returned nothing"
    assert core_satisfies(SUPPORTED_CORE), (
        f"package declares {SUPPORTED_CORE!r} but the runtime reports {version!r}"
    )


def check_python_hmm_default_off() -> None:
    old_plugin = os.environ.get("NEXALOID_HMM_PLUGIN")
    os.environ["NEXALOID_HMM_PLUGIN"] = str(ROOT / "missing_hmm_plugin.so")
    tokenizer = Tokenizer()
    try:
        assert tokenizer.lcut("小明硕士毕业") == tokenizer.lcut("小明硕士毕业", HMM=False)
        assert "小明" not in list(tokenizer.cut_for_search("小明硕士毕业"))
    finally:
        tokenizer.close()
        if old_plugin is None:
            os.environ.pop("NEXALOID_HMM_PLUGIN", None)
        else:
            os.environ["NEXALOID_HMM_PLUGIN"] = old_plugin


def check_jieba_unsupported_options() -> None:
    expect_error(lambda: compat_jieba.lcut("南京市长江大桥", use_paddle=True), "use_paddle=True")
    tokenizer = Tokenizer()
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            tokenizer.add_word("测试专名", tag="nz")
        assert len(caught) == 1 and "tag is ignored" in str(caught[0].message)
    finally:
        tokenizer.close()


def check_invalid_mode() -> None:
    tokenizer = Tokenizer()
    try:
        expect_error(lambda: tokenizer.tokenize("南京市长江大桥", 99), "invalid config")
    finally:
        tokenizer.close()


def check_nxdict_userdict() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        tsv = tmp_path / "user.tsv"
        nxdict = tmp_path / "user.nxdict"
        tsv.write_text("火星基地\t50\n", encoding="utf-8")
        build_nxdict(tsv, nxdict)

        # An empty lexicon, not an absent path: the runtime refuses a missing dictionary now.
        empty = tmp_path / "empty.tsv"
        empty.write_text("# deliberately no base words\n", encoding="utf-8")
        tokenizer = Tokenizer(dict_path=empty)
        try:
            tokenizer.load_userdict(nxdict)
            assert tokenizer.lcut("火星基地", HMM=False) == ["火星基地"]
        finally:
            tokenizer.close()


def check_del_word_falls_back() -> None:
    tokenizer = Tokenizer()
    try:
        tokenizer.add_word("火山知识库", freq=1000000)
        tokenizer.del_word("火山知识库")
        assert tokenizer.lcut("A火山知识库B", HMM=False) == ["A", "火山", "知识库", "B"]
    finally:
        tokenizer.close()


def check_del_word_base_falls_back() -> None:
    tokenizer = Tokenizer()
    try:
        tokenizer.del_word("火山")
        tokens = tokenizer.tokenize("A火山B")
        assert [token.text for token in tokens] == ["A", "火山", "B"]
        assert_token_coverage("A火山B", tokens)

        tokenizer.del_word("南京市")
        tokens = tokenizer.tokenize("A南京市B")
        assert [token.text for token in tokens] == ["A", "南京市", "B"]
        assert_token_coverage("A南京市B", tokens)
    finally:
        tokenizer.close()


def check_token_coverage() -> None:
    tokenizer = Tokenizer()
    try:
        text = "ChatGPT-5.5 支持中文RAG检索。"
        assert_token_coverage(text, tokenizer.tokenize(text))
    finally:
        tokenizer.close()


def check_traditional_mixed_text() -> None:
    tokenizer = Tokenizer()
    try:
        assert tokenizer.lcut("臺灣使用者登入後，系統會顯示後臺數據。", HMM=False) == [
            "臺灣",
            "使用者",
            "登入",
            "後",
            "，",
            "系統",
            "會",
            "顯示",
            "後臺",
            "數據",
            "。",
        ]
        assert tokenizer.lcut("我們在日本東京做RAG中文檢索實驗", HMM=False) == [
            "我們",
            "在",
            "日本",
            "東京",
            "做",
            "RAG",
            "中文",
            "檢索",
            "實驗",
        ]
        assert tokenizer.lcut("這款Type-C轉HDMI2.1線支援4K輸出", HMM=False) == [
            "這款",
            "Type-C",
            "轉",
            "HDMI2.1",
            "線",
            "支援",
            "4K",
            "輸出",
        ]
        assert tokenizer.lcut("中級人民法院審理合同糾紛案件", HMM=False) == [
            "中級人民法院",
            "審理",
            "合同",
            "糾紛案件",
        ]
        assert tokenizer.lcut("註冊會計師查看資產負債表", HMM=False) == [
            "註冊會計師",
            "查看",
            "資產負債表",
        ]
        assert tokenizer.lcut("患者服用二甲雙胍500mg後血糖下降", HMM=False) == [
            "患者",
            "服用",
            "二甲雙胍",
            "500mg",
            "後",
            "血糖",
            "下降",
        ]
    finally:
        tokenizer.close()


def check_python_rule_config() -> None:
    tokenizer = Tokenizer(
        rule_config={
            "ascii_term": False,
            "custom_rules": [
                {
                    "name": "stock",
                    "kind": "prefixed_number",
                    "prefixes": ["SH"],
                    "digits": {"min": 6, "max": 6},
                    "score": 80,
                }
            ],
        }
    )
    try:
        tokens = tokenizer.tokenize("foo_bar-123")
        assert all(token.source != "rule" for token in tokens)
        assert "foo_bar-123" not in [token.text for token in tokens]
        assert "SH600519" in tokenizer.lcut("买SH600519", HMM=False)
        tokenizer.clear_rules()
        # Disabling the rule no longer splits the ASCII word: an alphanumeric run is
        # an atomic boundary unit now. What matters is that it stops being NX_SOURCE_RULE.
        cleared = [token for token in tokenizer.tokenize("买SH600519") if token.text == "SH600519"]
        assert cleared and cleared[0].source == "boundary", cleared
        tokenizer.load_rules_json(
            '{"version":1,"rules":[{"name":"sku","kind":"charset_span","charset":"A-Z0-9-_","min_len":4,"max_len":16,"score":60}]}'
        )
        assert "SKU-AB12" in tokenizer.lcut("买SKU-AB12", HMM=False)
    finally:
        tokenizer.close()


def check_adversarial_literal_sequence_bounded() -> None:
    parts = [{"charset": "a", "min": 1, "max": 40} for _ in range(20)]
    parts.append({"literal": "X"})
    tokenizer = Tokenizer(
        rule_config={
            "custom_rules": [
                {
                    "name": "adversarial",
                    "kind": "literal_sequence",
                    "boundary": "none",
                    "parts": parts,
                    "score": 10,
                }
            ]
        }
    )
    try:
        started = time.perf_counter()
        tokens = tokenizer.tokenize("a" * 40 + "Y")
        elapsed = time.perf_counter() - started
        assert all(not (token.source == "rule" and token.flags == 1) for token in tokens)
        assert elapsed < 1.0, f"adversarial literal_sequence took {elapsed:.3f}s"
        print(f"literal_sequence_adversarial_ms={elapsed * 1000:.3f}")
    finally:
        tokenizer.close()


def check_search_vs_recall_search() -> None:
    tokenizer = Tokenizer()
    try:
        search = [token.text for token in tokenizer.tokenize("研究生命起源", Mode.SEARCH)]
        recall = [token.text for token in tokenizer.tokenize("研究生命起源", Mode.RECALL_SEARCH)]
        assert "研究生" not in search
        assert "究生" not in search
        assert "研究生" in recall
    finally:
        tokenizer.close()


def check_whitespace_option() -> None:
    text = "中文 English\t混排\n第二行"
    tokenizer = Tokenizer()
    try:
        assert [token.text for token in tokenizer.tokenize(text)] == ["中文", "English", "混排", "第二行"]
    finally:
        tokenizer.close()

    tokenizer = Tokenizer(preserve_whitespace=True)
    try:
        assert [token.text for token in tokenizer.tokenize(text)] == ["中文", " ", "English", "\t", "混排", "\n", "第二行"]
        assert [token.text for token in tokenizer.tokenize("中文\u3000English")] == ["中文", "\u3000", "English"]
    finally:
        tokenizer.close()


def check_version_exported() -> None:
    import nexaloid

    try:
        expected = metadata.version("nexaloid")
    except metadata.PackageNotFoundError:
        expected = "0.0.0.dev0"
    assert nexaloid.__version__ == expected


def check_repo_dict_preferred() -> None:
    # The compiled dictionary is not in source control; build it before asserting the preference.
    sys.path.insert(0, str(ROOT / "tools"))
    from stage_assets import ensure_dict  # noqa: PLC0415 - local import keeps the check self-contained

    built = ensure_dict()
    assert _resolve_dict_path(None) == built


def check_python_hmm_artifact_path() -> None:
    from nexaloid import hmm_artifact_path, hmm_manifest, hmm_manifest_path

    path = hmm_artifact_path()
    assert path == ROOT / "data" / "hmm" / "bmes_hmm_wordhub_lattice.nxhmm"
    assert path.exists()
    assert hmm_manifest_path() == ROOT / "data" / "hmm" / "bmes_hmm_wordhub_lattice.manifest.json"
    manifest = hmm_manifest()
    assert manifest["schema"] == "nexaloid.hmm_manifest.v1"
    assert manifest["quality"]["lattice_heldout"]["token_f1"] >= 0.98


def check_bundled_hmm_artifact() -> None:
    assert check_hmm_artifact_main() == 0


def check_python_entity_artifact_path() -> None:
    from nexaloid import (
        entity_artifact_path,
        entity_manifest,
        entity_manifest_path,
        entity_plugin_config,
        entity_plugin_path,
        entity_runtime_params,
    )

    assert entity_artifact_path() == ROOT / "data" / "entity" / "entity_bmes_perceptron.nxbmes"
    assert entity_manifest_path() == ROOT / "data" / "entity" / "entity_bmes_perceptron.manifest.json"
    manifest = entity_manifest()
    assert manifest["distribution"] == {"license_spdx": "Apache-2.0", "scope": "public"}
    assert manifest["quality"]["test"]["f1"] >= 0.86
    digest = hashlib.sha256(entity_artifact_path().read_bytes()).hexdigest()
    expected = entity_artifact_path().with_suffix(".nxbmes.sha256").read_text(encoding="utf-8").split()[0]
    assert digest == expected == manifest["artifact_sha256"]
    assert "Distribution: public" in (ROOT / "data" / "entity" / "MODEL_LICENSE.txt").read_text(encoding="utf-8")
    assert "Apache License" in (ROOT / "data" / "entity" / "APACHE-2.0.txt").read_text(encoding="utf-8")
    assert entity_plugin_path().name.startswith("nexaloid_plugin_entity_bmes")

    # The binding must build its config from the manifest rather than inventing literals,
    # and must declare thread_safe: a bare artifact path cannot carry the flag and silently
    # serializes batch tokenization (measured 1.26x).
    runtime = manifest["runtime"]
    params = entity_runtime_params()
    config = json.loads(entity_plugin_config())
    assert runtime["thread_safe"] is True
    assert config["thread_safe"] is True
    for key in ("score_per_char", "edge_penalty", "min_margin"):
        assert params[key] == runtime[key], (key, params[key], runtime[key])
        assert config[key] == runtime[key], (key, config[key], runtime[key])
    assert config["artifact"] == str(entity_artifact_path())
    # Plugin identity belongs in the manifest so a packaged artifact cannot describe a
    # different binary.
    assert runtime["abi_version"] == 2
    assert runtime["plugin_version"]


def check_python_hmm_true_enabled() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        plugin_path = Path(tmp) / hmm_plugin_name()
        build_hmm_plugin(plugin_path)
        old_plugin = os.environ.get("NEXALOID_HMM_PLUGIN")
        os.environ["NEXALOID_HMM_PLUGIN"] = str(plugin_path)
        tokenizer = Tokenizer()
        try:
            assert tokenizer.lcut("南京市长江大桥") == ["南京市", "长江大桥"]
            assert tokenizer.lcut("小明硕士毕业", HMM=False) == ["小", "明", "硕士", "毕业"]
            assert tokenizer.lcut("小明硕士毕业", HMM=True) == ["小明", "硕士", "毕业"]
            assert list(tokenizer.cut_for_search("南京市长江大桥", HMM=True))[:2] == list(tokenizer.cut_for_search("南京市长江大桥", HMM=False))[:2]
            assert list(tokenizer.cut_for_search("小明硕士毕业", HMM=True)) == ["小明", "硕士", "毕业"]
            assert "二甲双胍" in list(tokenizer.cut_for_search("患者服用二甲双胍500mg", HMM=True))
        finally:
            tokenizer.close()
            if old_plugin is None:
                os.environ.pop("NEXALOID_HMM_PLUGIN", None)
            else:
                os.environ["NEXALOID_HMM_PLUGIN"] = old_plugin


def check_nxdict_builder_rejects_invalid_rows() -> None:
    cases = (
        ("\t10\n", "empty word"),
        ("词\tnot-a-number\n", "invalid score"),
        ("词\tnan\n", "finite float32"),
        ("词\t10\n词\t20\n", "duplicate word"),
        (f"{'x' * 65536}\t10\n", "word exceeds"),
    )
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for index, (content, expected) in enumerate(cases):
            source = root / f"invalid-{index}.tsv"
            output = root / f"invalid-{index}.nxdict"
            source.write_text(content, encoding="utf-8")
            expect_error(lambda source=source, output=output: build_nxdict(source, output), expected)
            assert not output.exists()

        invalid_utf8 = root / "invalid-utf8.tsv"
        invalid_utf8.write_bytes(b"valid\t1\n\xff\n")
        expect_error(lambda: list(read_nxdict_rows(invalid_utf8)), ":2: invalid UTF-8")

        overlong = root / "overlong.tsv"
        overlong.write_bytes(b"x" * (MAX_LINE_BYTES + 1))
        expect_error(lambda: list(read_nxdict_rows(overlong)), ":1: line exceeds")

        default_score = root / "default-score.tsv"
        default_score.write_bytes("兼容词\t\n".encode("utf-8"))
        row = list(read_nxdict_rows(default_score))[0]
        assert row[2] == 1.0
        assert row[3] == 0


def check_rust_sys_hmm_artifact_synced() -> None:
    root_artifact = ROOT / "data" / "hmm" / "bmes_hmm_wordhub_lattice.nxhmm"
    rust_artifact = ROOT / "bindings" / "rust" / "nexaloid-sys" / "data" / "hmm" / root_artifact.name
    assert hashlib.sha256(root_artifact.read_bytes()).digest() == hashlib.sha256(rust_artifact.read_bytes()).digest()


def check_plugin_integration() -> None:
    assert plugin_integration_main() == 0


def check_language_golden() -> None:
    """Segmentation of one sentence per language still matches the frozen baseline."""
    result = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "check_language_golden.py"), "--quiet"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, (result.stdout + result.stderr).strip()


def check_language_coverage_doc() -> None:
    """The generated coverage table still matches the repositories."""
    import subprocess

    result = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "report_language_coverage.py"), "--check"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, (result.stdout + result.stderr).strip()


def check_language_pack_quality() -> None:
    """A real pack clears the quality gates on the synthetic Thai fixture.

    The fixture is mechanical, not a quality claim. What it pins is the contract a
    real language pack needs: the pack installs, its words report base_dict, the
    tokens tile the input, other languages do not move, and the run is deterministic.
    The failure drills that prove each gate can go red live in the harness docstring
    and in the program document.
    """
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools" / "check_language_pack_quality.py"),
            "--fixture",
            "--quiet",
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, (result.stdout + result.stderr).strip()


def check_bindings() -> None:
    """Every language binding builds and runs against this core."""
    if not (ROOT / "bindings" / "python" / "src" / "nexaloid" / "native").is_dir():
        raise Skipped("no staged natives; run tools/stage_python_natives.py here")
    if not (ROOT.parent / "NexaloidFinance").is_dir():
        raise Skipped("the domain repositories are not checked out beside this one")

    from check_bindings import main as bindings_main

    assert bindings_main() == 0


def check_real_text_regression() -> None:
    from real_text_regression import main as real_text_main
    assert real_text_main() == 0


def check_chunk_offsets() -> None:
    # The 512-cluster window backs up to a space before decoding the last run.
    text = "a" * 300 + " " + "北京" * 120
    tokenizer = Tokenizer()
    try:
        last = tokenizer.tokenize(text)[-1]
        assert (last.start_char, last.end_char) == (539, 541), last
        assert (last.start_byte, last.end_byte) == (1015, 1021), last
    finally:
        tokenizer.close()


def check_normalization_offsets() -> None:
    from nexaloid import NormalizationError, normalize_with_offsets

    mapped = normalize_with_offsets("ＡＢＣ①", "NFKC")
    assert mapped.text == "ABC1"
    assert mapped.original_slice(0, 4) == "ＡＢＣ①"
    assert mapped.map_char_span(1, 2) == (1, 2)
    assert normalize_with_offsets("e\u0301", "NFC").text == "é"
    folded = normalize_with_offsets("ß", "NFKC", casefold=True)
    assert folded.text == "ss" and folded.map_char_span(0, 2) == (0, 1)
    assert normalize_with_offsets("👩‍💻", "NFKC").map_byte_span(0, 11) == (0, 11)
    try:
        normalize_with_offsets("x", "INVALID")
    except NormalizationError:
        pass
    else:
        raise AssertionError("invalid normalization form accepted")


def check_emoji_offsets() -> None:
    tokenizer = Tokenizer()
    try:
        # Each sequence is one extended grapheme cluster, so `start_char`/`end_char`
        # address one unit while the byte span still covers the whole sequence.
        for text, units, byte_len in [("👩‍💻", 1, 11), ("👍🏽", 1, 8), ("❤️", 1, 6), ("1️⃣", 1, 7)]:
            tokens = tokenizer.tokenize(text)
            assert len(tokens) == 1, (text, tokens)
            token = tokens[0]
            assert (token.text, token.start_char, token.end_char, token.start_byte, token.end_byte) == (text, 0, units, 0, byte_len)
    finally:
        tokenizer.close()


def check_multilingual_contract() -> None:
    assert multilingual_main() == 0


def check_language_profiles() -> None:
    from nexaloid import Tokenizer, available_languages

    tags = available_languages()
    for required in ("zh-Hans", "zh-Hant", "ja", "ko", "en", "ar"):
        assert required in tags, (required, tags)
    assert len(tags) >= 19, tags

    # An engine bound to a spaced-script profile treats finished words as atomic.
    english = Tokenizer(language="en")
    try:
        assert english.language == "en"
        assert [token.text for token in english.tokenize("don't 3.14 New York")] == [
            "don't",
            "3.14",
            "New",
            "York",
        ]
    finally:
        english.close()

    # The default remains the Chinese profile, and its segmentation is unchanged.
    default = Tokenizer()
    try:
        assert default.language == "zh-Hans"
        assert [token.text for token in default.tokenize("南京市长江大桥")] == ["南京市", "长江大桥"]
    finally:
        default.close()

    # An unknown tag is a configuration error rather than a silent fallback.
    try:
        Tokenizer(language="not-a-language")
    except Exception:  # noqa: BLE001 - the binding raises NexaloidError
        pass
    else:
        raise AssertionError("unknown language tag was accepted")


def check_pos_tags() -> None:
    tokenizer = Tokenizer()
    try:
        tokens = tokenizer.tokenize("南京市长江大桥")
        assert [token.pos for token in tokens] == ["ns", "n"], tokens
        rule_token = tokenizer.tokenize("🙂")[0]
        assert rule_token.pos is None, rule_token
    finally:
        tokenizer.close()

    with tempfile.TemporaryDirectory() as tmp:
        tsv = Path(tmp) / "tagged.tsv"
        tsv.write_text("南京市\t20.0\tns\n长江大桥\t20.0\tn\n研究\t15.0\tv\n", encoding="utf-8")
        from_dict = Tokenizer(dict_path=tsv)
        try:
            assert [token.pos for token in from_dict.tokenize("南京市长江大桥研究")] == ["ns", "n", "v"]
        finally:
            from_dict.close()

        binary = Path(tmp) / "tagged.nxdict"
        build_nxdict(tsv, binary)
        from_binary = Tokenizer(dict_path=binary)
        try:
            assert [token.pos for token in from_binary.tokenize("南京市长江大桥研究")] == ["ns", "n", "v"]
        finally:
            from_binary.close()


def check_hmm_score_audit() -> None:
    assert hmm_score_audit_main() == 0


def check_hmm_real_text_agreement() -> None:
    from hmm_real_text_agreement import main as hmm_agreement_main

    # Drift gate over the harvested real-text agreement set; skips cleanly when the
    # harvest asset is absent.
    assert hmm_agreement_main() == 0


def check_rule_audit() -> None:
    assert rule_audit_main() == 0


def main() -> int:
    os.environ.setdefault("PYTHONUTF8", "1")
    checks = [
        check_python_close_guard,
        check_python_constructor_cleanup,
        check_python_callback_exception_propagation,
        check_python_concurrent_close,
        check_domain_dict_path_guard,
        check_missing_dict_path,
        check_python_core_declaration,
        check_cli_smoke,
        check_python_hmm_default_off,
        check_jieba_unsupported_options,
        check_invalid_mode,
        check_nxdict_userdict,
        check_nxdict_builder_rejects_invalid_rows,
        check_real_text_regression,
        check_normalization_offsets,
        check_chunk_offsets,
        check_emoji_offsets,
        check_language_profiles,
        check_multilingual_contract,
        check_pos_tags,
        check_del_word_falls_back,
        check_del_word_base_falls_back,
        check_token_coverage,
        check_traditional_mixed_text,
        check_python_rule_config,
        check_adversarial_literal_sequence_bounded,
        check_search_vs_recall_search,
        check_whitespace_option,
        check_version_exported,
        check_repo_dict_preferred,
        check_python_hmm_artifact_path,
        check_bundled_hmm_artifact,
        check_python_entity_artifact_path,
        check_python_hmm_true_enabled,
        check_rust_sys_hmm_artifact_synced,
        check_bindings,
        check_plugin_integration,
        check_hmm_score_audit,
        check_hmm_real_text_agreement,
        check_rule_audit,
        check_language_coverage_doc,
        check_language_golden,
        check_language_pack_quality,
    ]
    failed = 0
    skipped = 0
    for check in checks:
        try:
            check()
            print(f"PASS {check.__name__}")
        except Skipped as exc:
            skipped += 1
            print(f"SKIP {check.__name__}: {exc}")
        except Exception as exc:
            failed += 1
            print(f"FAIL {check.__name__}: {exc!r}")
    print(
        f"{len(checks) - failed - skipped}/{len(checks) - skipped} regression checks passed"
        + (f", {skipped} skipped" if skipped else "")
    )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
