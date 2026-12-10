from __future__ import annotations

import os
import json
import shutil
import subprocess
import sys
import tempfile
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

from nexaloid import Mode, Tokenizer, entity_plugin_config, hmm_plugin_config  # noqa: E402



def empty_lexicon() -> Path:
    """A valid text dictionary with no words.

    A provider or a pack can supply every token, so an empty base lexicon is the right context for
    a plugin test. A *missing* path is refused by the runtime now, which is why this file exists
    instead of an absent one.
    """
    if not _EMPTY_LEXICON.exists():
        _EMPTY_LEXICON.parent.mkdir(parents=True, exist_ok=True)
        _EMPTY_LEXICON.write_text("# deliberately no base words\n", encoding="utf-8")
    return _EMPTY_LEXICON


_EMPTY_LEXICON = Path(tempfile.gettempdir()) / "nexaloid-empty-lexicon" / "empty.tsv"

def assert_plugins_switch(tmp_path: Path) -> None:
    """`enable_plugins=False` keeps plugins loaded but stops them from running."""
    filter_path = tmp_path / "test_token_filter_plugin.dll"
    build_lib_plugin(ROOT / "tools" / "test_token_filter_plugin.zig", filter_path)

    baseline = Tokenizer()
    enabled = Tokenizer(enable_plugins=True)
    disabled = Tokenizer(enable_plugins=False)
    try:
        text = "文档秒"
        core_only = [token.text for token in baseline.tokenize(text)]
        enabled.load_plugin(filter_path)
        disabled.load_plugin(filter_path)

        applied = [token.text for token in enabled.tokenize(text)]
        skipped = [token.text for token in disabled.tokenize(text)]
        # Calibrate against the plugin's own effect instead of hard-coding it: the
        # filter must change something, and switching it off must reproduce the core.
        assert applied != core_only, "the filter plugin changed nothing; check is stale"
        assert skipped == core_only, (skipped, core_only)
    finally:
        baseline.close()
        enabled.close()
        disabled.close()


def plugin_name() -> str:
    if sys.platform == "win32":
        return "nexaloid_plugin_demo_candidate.dll"
    if sys.platform == "darwin":
        return "nexaloid_plugin_demo_candidate.dylib"
    return "nexaloid_plugin_demo_candidate.so"


def hmm_plugin_name() -> str:
    if sys.platform == "win32":
        return "nexaloid_plugin_hmm_lattice.dll"
    if sys.platform == "darwin":
        return "nexaloid_plugin_hmm_lattice.dylib"
    return "nexaloid_plugin_hmm_lattice.so"


def entity_plugin_name() -> str:
    if sys.platform == "win32":
        return "nexaloid_plugin_entity_bmes.dll"
    if sys.platform == "darwin":
        return "nexaloid_plugin_entity_bmes.dylib"
    return "nexaloid_plugin_entity_bmes.so"


def build_plugin(out_path: Path) -> None:
    subprocess.run(
        [
            "zig",
            "cc",
            "-shared",
            "-I",
            str(ROOT / "core" / "include"),
            "-o",
            str(out_path),
            str(ROOT / "tools" / "demo_candidate_plugin.c"),
        ],
        check=True,
    )


def core_plugin_path(stem: str) -> Path:
    """Where `zig build plugins` installs a provider binary.

    The build installs the normalized name (no `lib` prefix) so the loader and the
    packaging tools see the same file on every platform.
    """
    if sys.platform == "win32":
        return ROOT / "core" / "zig-out" / "bin" / f"{stem}.dll"
    suffix = ".dylib" if sys.platform == "darwin" else ".so"
    return ROOT / "core" / "zig-out" / "lib" / f"{stem}{suffix}"


def build_hmm_plugin(out_path: Path) -> None:
    # Zig 0.17 removed @cImport, so the provider is built by the build system with
    # the translated `c` module rather than a bare `zig build-lib` invocation.
    subprocess.run(["zig", "build", "plugins"], cwd=ROOT / "core", check=True)
    shutil.copyfile(core_plugin_path("nexaloid_plugin_hmm_lattice"), out_path)


def test_hmm_plugin() -> None:
    # Provider unit tests are a build step because they need the translated `c` module.
    subprocess.run(["zig", "build", "test-plugins"], cwd=ROOT / "core", check=True)


def build_lib_plugin(source: Path, out_path: Path) -> None:
    subprocess.run(
        [
            "zig",
            "build-lib",
            "-O",
            "ReleaseFast",
            "-mcpu",
            "baseline",
            "-dynamic",
            "-lc",
            f"-femit-bin={out_path}",
            str(source),
        ],
        check=True,
    )


def assert_char_view(tmp_path: Path) -> None:
    """ABI v4: the plugin sees a Unicode script and general category per cluster."""
    plugin_path = tmp_path / "test_char_view_plugin.dll"
    build_lib_plugin(ROOT / "tools" / "test_char_view_plugin.zig", plugin_path)

    tokenizer = Tokenizer()
    try:
        tokenizer.load_plugin(plugin_path)
        # Mixed scripts: Han, Thai, and Latin. The plugin rejects any non-ASCII
        # character without a script or any character without a category.
        for text in ["南京市", "สวัสดี", "abc", "中文 abc 123"]:
            assert tokenizer.tokenize(text), text
    finally:
        tokenizer.close()


def assert_pos_tagger(tmp_path: Path) -> None:
    """A POS tagger plugin overrides the dictionary tags on the final stream."""
    plugin_path = tmp_path / "test_pos_tagger_plugin.dll"
    build_lib_plugin(ROOT / "tools" / "test_pos_tagger_plugin.zig", plugin_path)

    tokenizer = Tokenizer()
    try:
        # Without the plugin the dictionary supplies PKU tags.
        assert [token.pos for token in tokenizer.tokenize("南京市长江大桥")] == ["ns", "n"]

        tokenizer.load_plugin(plugin_path)
        tokens = tokenizer.tokenize("南京市长江大桥")
        assert [token.pos for token in tokens] == ["NOUN", "NOUN"], [t.pos for t in tokens]

        # Latin tokens take the plugin's other branch.
        latin = tokenizer.tokenize("abc")
        assert [token.pos for token in latin] == ["VERB"], [t.pos for t in latin]
    finally:
        tokenizer.close()


def assert_token_hooks(tmp_path: Path) -> None:
    edge_path = tmp_path / "test_edge_scorer_plugin.dll"
    filter_path = tmp_path / "test_token_filter_plugin.dll"
    expander_path = tmp_path / "test_token_expander_plugin.dll"
    build_lib_plugin(ROOT / "tools" / "test_edge_scorer_plugin.zig", edge_path)
    build_lib_plugin(ROOT / "tools" / "test_token_filter_plugin.zig", filter_path)
    build_lib_plugin(ROOT / "tools" / "test_token_expander_plugin.zig", expander_path)

    tsv = tmp_path / "edges.tsv"
    # Edge scoring only re-chooses among candidates the segmenter allows. Han text
    # is an open run, so the scorer can prefer the two-character path there; a
    # spaced-script word would be an atomic unit instead.
    tsv.write_text("文\t5\n档\t5\n文档\t10\n", encoding="utf-8")
    tokenizer = Tokenizer(dict_path=tsv)
    try:
        tokenizer.load_plugin(edge_path)
        assert [token.text for token in tokenizer.tokenize("文档")] == ["文", "档"]
    finally:
        tokenizer.close()

    words = tmp_path / "words.tsv"
    words.write_text("AB\t10\n", encoding="utf-8")
    tokenizer = Tokenizer(dict_path=words)
    try:
        # A locked word is final: the same scorer cannot split it.
        assert [token.text for token in tokenizer.tokenize("AB")] == ["AB"]
    finally:
        tokenizer.close()

    tokenizer = Tokenizer()
    try:
        tokenizer.load_plugin(filter_path)
        assert [token.text for token in tokenizer.tokenize("文档秒")] == ["文档"]
    finally:
        tokenizer.close()

    tokenizer = Tokenizer()
    try:
        tokenizer.load_plugin(expander_path)
        assert [token.text for token in tokenizer.tokenize("文档")] == ["文", "档"]
    finally:
        tokenizer.close()


def build_entity_plugin(out_path: Path) -> None:
    subprocess.run(["zig", "build", "plugins"], cwd=ROOT / "core", check=True)
    shutil.copyfile(core_plugin_path("nexaloid_plugin_entity_bmes"), out_path)


def assert_plugin_tokenizer(tokenizer: Tokenizer) -> None:
    tokens = tokenizer.tokenize("火星基地")
    assert [(token.text, token.source) for token in tokens] == [("火星基地", "plugin")]


def assert_hmm_plugin_tokenizer(plugin_path: Path) -> None:
    artifact_path = ROOT / "data" / "hmm" / "bmes_hmm_wordhub_lattice.nxhmm"
    tokenizer = Tokenizer(dict_path=empty_lexicon())
    try:
        tokenizer.load_plugin(plugin_path, str(artifact_path))
        assert [token.text for token in tokenizer.tokenize("小明硕士毕业")] == ["小明", "硕士", "毕业"]
        assert [token.text for token in tokenizer.tokenize("阿明硕士毕业")] == ["阿明", "硕士", "毕业"]
        assert [token.text for token in tokenizer.tokenize("服用二甲双胍500mg")] == ["服用", "二甲双胍", "500mg"]
        prefixed = tokenizer.tokenize("🙂A服用二甲双胍500mg")
        metformin = next(token for token in prefixed if token.text == "二甲双胍")
        assert (
            metformin.start_byte,
            metformin.end_byte,
            metformin.start_char,
            metformin.end_char,
        ) == (11, 23, 4, 8)
    finally:
        tokenizer.close()

    tokenizer = Tokenizer()
    try:
        tokenizer.load_plugin(plugin_path, str(artifact_path))
        assert [token.text for token in tokenizer.tokenize("并参与杭算项目")] == ["并", "参与", "杭算", "项目"]
        # Knowledge already in the base dictionary must keep its provenance and span.
        research = tokenizer.tokenize("研究生命起源")
        assert [token.text for token in research] == ["研究", "生命", "起源"]
        assert all(token.source == "base_dict" for token in research)
        assert [token.text for token in tokenizer.tokenize("阿里巴巴杭研团队负责检索项目")] == [
            "阿里巴巴", "杭研", "团队", "负责", "检索", "项目",
        ]
        # Unknown-word merging stops at the artifact's max_unknown_len (2).
        assert [token.text for token in tokenizer.tokenize("他来到了网易杭研大厦")] == [
            "他", "来到", "了", "网易", "杭研", "大厦",
        ]
    finally:
        tokenizer.close()

    tokenizer = Tokenizer()
    try:
        tokenizer.load_plugin(
            plugin_path,
            json.dumps({"artifact": str(artifact_path), "max_unknown_len": 6}),
        )
        assert [token.text for token in tokenizer.tokenize("他来到了网易杭研大厦")][0] == "他来到了网易"
    finally:
        tokenizer.close()

    tokenizer = Tokenizer()
    try:
        tokenizer.load_plugin(plugin_path, json.dumps({"artifact": str(artifact_path), "hmm_score": -20.0}))
        assert [token.text for token in tokenizer.tokenize("并参与杭算项目")] == ["并", "参与", "杭", "算", "项目"]
    finally:
        tokenizer.close()


def assert_entity_plugin_tokenizer(plugin_path: Path, artifact_path: Path) -> None:
    tokenizer = Tokenizer(dict_path=empty_lexicon())
    try:
        # thread_safe: the entity provider keeps no mutable state after init, so declaring
        # it keeps batch tokenization parallel. Measured 1.26x on an 8-thread batch.
        tokenizer.load_plugin(
            plugin_path, entity_plugin_config(artifact_path)
        )
        for text, expected in (
            ("团队计划前往云海数据研究院开展调研。", "云海数据研究院"),
            ("欧盟委员会发布公告。", "欧盟委员会"),
            ("韩国财政部公布数据。", "韩国财政部"),
            ("美国国务院发表声明。", "美国国务院"),
            ("【恒通股份在山东成立智力数据科技公司 注册资本5000万】天眼查App显示，近日，山东恒通智力数据科技有限公司成立，法定...", "智力数据科技公司"),
            ("【海口市政府、海南医科大学、九州通医药集团签署战略合作协议】7月15日。", "海南医科大学"),
        ):
            entities = [
                token.text
                for token in tokenizer.tokenize(text)
                if token.source == "plugin" and token.flags == 4
            ]
            assert expected in entities, (text, entities)

        for text, rejected in (
            ("央行票据 支持财政部", "央行票据 支持财政部"),
            ("事关国民经济", "事关国民经济"),
            ("国家开发银行湖南省", "国家开发银行湖南省"),
            ("超卓航科：控股股东", "超卓航科：控股股东"),
            ("公司上涨实现季度增长", "公司上涨实现"),
            ("限制数据中心", "限制数据中心"),
            ("随着数据中心", "随着数据中心"),
        ):
            entities = [token for token in tokenizer.tokenize(text) if token.source == "plugin" and token.flags == 4]
            assert rejected not in {token.text for token in entities}, (text, entities)
            assert all(not any(boundary in token.text for boundary in " \t\r\n：，。；！？、《》") for token in entities)
            assert all(token.score <= 400.0 for token in entities)

        book_title = tokenizer.tokenize("《欧盟委员会》发布公告")
        assert "欧盟委员会" in {token.text for token in book_title if token.source == "plugin"}
        for word in ("公司", "上涨", "实现", "季度"):
            assert not [token for token in tokenizer.tokenize(word) if token.source == "plugin"], word
    finally:
        tokenizer.close()

    tokenizer = Tokenizer(dict_path=empty_lexicon())
    try:
        tokenizer.load_plugin(
            plugin_path,
            json.dumps({"artifact": str(artifact_path), "min_margin": 1_000_000.0}),
        )
        assert not [token for token in tokenizer.tokenize("云海数据研究院") if token.source == "plugin"]
    finally:
        tokenizer.close()


def assert_user_dictionary_beats_entity_superspans(
    plugin_path: Path,
    artifact_path: Path,
    tmp_path: Path,
) -> None:
    user_dict = tmp_path / "entity-user-dict.tsv"
    words = ("国民经济", "控股股东", "股份有限公司", "开发银行", "财政部")
    user_dict.write_text("".join(f"{word}\t-5\tn\n" for word in words), encoding="utf-8")
    tokenizer = Tokenizer(dict_path=empty_lexicon())
    try:
        tokenizer.load_userdict(user_dict)
        tokenizer.load_plugin(plugin_path, json.dumps({"artifact": str(artifact_path)}))
        cases = (
            ("事关国民经济", "国民经济"),
            ("超卓航科：控股股东拟减持股份", "控股股东"),
            ("某股份有限公司发布公告", "股份有限公司"),
            ("国家开发银行湖南省分行", "开发银行"),
            ("央行票据 支持财政部", "财政部"),
        )
        for mode in (Mode.ACCURATE, Mode.SEARCH):
            for text, word in cases:
                start = text.index(word)
                spans = {(token.text, token.start_char, token.end_char) for token in tokenizer.tokenize(text, mode)}
                assert (word, start, start + len(word)) in spans, (mode, text, spans)
    finally:
        tokenizer.close()


def assert_entity_hmm_coexist(
    entity_plugin_path: Path,
    entity_artifact_path: Path,
    hmm_plugin_path: Path,
) -> None:
    tokenizer = Tokenizer(dict_path=empty_lexicon())
    try:
        tokenizer.load_plugin(
            hmm_plugin_path,
            hmm_plugin_config(ROOT / "data" / "hmm" / "bmes_hmm_wordhub_lattice.nxhmm"),
        )
        tokenizer.load_plugin(entity_plugin_path, entity_plugin_config(entity_artifact_path))
        tokens = tokenizer.tokenize("阿强加入云海数据研究院")
        assert ("加入", "plugin", 1) in [
            (token.text, token.source, token.flags) for token in tokens
        ]
        assert ("云海数据研究院", "plugin", 4) in [
            (token.text, token.source, token.flags) for token in tokens
        ]
    finally:
        tokenizer.close()


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        plugin_path = tmp_path / plugin_name()
        build_plugin(plugin_path)

        tokenizer = Tokenizer(dict_path=empty_lexicon())
        try:
            tokenizer.load_plugin(plugin_path)
            assert_plugin_tokenizer(tokenizer)
        finally:
            tokenizer.close()

        tokenizer = Tokenizer(dict_path=empty_lexicon(), plugin_dir=tmp_path)
        try:
            assert_plugin_tokenizer(tokenizer)
        finally:
            tokenizer.close()

        tokenizer = Tokenizer(dict_path=empty_lexicon())
        try:
            tokenizer.load_plugins(tmp_path)
            assert_plugin_tokenizer(tokenizer)
        finally:
            tokenizer.close()

        assert_token_hooks(tmp_path)
        assert_plugins_switch(tmp_path)
        assert_char_view(tmp_path)
        assert_pos_tagger(tmp_path)

        hmm_plugin_path = tmp_path / hmm_plugin_name()
        test_hmm_plugin()
        build_hmm_plugin(hmm_plugin_path)
        assert_hmm_plugin_tokenizer(hmm_plugin_path)

        entity_plugin_path = tmp_path / entity_plugin_name()
        build_entity_plugin(entity_plugin_path)
        entity_artifact = Path(
            os.environ.get(
                "NEXALOID_ENTITY_BMES_ARTIFACT",
                ROOT / "data" / "entity" / "entity_bmes_perceptron.nxbmes",
            )
        )
        if entity_artifact.exists():
            assert_entity_plugin_tokenizer(entity_plugin_path, entity_artifact)
            assert_user_dictionary_beats_entity_superspans(entity_plugin_path, entity_artifact, tmp_path)
            assert_entity_hmm_coexist(entity_plugin_path, entity_artifact, hmm_plugin_path)
        else:
            print("entity BMES artifact not present; inference checks skipped")

    print("plugin integration checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
