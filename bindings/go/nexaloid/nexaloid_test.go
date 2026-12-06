package nexaloid

import (
	"errors"
	"fmt"
	"sync"
	"testing"
)

func TestScriptAndPosNames(t *testing.T) {
	if name, ok := ScriptName(50); !ok || name != "Han" {
		t.Fatalf("ScriptName(50) = %q (ok=%v)", name, ok)
	}
	if _, ok := ScriptName(60000); ok {
		t.Fatal("an out-of-range script id produced a name")
	}
	if id, ok := PosTagID("NOUN"); !ok || id == 0 {
		t.Fatalf("PosTagID(NOUN) = %d (ok=%v)", id, ok)
	}
	if _, ok := PosTagID("not-a-tag"); ok {
		t.Fatal("an unknown POS name resolved")
	}
}

func TestLanguagePackIsInstalled(t *testing.T) {
	// The fixture is a real pack: a profile, a manifest, and two Armenian words. Installing it
	// must turn those words into domain-dictionary tokens and make the pack's language the one
	// those tokens resolve to.
	tokenizer, err := New("../../../data/dict/nexaloid.tsv")
	if err != nil {
		t.Fatal(err)
	}
	defer tokenizer.Close()

	sample := "\u0532\u0561\u0580\u0565\u0582"
	before, err := tokenizer.Tokenize(sample, Accurate)
	if err != nil {
		t.Fatal(err)
	}
	if before[0].Source == SourceDomainDict {
		t.Fatal("the word was a domain entry before any pack was installed")
	}

	if err := tokenizer.LoadLanguagePack("../../../data/testdata/xx-armn", "domain"); err != nil {
		t.Fatalf("the pack did not install: %v", err)
	}

	after, err := tokenizer.Tokenize(sample, Accurate)
	if err != nil {
		t.Fatal(err)
	}
	if len(after) != 1 || after[0].Source != SourceDomainDict {
		t.Fatalf("after install: %+v", after)
	}
	if language, ok := tokenizer.LanguageOf(after[0]); !ok || language != "xx-Armn" {
		t.Fatalf("language after install: %q (ok=%v)", language, ok)
	}
}

func TestTokenizeBatchEdges(t *testing.T) {
	tokenizer, err := New("../../../data/dict/nexaloid.nxdict")
	if err != nil {
		t.Fatal(err)
	}
	defer tokenizer.Close()

	// An empty batch returns an empty slice, not nil: a caller marshalling it should see [].
	empty, err := tokenizer.TokenizeBatch(nil, Accurate, 0)
	if err != nil {
		t.Fatal(err)
	}
	if empty == nil || len(empty) != 0 {
		t.Fatalf("empty batch = %#v", empty)
	}

	// An empty entry yields an empty row and does not shift its neighbours.
	rows, err := tokenizer.TokenizeBatch([]string{"\u5357\u4eac\u5e02", "", "\u957f\u6c5f\u5927\u6865"}, Accurate, 8)
	if err != nil {
		t.Fatal(err)
	}
	if len(rows) != 3 || len(rows[0]) != 1 || len(rows[1]) != 0 || len(rows[2]) != 1 {
		t.Fatalf("rows: %v", [][]int{{len(rows[0])}, {len(rows[1])}, {len(rows[2])}})
	}

	// A thread count past the cap is clamped, not rejected.
	if _, err := tokenizer.TokenizeBatch([]string{"\u5357\u4eac\u5e02"}, Accurate, 1000); err != nil {
		t.Fatalf("threads=1000: %v", err)
	}
}

func TestTokenizeBatchMatchesSingle(t *testing.T) {
	// The batch path is a separate code path; it must produce exactly what the single-input
	// path produces, which is how an inconsistent token type was caught in another binding.
	tokenizer, err := New("../../../data/dict/nexaloid.nxdict")
	if err != nil {
		t.Fatal(err)
	}
	defer tokenizer.Close()

	texts := []string{
		"\u5357\u4eac\u5e02\u957f\u6c5f\u5927\u6865",
		"\u6211\u4eec\u5728\u65e5\u672c\u4e1c\u4eac\u505aRAG\u4e2d\u6587\u68c0\u7d22\u5b9e\u9a8c",
		"don't stop",
	}

	single := make([][]Token, len(texts))
	for index, text := range texts {
		tokens, err := tokenizer.Tokenize(text, Accurate)
		if err != nil {
			t.Fatal(err)
		}
		single[index] = tokens
	}

	for _, threads := range []uint32{1, 2, 8} {
		batched, err := tokenizer.TokenizeBatch(texts, Accurate, threads)
		if err != nil {
			t.Fatalf("threads=%d: %v", threads, err)
		}
		if len(batched) != len(single) {
			t.Fatalf("threads=%d: %d batches != %d", threads, len(batched), len(single))
		}
		for index := range single {
			if len(batched[index]) != len(single[index]) {
				t.Fatalf("threads=%d text %d: %d tokens != %d", threads, index, len(batched[index]), len(single[index]))
			}
			for position := range single[index] {
				if batched[index][position] != single[index][position] {
					t.Fatalf("threads=%d text %d token %d: %+v != %+v",
						threads, index, position, batched[index][position], single[index][position])
				}
			}
		}
	}
}

func TestLoadDomainBundleRejectsAMissingDirectory(t *testing.T) {
	// The bundle entry point is what a domain release uses; a wrong path must be an error, not a
	// panic and not a silent no-op.
	tokenizer, err := New("../../../data/dict/nexaloid.nxdict")
	if err != nil {
		t.Fatal(err)
	}
	defer tokenizer.Close()
	if err := tokenizer.LoadDomainBundle("does/not/exist", ""); err == nil {
		t.Fatal("a missing bundle was accepted")
	}
}

func TestRulesAndRuntimeProfile(t *testing.T) {
	url := "https://example.com/a?b=1"
	tokenizer, err := New("../../../data/dict/nexaloid.nxdict")
	if err != nil {
		t.Fatal(err)
	}
	defer tokenizer.Close()

	words := func(text string) []string {
		tokens, err := tokenizer.Tokenize(text, Accurate)
		if err != nil {
			t.Fatal(err)
		}
		out := make([]string, 0, len(tokens))
		for _, token := range tokens {
			out = append(out, token.Text)
		}
		return out
	}

	withRules := words(url)
	if len(withRules) != 1 {
		t.Fatalf("with rules: %v", withRules)
	}
	if err := tokenizer.SetRuleConfig(0, nil); err != nil {
		t.Fatal(err)
	}
	if got := words(url); len(got) <= 1 {
		t.Fatalf("rules off did not change the URL: %v", got)
	}
	if err := tokenizer.SetRuleConfig(RuleAllMask, nil); err != nil {
		t.Fatal(err)
	}
	if got := words(url); fmt.Sprint(got) != fmt.Sprint(withRules) {
		t.Fatalf("restored: %v != %v", got, withRules)
	}

	profile := `{"tag":"xx-Run","name":"run","scripts":["armenian"],` +
		`"segmentation":"boundary","unknown":"run",` +
		`"fold":{"form":"nfkc","case_fold":true},"ngrams":{"enabled":false}}`
	if err := tokenizer.LoadProfile(profile); err != nil {
		t.Fatal(err)
	}
	if tags := tokenizer.RuntimeProfileTags(); len(tags) != 1 || tags[0] != "xx-Run" {
		t.Fatalf("runtime profiles: %v", tags)
	}
	if language := tokenizer.Language(); language != "zh-Hans" {
		t.Fatalf("the primary language changed: %q", language)
	}
	if got := words("\u0532\u0561\u0580\u0565\u0582 \u0561\u0577\u056d\u0561\u0580\u0570"); len(got) != 2 {
		t.Fatalf("armenian tokens: %v", got)
	}
}

func TestBigramMatrixReachesTheDecoder(t *testing.T) {
	text := "\u7814\u7a76\u751f\u547d\u8d77\u6e90"
	tokenizer, err := New("../../../data/dict/nexaloid.nxdict")
	if err != nil {
		t.Fatal(err)
	}
	defer tokenizer.Close()

	words := func() []string {
		tokens, err := tokenizer.Tokenize(text, Accurate)
		if err != nil {
			t.Fatal(err)
		}
		out := make([]string, 0, len(tokens))
		for _, token := range tokens {
			out = append(out, token.Text)
		}
		return out
	}

	baseline := words()
	costs := make([]float32, 64)
	costs[0] = 50
	for left := 1; left < 8; left++ {
		for right := 0; right < 8; right++ {
			costs[left*8+right] = -20
		}
	}
	if err := tokenizer.SetBigramMatrix(costs, 8, 8); err != nil {
		t.Fatal(err)
	}
	if got := words(); fmt.Sprint(got) == fmt.Sprint(baseline) {
		t.Fatalf("the table did not reach the decoder: %v", got)
	}

	if err := tokenizer.SetBigramMatrix(nil, 0, 0); err != nil {
		t.Fatal(err)
	}
	if got := words(); fmt.Sprint(got) != fmt.Sprint(baseline) {
		t.Fatalf("clearing did not restore the baseline: %v != %v", got, baseline)
	}

	// A size mismatch is rejected rather than read out of bounds.
	if err := tokenizer.SetBigramMatrix([]float32{1, 2, 3}, 2, 2); err == nil {
		t.Fatal("a wrong-sized table was accepted")
	}
}

func TestPlugins(t *testing.T) {
	tokenizer, err := New("../../../data/dict/nexaloid.nxdict")
	if err != nil {
		t.Fatal(err)
	}
	defer tokenizer.Close()

	plugins, err := tokenizer.Plugins()
	if err != nil {
		t.Fatal(err)
	}
	if len(plugins) != 0 {
		t.Fatalf("a fresh engine reports %d providers", len(plugins))
	}
}

func TestTokenizeBatchTextsMatchesTheObjectBatch(t *testing.T) {
	tokenizer, err := New("../../../data/dict/nexaloid.nxdict")
	if err != nil {
		t.Fatal(err)
	}
	defer tokenizer.Close()

	texts := []string{
		"\u5357\u4eac\u5e02\u957f\u6c5f\u5927\u6865",
		"\u4ed6\u6765\u5230\u4e86\u7f51\u6613\u676d\u7814\u5927\u53a6",
		"don't stop",
		"",
	}

	for _, threads := range []uint32{0, 1, 8} {
		objects, err := tokenizer.TokenizeBatch(texts, Accurate, threads)
		if err != nil {
			t.Fatalf("threads=%d: %v", threads, err)
		}
		textsOnly, err := tokenizer.TokenizeBatchTexts(texts, Accurate, threads)
		if err != nil {
			t.Fatalf("threads=%d texts: %v", threads, err)
		}
		if len(textsOnly) != len(objects) {
			t.Fatalf("threads=%d: %d rows != %d", threads, len(textsOnly), len(objects))
		}
		for index := range objects {
			if len(textsOnly[index]) != len(objects[index]) {
				t.Fatalf("threads=%d row %d: %d tokens != %d", threads, index, len(textsOnly[index]), len(objects[index]))
			}
			for position := range objects[index] {
				if textsOnly[index][position] != objects[index][position].Text {
					t.Fatalf("threads=%d row %d token %d: %q != %q",
						threads, index, position, textsOnly[index][position], objects[index][position].Text)
				}
			}
		}
	}

	// An empty batch stays empty rather than nil.
	empty, err := tokenizer.TokenizeBatchTexts(nil, Accurate, 0)
	if err != nil || empty == nil {
		t.Fatalf("empty batch: %v %#v", err, empty)
	}
}

func TestLexiconCountTracksPacks(t *testing.T) {
	// A pack that fails to load leaves the count unchanged, and nothing else reports it.
	tokenizer, err := New("../../../data/dict/nexaloid.nxdict")
	if err != nil {
		t.Fatal(err)
	}
	defer tokenizer.Close()

	before := tokenizer.LexiconCount()
	if before < 1 {
		t.Fatalf("the primary lexicon should be attached: %d", before)
	}
	if err := tokenizer.LoadLanguagePack("../../../data/testdata/xx-armn", "domain"); err != nil {
		t.Fatalf("the pack was rejected: %v", err)
	}
	if after := tokenizer.LexiconCount(); after != before+1 {
		t.Fatalf("the pack did not attach a lexicon: %d -> %d", before, after)
	}
}

func TestAvailableLanguages(t *testing.T) {
	languages := AvailableLanguages()
	if len(languages) < 19 {
		t.Fatalf("only %d languages: %v", len(languages), languages)
	}
	present := map[string]bool{}
	for _, language := range languages {
		present[language] = true
	}
	for _, expected := range []string{"zh-Hans", "zh-Hant", "ja", "ko", "th", "ar", "en"} {
		if !present[expected] {
			t.Fatalf("%s missing from %v", expected, languages)
		}
	}
}

func TestNewWithLanguage(t *testing.T) {
	// The other compiled profiles were unreachable from Go before this.
	japanese, err := NewWithLanguage("ja")
	if err != nil {
		t.Fatalf("ja was rejected: %v", err)
	}
	defer japanese.Close()
	if language := japanese.Language(); language != "ja" {
		t.Fatalf("Language() = %q", language)
	}
	tokens, err := japanese.Tokenize("\u6771\u4eac\u90fd\u306f\u65e5\u672c\u306e\u9996\u90fd\u3067\u3059\u3002", Accurate)
	if err != nil {
		t.Fatal(err)
	}
	words := make([]string, 0, len(tokens))
	for _, token := range tokens {
		words = append(words, token.Text)
	}
	expected := []string{"\u6771\u4eac\u90fd", "\u306f", "\u65e5\u672c", "\u306e", "\u9996\u90fd", "\u3067\u3059", "\u3002"}
	if len(words) != len(expected) {
		t.Fatalf("tokens: %v", words)
	}
	for index := range expected {
		if words[index] != expected[index] {
			t.Fatalf("tokens: %v", words)
		}
	}

	// An unknown tag is rejected instead of silently falling back to the default.
	if _, err := NewWithLanguage("xx-Nope"); err == nil {
		t.Fatal("an unknown language tag was accepted")
	}
}

func TestNewFromProfile(t *testing.T) {
	// A language that exists only as data becomes the engine's primary language.
	profile := `{"tag":"xx-Armn","name":"armn","scripts":["armenian"],` +
		`"segmentation":"boundary","fold":{"form":"nfkc","case_fold":true},` +
		`"unknown":"run","ngrams":{"enabled":false}}`
	tokenizer, err := NewFromProfile(profile)
	if err != nil {
		t.Fatalf("the profile was rejected: %v", err)
	}
	defer tokenizer.Close()

	// The engine reports the profile's own tag, not a compiled default.
	if language := tokenizer.Language(); language != "xx-Armn" {
		t.Fatalf("Language() = %q", language)
	}
	tokens, err := tokenizer.Tokenize("\u0532\u0561\u0580\u0565\u0582", Accurate)
	if err != nil {
		t.Fatal(err)
	}
	if len(tokens) != 1 {
		t.Fatalf("tokens: %+v", tokens)
	}
}

func TestLanguageReportsThePrimaryProfile(t *testing.T) {
	// The engine is the authority: the default engine is bound to the Chinese profile.
	tokenizer, err := New("../../../data/dict/nexaloid.tsv")
	if err != nil {
		t.Fatal(err)
	}
	defer tokenizer.Close()
	if language := tokenizer.Language(); language != "zh-Hans" {
		t.Fatalf("Language() = %q", language)
	}
}

func TestInstallingAPackRegistersItsProfile(t *testing.T) {
	tokenizer, err := New("../../../data/dict/nexaloid.tsv")
	if err != nil {
		t.Fatal(err)
	}
	defer tokenizer.Close()

	if tags := tokenizer.RuntimeProfileTags(); len(tags) != 0 {
		t.Fatalf("a fresh engine already has runtime profiles: %v", tags)
	}
	if err := tokenizer.LoadLanguagePack("../../../data/testdata/xx-armn", "domain"); err != nil {
		t.Fatalf("the pack did not install: %v", err)
	}
	tags := tokenizer.RuntimeProfileTags()
	if len(tags) != 1 || tags[0] != "xx-Armn" {
		t.Fatalf("runtime profiles after install: %v", tags)
	}
}

func TestCategoryNames(t *testing.T) {
	if name, ok := CategoryName(2); !ok || name != "Cf" {
		t.Fatalf("CategoryName(2) = %q (ok=%v)", name, ok)
	}
	if _, ok := CategoryName(60000); ok {
		t.Fatal("an out-of-range category produced a name")
	}
}

func TestLanguagePackIsWired(t *testing.T) {
	tokenizer, err := New("../../../data/dict/nexaloid.tsv")
	if err != nil {
		t.Fatal(err)
	}
	defer tokenizer.Close()

	// A pack directory that does not exist must fail rather than silently do nothing.
	if err := tokenizer.LoadLanguagePack("./does-not-exist", "domain"); err == nil {
		t.Fatal("a missing language pack was accepted")
	}
}

func TestScriptLanguageAndSentences(t *testing.T) {
	tokenizer, err := New("../../../data/dict/nexaloid.tsv")
	if err != nil {
		t.Fatal(err)
	}
	defer tokenizer.Close()

	han, err := tokenizer.Tokenize("\u5357\u4eac\u5e02", Accurate)
	if err != nil {
		t.Fatal(err)
	}
	if language, ok := tokenizer.LanguageOf(han[0]); !ok || language != "zh-Hans" {
		t.Fatalf("Han resolved to %q (ok=%v)", language, ok)
	}
	latin, err := tokenizer.Tokenize("abc", Accurate)
	if err != nil {
		t.Fatal(err)
	}
	if language, ok := tokenizer.LanguageOf(latin[0]); !ok || language != "en" {
		t.Fatalf("Latin resolved to %q (ok=%v)", language, ok)
	}
	// An out-of-range id has no language rather than a wrong one.
	if _, ok := tokenizer.LanguageForScript(60000); ok {
		t.Fatal("an out-of-range script id resolved")
	}

	text := "One. Two! Three?"
	pairs, err := tokenizer.TokenizeSentences(text, Accurate)
	if err != nil {
		t.Fatal(err)
	}
	if len(pairs) != 3 {
		t.Fatalf("tokenize_sentences returned %d pairs", len(pairs))
	}
	joined := ""
	for _, pair := range pairs {
		joined += pair.Sentence
		if len(pair.Tokens) == 0 {
			t.Fatalf("sentence %q produced no tokens", pair.Sentence)
		}
	}
	if joined != text {
		t.Fatalf("sentences did not rebuild the input: %q", joined)
	}
}

func TestSplitSentences(t *testing.T) {
	// Script-neutral, and needs no tokenizer: the same rules handle Latin punctuation,
	// CJK full stops, and the SB8 abbreviation case.
	latin, err := SplitSentences("One. Two! Three?")
	if err != nil {
		t.Fatal(err)
	}
	if len(latin) != 3 || latin[0] != "One. " || latin[2] != "Three?" {
		t.Fatalf("latin sentences: %q", latin)
	}

	abbreviated, err := SplitSentences("e.g. this stays together.")
	if err != nil {
		t.Fatal(err)
	}
	if len(abbreviated) != 1 {
		t.Fatalf("SB8 abbreviation handling: %q", abbreviated)
	}

	// The pieces always rebuild the input.
	quoted := "He said \"hi.\" Then he left."
	pieces, err := SplitSentences(quoted)
	if err != nil {
		t.Fatal(err)
	}
	joined := ""
	for _, piece := range pieces {
		joined += piece
	}
	if joined != quoted {
		t.Fatalf("sentences did not rebuild the input: %q", joined)
	}

	empty, err := SplitSentences("")
	if err != nil {
		t.Fatal(err)
	}
	if len(empty) != 0 {
		t.Fatalf("empty input produced %d sentences", len(empty))
	}
}

func TestTokenize(t *testing.T) {
	tokenizer, err := New("../../../data/dict/nexaloid.tsv")
	if err != nil {
		t.Fatal(err)
	}
	defer tokenizer.Close()

	tokens, err := tokenizer.Tokenize("南京市长江大桥", Accurate)
	if err != nil {
		t.Fatal(err)
	}
	if len(tokens) != 2 {
		t.Fatalf("expected 2 tokens, got %d: %#v", len(tokens), tokens)
	}
	if tokens[0].Text != "南京市" || tokens[1].Text != "长江大桥" {
		t.Fatalf("unexpected tokens: %#v", tokens)
	}
	if tokens[0].Pos != "ns" || tokens[1].Pos != "n" {
		t.Fatalf("unexpected POS tags: %#v", tokens)
	}
	// The script id proves the new field is copied through the Go wrapper; 0 means
	// the binding dropped it.
	for index, token := range tokens {
		if token.Script == 0 {
			t.Fatalf("token %d has no script id: %#v", index, token)
		}
	}
}

func TestPreserveWhitespace(t *testing.T) {
	tokenizer, err := New("../../../data/dict/nexaloid.tsv")
	if err != nil {
		t.Fatal(err)
	}
	filtered, err := tokenizer.Tokenize("文档 秒", Accurate)
	tokenizer.Close()
	if err != nil {
		t.Fatal(err)
	}
	if got := tokenTexts(filtered); !sameStrings(got, []string{"文档", "秒"}) {
		t.Fatalf("unexpected default whitespace tokens: %#v", got)
	}

	tokenizer, err = NewWithOptions(Options{DictPath: "../../../data/dict/nexaloid.tsv", PreserveWhitespace: true})
	if err != nil {
		t.Fatal(err)
	}
	defer tokenizer.Close()
	preserved, err := tokenizer.Tokenize("文档 秒", Accurate)
	if err != nil {
		t.Fatal(err)
	}
	if got := tokenTexts(preserved); !sameStrings(got, []string{"文档", " ", "秒"}) {
		t.Fatalf("unexpected preserved whitespace tokens: %#v", got)
	}
}

func TestRegressionCases(t *testing.T) {
	tokenizer, err := New("../../../data/dict/nexaloid.tsv")
	if err != nil {
		t.Fatal(err)
	}
	defer tokenizer.Close()

	cases := map[string][]string{
		"我们在日本东京做RAG中文检索实验": {"我们", "在", "日本", "东京", "做", "RAG", "中文", "检索", "实验"},
		"我爱北京天安门":           {"我", "爱", "北京", "天安门"},
		"长春市长春节前发表讲话":       {"长春", "市长", "春节前", "发表", "讲话"},
	}
	for text, expected := range cases {
		tokens, err := tokenizer.Tokenize(text, Accurate)
		if err != nil {
			t.Fatal(err)
		}
		if got := tokenTexts(tokens); !sameStrings(got, expected) {
			t.Fatalf("%s: expected %#v, got %#v", text, expected, got)
		}
	}

	search, err := tokenizer.Tokenize("ChatGPT-5.5支持中文RAG检索。", Search)
	if err != nil {
		t.Fatal(err)
	}
	got := tokenTexts(search)
	if contains(got, "Ch") || contains(got, "Cha") || contains(got, "ha") {
		t.Fatalf("unexpected ASCII ngrams: %#v", got)
	}
	for _, word := range []string{"ChatGPT-5.5", "中文", "RAG", "检索"} {
		if !contains(got, word) {
			t.Fatalf("missing %q in %#v", word, got)
		}
	}

	search, err = tokenizer.Tokenize("研究生命起源", Search)
	if err != nil {
		t.Fatal(err)
	}
	if contains(tokenTexts(search), "研究生") {
		t.Fatalf("search emitted cross-boundary noise: %#v", search)
	}
	recall, err := tokenizer.Tokenize("研究生命起源", RecallSearch)
	if err != nil {
		t.Fatal(err)
	}
	if !contains(tokenTexts(recall), "研究生") {
		t.Fatalf("recall search missing candidate: %#v", recall)
	}
}

func TestCustomRules(t *testing.T) {
	tokenizer, err := New("../../../data/dict/nexaloid.tsv")
	if err != nil {
		t.Fatal(err)
	}
	defer tokenizer.Close()

	if err := tokenizer.LoadRulesJSON(`{"version":1,"rules":[{"name":"stock","kind":"prefixed_number","prefixes":["SH"],"digits":{"min":6,"max":6},"score":80}]}`); err != nil {
		t.Fatal(err)
	}
	tokens, err := tokenizer.Tokenize("买SH600519", Accurate)
	if err != nil {
		t.Fatal(err)
	}
	var stock *Token
	for i := range tokens {
		if tokens[i].Text == "SH600519" {
			stock = &tokens[i]
			break
		}
	}
	if stock == nil {
		t.Fatalf("missing custom rule token: %#v", tokens)
	}
	if stock.Source != SourceRule || stock.Source.String() != "rule" {
		t.Fatalf("unexpected custom rule source: %#v", stock)
	}
	if index, ok := stock.CustomRuleIndex(); !ok || index != 1 {
		t.Fatalf("unexpected custom rule flags: %#v", stock)
	}
	if err := tokenizer.ClearRules(); err != nil {
		t.Fatal(err)
	}
}

func TestClosedTokenizerReturnsStableError(t *testing.T) {
	tokenizer, err := New("../../../data/dict/nexaloid.tsv")
	if err != nil {
		t.Fatal(err)
	}
	tokenizer.Close()
	tokenizer.Close()

	if _, err := tokenizer.Tokenize("测试", Accurate); !errors.Is(err, ErrTokenizerClosed) {
		t.Fatalf("Tokenize() error = %v, want ErrTokenizerClosed", err)
	}
	if err := tokenizer.AddWord("测试词", 10); !errors.Is(err, ErrTokenizerClosed) {
		t.Fatalf("AddWord() error = %v, want ErrTokenizerClosed", err)
	}
	if err := tokenizer.ClearRules(); !errors.Is(err, ErrTokenizerClosed) {
		t.Fatalf("ClearRules() error = %v, want ErrTokenizerClosed", err)
	}
}

func TestConcurrentTokenizeAndClose(t *testing.T) {
	tokenizer, err := New("../../../data/dict/nexaloid.tsv")
	if err != nil {
		t.Fatal(err)
	}

	start := make(chan struct{})
	var wg sync.WaitGroup
	for range 8 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			<-start
			for range 25 {
				_, err := tokenizer.Tokenize("南京市长江大桥", Accurate)
				if err != nil && !errors.Is(err, ErrTokenizerClosed) {
					t.Errorf("unexpected tokenize error: %v", err)
					return
				}
			}
		}()
	}
	wg.Add(1)
	go func() {
		defer wg.Done()
		<-start
		tokenizer.Close()
	}()
	close(start)
	wg.Wait()
}

func tokenTexts(tokens []Token) []string {
	out := make([]string, len(tokens))
	for i, token := range tokens {
		out[i] = token.Text
	}
	return out
}

func sameStrings(a, b []string) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

func contains(items []string, needle string) bool {
	for _, item := range items {
		if item == needle {
			return true
		}
	}
	return false
}
