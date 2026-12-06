#include <atomic>
#include <cstdlib>
#include <iostream>
#include <new>
#include <stdexcept>
#include <vector>

#include <nexaloid.hpp>

namespace {
std::atomic<bool> fail_next_allocation{false};
}

void* operator new(std::size_t size) {
    if (fail_next_allocation.exchange(false)) {
        throw std::bad_alloc();
    }
    if (void* allocation = std::malloc(size)) {
        return allocation;
    }
    throw std::bad_alloc();
}

void operator delete(void* allocation) noexcept {
    std::free(allocation);
}

void operator delete(void* allocation, std::size_t) noexcept {
    std::free(allocation);
}

void expect(nexaloid::Tokenizer& tokenizer, std::string_view text, const std::vector<std::string>& expected) {
    auto words = tokenizer.cut(text);
    if (words != expected) {
        throw std::runtime_error("unexpected tokens");
    }
}

int main() {
    NxConfig config{};
    /* The SDK ships the compiled dictionary; a checkout has the text one. This file is also the
       example a consumer compiles, and a hardcoded name that the archive does not contain makes it
       abort with "io error" and no explanation. */
    config.dict_path = "data/dict/nexaloid.nxdict";
    {
        std::ifstream probe(config.dict_path);
        if (!probe) {
            config.dict_path = "data/dict/nexaloid.tsv";
            std::ifstream fallback(config.dict_path);
            if (!fallback) {
                std::fprintf(
                    stderr,
                    "no dictionary at data/dict/nexaloid.nxdict or .tsv\n");
                return 1;
            }
        }
    }

    nexaloid::Tokenizer tokenizer(config);
    expect(tokenizer, "南京市长江大桥", {"南京市", "长江大桥"});
    // The script id proves the wrapper copies the new field; 0 would mean it was
    // dropped when the struct grew.
    for (const auto& token : tokenizer.tokenize("南京市 abc")) {
        if (token.script == 0) {
            throw std::runtime_error("token has no script id");
        }
    }
    expect(tokenizer, "我们在日本东京做RAG中文检索实验", {"我们", "在", "日本", "东京", "做", "RAG", "中文", "检索", "实验"});
    expect(tokenizer, "我爱北京天安门", {"我", "爱", "北京", "天安门"});
    expect(tokenizer, "长春市长春节前发表讲话", {"长春", "市长", "春节前", "发表", "讲话"});
    expect(tokenizer, "文档 秒", {"文档", "秒"});

    bool saw_ascii = false;
    for (const auto& token : tokenizer.tokenize("ChatGPT-5.5支持中文RAG检索。", nexaloid::Mode::Search)) {
        if (token.text == "Ch" || token.text == "Cha" || token.text == "ha") {
            throw std::runtime_error("unexpected ascii search ngram");
        }
        if (token.text == "ChatGPT-5.5") {
            saw_ascii = true;
        }
    }
    if (!saw_ascii) {
        throw std::runtime_error("missing ascii search token");
    }
    if (tokenizer.cut("研究生命起源", nexaloid::Mode::Search) != std::vector<std::string>{"研究", "生命", "起源"}) {
        throw std::runtime_error("search emitted cross-boundary noise");
    }
    bool recall_saw_student = false;
    for (const auto& token : tokenizer.tokenize("研究生命起源", nexaloid::Mode::RecallSearch)) {
        if (token.text == "研究生") {
            recall_saw_student = true;
        }
    }
    if (!recall_saw_student) {
        throw std::runtime_error("recall search missing cross-boundary candidate");
    }

    bool saw_callback_allocation_failure = false;
    fail_next_allocation = true;
    try {
        static_cast<void>(tokenizer.tokenize("南京市长江大桥"));
    } catch (const std::bad_alloc&) {
        saw_callback_allocation_failure = true;
    }
    if (!saw_callback_allocation_failure) {
        throw std::runtime_error("callback allocation failure was not rethrown");
    }

    tokenizer.load_rules_json(R"({"version":1,"rules":[{"name":"stock","kind":"prefixed_number","prefixes":["SH"],"digits":{"min":6,"max":6},"score":80}]})");
    bool saw_stock = false;
    for (const auto& token : tokenizer.tokenize("买SH600519")) {
        if (token.text == "SH600519" &&
            token.source == nexaloid::Source::Rule &&
            std::string_view(nexaloid::source_name(token.source)) == "rule" &&
            token.flags == 1) {
            saw_stock = true;
        }
    }
    if (!saw_stock) {
        throw std::runtime_error("missing custom rule token");
    }
    tokenizer.clear_rules();

    config.preserve_whitespace = 1;
    nexaloid::Tokenizer preserve_tokenizer(config);
    expect(preserve_tokenizer, "文档 秒", {"文档", " ", "秒"});

    // Sentence splitting is engine-free and script-neutral.
    {
        const std::vector<std::string> latin = nexaloid::split_sentences("One. Two! Three?");
        if (latin.size() != 3 || latin[0] != "One. " || latin[2] != "Three?") {
            throw std::runtime_error("latin sentence split failed");
        }
        // SB8: an abbreviation does not end the sentence.
        const std::vector<std::string> abbreviated =
            nexaloid::split_sentences("e.g. this stays together.");
        if (abbreviated.size() != 1) {
            throw std::runtime_error("SB8 abbreviation handling failed");
        }
        // The pieces always rebuild the input.
        const std::string quoted = "He said \"hi.\" Then he left.";
        std::string joined;
        for (const auto& sentence : nexaloid::split_sentences(quoted)) {
            joined += sentence;
        }
        if (joined != quoted) {
            throw std::runtime_error("sentences did not rebuild the input");
        }
        if (!nexaloid::split_sentences("").empty()) {
            throw std::runtime_error("empty input produced a sentence");
        }
    }

    // Script-to-language routing and per-sentence tokenization.
    {
        nexaloid::Tokenizer routing;
        const auto han = routing.tokenize("\u5357\u4eac\u5e02");
        const auto han_language = routing.language_of(han.at(0));
        if (!han_language || *han_language != "zh-Hans") {
            throw std::runtime_error("Han did not resolve to the primary profile");
        }
        const auto latin = routing.tokenize("abc");
        const auto latin_language = routing.language_of(latin.at(0));
        if (!latin_language || *latin_language != "en") {
            throw std::runtime_error("Latin did not resolve to English");
        }
        // An out-of-range id has no language rather than a wrong one.
        if (routing.language_for_script(60000).has_value()) {
            throw std::runtime_error("an out-of-range script id resolved");
        }

        const std::string text = "One. Two! Three?";
        const auto pairs = routing.tokenize_sentences(text);
        if (pairs.size() != 3) {
            throw std::runtime_error("tokenize_sentences returned the wrong count");
        }
        std::string joined;
        for (const auto& pair : pairs) {
            joined += pair.first;
            std::string rebuilt;
            for (const auto& token : pair.second) {
                rebuilt += token.text;
            }
            if (rebuilt.empty()) {
                throw std::runtime_error("a sentence produced no tokens");
            }
        }
        if (joined != text) {
            throw std::runtime_error("sentences did not rebuild the input");
        }
    }

    // Script and POS names resolve, and the lexicon/pack calls are wired.
    {
        if (nexaloid::script_name(50) != "Han") {
            throw std::runtime_error("script_name(50) is not Han");
        }
        if (!nexaloid::script_name(60000).empty()) {
            throw std::runtime_error("an out-of-range script id produced a name");
        }
        if (nexaloid::pos_tag_id("NOUN") == 0) {
            throw std::runtime_error("pos_tag_id(NOUN) is 0");
        }
        if (nexaloid::pos_tag_id("not-a-tag") != 0) {
            throw std::runtime_error("an unknown POS name resolved");
        }

        nexaloid::Tokenizer packs;
        // The fixture is a real pack: installing it must turn its words into domain tokens.
        const std::string sample = "\u0532\u0561\u0580\u0565\u0582";
        if (packs.tokenize(sample).at(0).source == nexaloid::Source::DomainDict) {
            throw std::runtime_error("the word was a domain entry before any pack was installed");
        }
        // The fixture pack ships with the repository, not with this archive, so the case is
        // skipped rather than aborting the example a consumer runs.
        const bool have_pack = [] {
            std::ifstream probe("data/testdata/xx-armn/pack.json");
            return probe.good();
        }();
        if (!have_pack) {
            std::puts("skipping the language-pack case: data/testdata/xx-armn is absent");
        } else {
        packs.load_language_pack("data/testdata/xx-armn", "domain");
        const auto installed = packs.tokenize(sample);
        if (installed.size() != 1 || installed.at(0).source != nexaloid::Source::DomainDict) {
            throw std::runtime_error("the pack was installed but did not produce a domain token");
        }
        const auto language = packs.language_of(installed.at(0));
        if (!language || *language != "xx-Armn") {
            throw std::runtime_error("the pack's language did not become the token's language");
        }
        }

        // The text-blob batch must agree with the object batch and stay valid until it is freed.
        {
            const std::vector<std::string> inputs = {
                "\u5357\u4eac\u5e02\u957f\u6c5f\u5927\u6865",
                "\u4ed6\u6765\u5230\u4e86\u7f51\u6613\u676d\u7814\u5927\u53a6",
                "don't stop",
            };
            auto blob = tokenizer.tokenize_batch_texts(inputs, nexaloid::Mode::Accurate, 4);
            if (blob.text_count() != inputs.size()) {
                throw std::runtime_error("the text batch reported the wrong input count");
            }
            const auto object_rows = tokenizer.tokenize_batch(inputs, nexaloid::Mode::Accurate, 4);
            for (std::size_t index = 0; index < inputs.size(); ++index) {
                const auto views = blob.row(index);
                if (views.size() != object_rows[index].size()) {
                    throw std::runtime_error("the text and object batches disagree on token count");
                }
                for (std::size_t position = 0; position < views.size(); ++position) {
                    if (std::string(views[position]) != object_rows[index][position].text) {
                        throw std::runtime_error("the text and object batches disagree on a token");
                    }
                }
            }
        }

        // A missing domain bundle is an error, not a panic and not a silent no-op.
        {
            bool rejected = false;
            try {
                tokenizer.load_domain_bundle("does/not/exist");
            } catch (const nexaloid::Error&) {
                rejected = true;
            }
            if (!rejected) {
                throw std::runtime_error("a missing domain bundle was accepted");
            }
        }

        // Rules can be switched at runtime, and a JSON profile can join a running engine.
        {
            const std::string url = "https://example.com/a?b=1";
            const auto with_rules = tokenizer.cut(url);
            if (with_rules.size() != 1) {
                throw std::runtime_error("the URL rule did not produce one token");
            }
            tokenizer.set_rule_config(0);
            if (tokenizer.cut(url).size() <= 1) {
                throw std::runtime_error("turning the rules off did not change the URL");
            }
            tokenizer.set_rule_config(nexaloid::Tokenizer::RuleAllMask);
            if (tokenizer.cut(url) != with_rules) {
                throw std::runtime_error("turning the rules back on did not restore the URL");
            }

            const std::string profile =
                R"({"tag":"xx-Run","name":"run","scripts":["armenian"],)"
                R"("segmentation":"boundary","unknown":"run",)"
                R"("fold":{"form":"nfkc","case_fold":true},"ngrams":{"enabled":false}})";
            tokenizer.load_profile(profile);
            const auto tags = tokenizer.runtime_profile_tags();
            if (tags.size() != 1 || tags[0] != "xx-Run") {
                throw std::runtime_error("the runtime profile was not registered");
            }
            if (tokenizer.language() != "zh-Hans") {
                throw std::runtime_error("the primary language changed");
            }
            const auto armenian = tokenizer.cut("\u0532\u0561\u0580\u0565\u0582 \u0561\u0577\u056d\u0561\u0580\u0570");
            if (armenian.size() != 2) {
                throw std::runtime_error("the registered profile did not route Armenian");
            }
        }

        // A skewed connection table must reach the decoder, and clearing it must restore.
        {
            const std::string text = "\u7814\u7a76\u751f\u547d\u8d77\u6e90";
            const auto baseline = tokenizer.cut(text);
            std::vector<float> costs{50.0f, 0.0f, 0.0f, 0.0f, 0.0f, 0.0f, 0.0f, 0.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f, -20.0f};
            tokenizer.set_bigram_matrix(costs, 8, 8);
            const auto reshaped = tokenizer.cut(text);
            if (reshaped == baseline) {
                throw std::runtime_error("the connection table did not reach the decoder");
            }
            tokenizer.set_bigram_matrix({}, 0, 0);
            if (tokenizer.cut(text) != baseline) {
                throw std::runtime_error("clearing the connection table did not restore the baseline");
            }
        }

        // A fresh engine reports no providers, and the call is usable at all.
        {
            const auto plugins = tokenizer.plugins();
            if (!plugins.empty()) {
                throw std::runtime_error("a fresh engine reports loaded providers");
            }
        }

        // The lexicon count shows whether a pack installed. A separate engine keeps this check
        // independent of the state the earlier blocks left on the shared one.
        {
            nexaloid::Tokenizer fresh(config);
            const auto before = fresh.lexicon_count();
            if (before < 1) {
                throw std::runtime_error("the primary lexicon is not attached");
            }
            // The fixture pack ships with the repository, not with this archive.
            std::ifstream pack_probe("data/testdata/xx-armn/pack.json");
            if (pack_probe.good()) {
                fresh.load_language_pack("data/testdata/xx-armn", "domain");
                if (fresh.lexicon_count() != before + 1) {
                    throw std::runtime_error("the pack did not attach a lexicon");
                }
            }
        }

        // The compiled languages can be listed, so a caller need not hardcode them.
        {
            const auto languages = nexaloid::Tokenizer::available_languages();
            if (languages.size() < 19) {
                throw std::runtime_error("available_languages returned too few languages");
            }
            bool has_japanese = false;
            for (const auto& language : languages) {
                if (language == "ja") has_japanese = true;
            }
            if (!has_japanese) {
                throw std::runtime_error("available_languages is missing ja");
            }
        }

        // The batch path handles the edges the other bindings are held to.
        {
            if (!tokenizer.tokenize_batch({}).empty()) {
                throw std::runtime_error("an empty batch returned rows");
            }

            const std::vector<std::string> with_empty = {
                "\u5357\u4eac\u5e02", "", "\u957f\u6c5f\u5927\u6865"};
            const auto rows = tokenizer.tokenize_batch(with_empty, nexaloid::Mode::Accurate, 8);
            if (rows.size() != 3 || rows[0].size() != 1 || !rows[1].empty() || rows[2].size() != 1) {
                throw std::runtime_error("an empty entry shifted its neighbours");
            }

            // A thread count past the cap is clamped, not rejected.
            const std::vector<std::string> one = {"\u5357\u4eac\u5e02"};
            if (tokenizer.tokenize_batch(one, nexaloid::Mode::Accurate, 1000).size() != 1) {
                throw std::runtime_error("threads=1000 was rejected");
            }
        }

        // Batch and single-input must agree token by token, across thread counts.
        {
            const std::vector<std::string> batch_inputs = {
                "\u5357\u4eac\u5e02\u957f\u6c5f\u5927\u6865",
                "\u6211\u4eec\u5728\u65e5\u672c\u4e1c\u4eac\u505aRAG\u4e2d\u6587\u68c0\u7d22\u5b9e\u9a8c",
                "don't stop",
            };
            for (const std::uint32_t threads : {0u, 1u, 8u}) {
                const auto batched = tokenizer.tokenize_batch(batch_inputs, nexaloid::Mode::Accurate, threads);
                if (batched.size() != batch_inputs.size()) {
                    throw std::runtime_error("tokenize_batch returned the wrong number of rows");
                }
                for (std::size_t index = 0; index < batch_inputs.size(); ++index) {
                    const auto single = tokenizer.tokenize(batch_inputs[index]);
                    if (batched[index].size() != single.size()) {
                        throw std::runtime_error("tokenize_batch and cut disagree on token count");
                    }
                    for (std::size_t position = 0; position < single.size(); ++position) {
                        const auto& left = batched[index][position];
                        const auto& right = single[position];
                        if (left.text != right.text || left.start_byte != right.start_byte ||
                            left.end_byte != right.end_byte || left.pos_id != right.pos_id ||
                            left.source != right.source || left.script != right.script) {
                            throw std::runtime_error("tokenize_batch and cut disagree on a token");
                        }
                    }
                }
            }
        }

        // A compiled profile can be chosen; without this only the Chinese default existed.
        {
            nexaloid::Tokenizer japanese = nexaloid::Tokenizer::from_language("ja");
            if (japanese.language() != "ja") {
                throw std::runtime_error("from_language did not bind the requested profile");
            }
            const auto words = japanese.cut(
                "\u6771\u4eac\u90fd\u306f\u65e5\u672c\u306e\u9996\u90fd\u3067\u3059\u3002");
            if (words.size() != 7 || words.at(0) != "\u6771\u4eac\u90fd") {
                throw std::runtime_error("from_language produced the wrong tokens");
            }
            bool rejected = false;
            try {
                nexaloid::Tokenizer::from_language("xx-Nope");
            } catch (const nexaloid::Error&) {
                rejected = true;
            }
            if (!rejected) {
                throw std::runtime_error("an unknown language tag was accepted");
            }
        }

        // A profile supplied as data becomes the engine's primary language.
        {
            const char* profile =
                R"({"tag":"xx-Armn","name":"armn","scripts":["armenian"],)"
                R"("segmentation":"boundary","fold":{"form":"nfkc","case_fold":true},)"
                R"("unknown":"run","ngrams":{"enabled":false}})";
            nexaloid::Tokenizer from_profile = nexaloid::Tokenizer::from_profile(profile);
            if (from_profile.language() != "xx-Armn") {
                throw std::runtime_error("from_profile did not report the profile's tag");
            }
            const auto words =
                from_profile.cut("\u0532\u0561\u0580\u0565\u0582");
            if (words.size() != 1) {
                throw std::runtime_error("from_profile produced the wrong token count");
            }
        }

        // The engine reports its own primary language, not a constructor default.
        if (packs.language() != "zh-Hans") {
            throw std::runtime_error("the engine did not report its primary profile");
        }

        // A fresh engine has no runtime profiles; installing a pack registers one. `packs`
        // already installed one above, so the emptiness check needs its own engine.
        nexaloid::Tokenizer fresh;
        if (!fresh.runtime_profile_tags().empty()) {
            throw std::runtime_error("a fresh engine already has runtime profiles");
        }
        const auto registered = packs.runtime_profile_tags();
        if (registered.size() != 1 || registered.at(0) != "xx-Armn") {
            throw std::runtime_error("installing the pack did not register its profile");
        }
        if (nexaloid::category_name(2) != "Cf") {
            throw std::runtime_error("category_name(2) is not Cf");
        }
        if (!nexaloid::category_name(60000).empty()) {
            throw std::runtime_error("an out-of-range category produced a name");
        }

        bool failed = false;
        try {
            packs.load_language_pack("./does-not-exist");
        } catch (const nexaloid::Error&) {
            failed = true;
        }
        if (!failed) {
            throw std::runtime_error("a missing language pack was accepted");
        }
    }

    std::cout << "cpp regression passed\n";
    return 0;
}
