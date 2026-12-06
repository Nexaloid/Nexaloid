const fs = require("node:fs");
const path = require("node:path");
const {
  Tokenizer,
  Mode,
  Source,
  entityArtifactPath,
  entityManifest,
  entityManifestPath,
  entityPluginPath,
  hmmArtifactPath,
  hmmManifest,
  hmmManifestPath,
  hmmPluginPath, availableLanguages, RULE } = require("..");

// Script and POS names resolve, and the lexicon/pack calls are wired.
{
  const { scriptName, posTagId } = require("..");
  if (scriptName(50) !== "Han") throw new Error(`scriptName(50) = ${scriptName(50)}`);
  if (scriptName(60000) !== undefined) throw new Error("an out-of-range script id produced a name");
  if (posTagId("NOUN") === 0) throw new Error("posTagId(NOUN) is 0");
  if (posTagId("not-a-tag") !== 0) throw new Error("an unknown POS name resolved");

  const { categoryName } = require("..");
  if (categoryName(2) !== "Cf") throw new Error(`categoryName(2) = ${categoryName(2)}`);

  const packs = new Tokenizer();
  // A fresh engine has no runtime profiles: compiled profiles are always available and are
  // not repeated here.
  if (packs.runtimeProfileTags().length !== 0) {
    throw new Error(`a fresh engine already has runtime profiles: ${packs.runtimeProfileTags()}`);
  }
  // The fixture is a real pack: installing it must turn its words into domain tokens and make
  // the pack's language the one those tokens resolve to.
  const sample = "\u0532\u0561\u0580\u0565\u0582";
  const before = packs.tokenize(sample, 0);
  if (before[0].sourceName === "domain_dict") {
    throw new Error("the word was a domain entry before any pack was installed");
  }
  packs.loadLanguagePack("../../data/testdata/xx-armn", "domain");
  const after = packs.tokenize(sample, 0);
  if (after.length !== 1 || after[0].sourceName !== "domain_dict") {
    throw new Error(`after install: ${JSON.stringify(after.map((t) => [t.text, t.sourceName]))}`);
  }
  if (packs.languageOf(after[0]) !== "xx-Armn") {
    throw new Error(`language after install: ${packs.languageOf(after[0])}`);
  }

  const tags = packs.runtimeProfileTags();
  if (tags.length !== 1 || tags[0] !== "xx-Armn") {
    throw new Error(`runtime profiles after install: ${JSON.stringify(tags)}`);
  }

  let rejected = false;
  try {
    packs.loadLanguagePack("./does-not-exist");
  } catch (error) {
    rejected = true;
  }
  if (!rejected) throw new Error("a missing language pack was accepted");
  if (typeof packs.addLexicon !== "function" || typeof packs.loadLexiconDict !== "function") {
    throw new Error("the lexicon APIs are not exposed");
  }
  packs.close();
}

// Script-to-language routing and per-sentence tokenization.
{
  const router = new Tokenizer();
  const han = router.tokenize("\u5357\u4eac\u5e02", 0);
  if (router.languageOf(han[0]) !== "zh-Hans") {
    throw new Error(`Han resolved to ${router.languageOf(han[0])}`);
  }
  const latin = router.tokenize("abc", 0);
  if (router.languageOf(latin[0]) !== "en") {
    throw new Error(`Latin resolved to ${router.languageOf(latin[0])}`);
  }
  // An out-of-range id has no language rather than a wrong one.
  if (router.languageForScript(60000) !== undefined) {
    throw new Error("an out-of-range script id resolved");
  }
  // Every token reports its writing system; without it the lookup above is impossible.
  if (typeof han[0].script !== "number" || han[0].script === 0) {
    throw new Error("tokens do not carry a script id");
  }

  const document = "One. Two! Three?";
  const pairs = router.tokenizeSentences(document);
  if (pairs.length !== 3) {
    throw new Error(`tokenizeSentences returned ${pairs.length} pairs`);
  }
  if (pairs.map((pair) => pair.sentence).join("") !== document) {
    throw new Error("sentences did not rebuild the input");
  }
  for (const pair of pairs) {
    if (pair.tokens.length === 0) throw new Error(`no tokens for ${pair.sentence}`);
  }
  router.close();
}

// A missing domain bundle is an error, not a silent no-op.
{
  const engine = new Tokenizer();
  try {
    let rejected = false;
    try {
      engine.loadDomainBundle("does/not/exist");
    } catch (error) {
      rejected = true;
    }
    if (!rejected) throw new Error("a missing domain bundle was accepted");
  } finally {
    engine.close();
  }
}

// Rules can be switched at runtime, and a JSON profile can join a running engine.
{
  const engine = new Tokenizer();
  try {
    const url = "https://example.com/a?b=1";
    const withRules = engine.lcut(url);
    if (withRules.length !== 1) throw new Error(`with rules: ${JSON.stringify(withRules)}`);

    engine.setRuleConfig(0);
    if (engine.lcut(url).length <= 1) throw new Error("rules off did not change the URL");

    engine.setRuleConfig(RULE.ALL);
    if (engine.lcut(url).join("|") !== withRules.join("|")) {
      throw new Error("rules back on did not restore the URL");
    }

    engine.loadProfile(
      JSON.stringify({
        tag: "xx-Run",
        name: "run",
        scripts: ["armenian"],
        segmentation: "boundary",
        unknown: "run",
        fold: { form: "nfkc", case_fold: true },
        ngrams: { enabled: false }
      })
    );
    const tags = engine.runtimeProfileTags();
    if (tags.length !== 1 || tags[0] !== "xx-Run") throw new Error(`profiles: ${JSON.stringify(tags)}`);
    if (engine.language !== "zh-Hans") throw new Error("the primary language changed");
    const armenian = engine.lcut("\u0532\u0561\u0580\u0565\u0582 \u0561\u0577\u056d\u0561\u0580\u0570");
    if (armenian.length !== 2) throw new Error(`armenian: ${JSON.stringify(armenian)}`);
  } finally {
    engine.close();
  }
}

// A skewed connection table must reach the decoder, and clearing it must restore the baseline.
{
  const engine = new Tokenizer();
  try {
    const text = "\u7814\u7a76\u751f\u547d\u8d77\u6e90";
    const baseline = engine.lcut(text).join("|");
    engine.setBigramMatrix([50.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0], 8, 8);
    const reshaped = engine.lcut(text).join("|");
    if (reshaped === baseline) throw new Error("the table did not reach the decoder");
    engine.setBigramMatrix(null, 0, 0);
    if (engine.lcut(text).join("|") !== baseline) {
      throw new Error("clearing the table did not restore the baseline");
    }
    let rejected = false;
    try {
      engine.setBigramMatrix([1, 2, 3], 2, 2);
    } catch (error) {
      rejected = true;
    }
    if (!rejected) throw new Error("a wrong-sized table was accepted");
  } finally {
    engine.close();
  }
}

// A fresh engine reports no providers, and the call is usable at all.
{
  const engine = new Tokenizer();
  try {
    const providers = engine.pluginInfo;
    if (!Array.isArray(providers) || providers.length !== 0) {
      throw new Error(`pluginInfo: ${JSON.stringify(providers)}`);
    }
  } finally {
    engine.close();
  }
}

// The text-blob batch must agree with the object batch.
{
  const engine = new Tokenizer();
  try {
    const inputs = [
      "\u5357\u4eac\u5e02\u957f\u6c5f\u5927\u6865",
      "\u4ed6\u6765\u5230\u4e86\u7f51\u6613\u676d\u7814\u5927\u53a6",
      "don't stop",
      ""
    ];
    for (const threads of [0, 1, 8]) {
      const objects = engine.tokenizeBatch(inputs, 0, threads).map((row) => row.map((token) => token.text));
      const texts = engine.tokenizeBatchTexts(inputs, 0, threads);
      if (texts.length !== objects.length) throw new Error(`threads=${threads}: row count`);
      for (let row = 0; row < objects.length; row += 1) {
        if (texts[row].join("|") !== objects[row].join("|")) {
          throw new Error(`threads=${threads} row ${row}: ${JSON.stringify(texts[row])}`);
        }
      }
    }
  } finally {
    engine.close();
  }
}

// The lexicon count shows whether a pack installed.
{
  const engine = new Tokenizer();
  try {
    const before = engine.lexiconCount;
    if (before < 1) throw new Error(`primary lexicon missing: ${before}`);
    engine.loadLanguagePack(path.join(__dirname, "..", "..", "..", "data", "testdata", "xx-armn"), "domain");
    if (engine.lexiconCount !== before + 1) {
      throw new Error(`pack did not attach a lexicon: ${before} -> ${engine.lexiconCount}`);
    }
  } finally {
    engine.close();
  }
}

// The compiled languages can be listed, so a caller need not hardcode them.
{
  const languages = availableLanguages();
  if (languages.length < 19) throw new Error(`only ${languages.length} languages`);
  for (const expected of ["zh-Hans", "ja", "ko", "th", "ar", "en"]) {
    if (!languages.includes(expected)) throw new Error(`${expected} missing`);
  }
}

// The batch path handles the same edges the other bindings are held to.
{
  const engine = new Tokenizer();
  try {
    const empty = engine.tokenizeBatch([], 0, 0);
    if (!Array.isArray(empty) || empty.length !== 0) {
      throw new Error(`empty batch: ${JSON.stringify(empty)}`);
    }

    const rows = engine.tokenizeBatch(["\u5357\u4eac\u5e02", "", "\u957f\u6c5f\u5927\u6865"], 0, 8);
    if (rows.length !== 3 || rows[0].length !== 1 || rows[1].length !== 0 || rows[2].length !== 1) {
      throw new Error(`rows: ${JSON.stringify(rows.map((row) => row.length))}`);
    }

    const single = ["\u5357\u4eac\u5e02", "\u957f\u6c5f\u5927\u6865"].map((text) =>
      engine.tokenize(text, 0).map((token) => token.text)
    );
    for (const threads of [1, 64, 1000]) {
      const batched = engine
        .tokenizeBatch(["\u5357\u4eac\u5e02", "\u957f\u6c5f\u5927\u6865"], 0, threads)
        .map((row) => row.map((token) => token.text));
      if (JSON.stringify(batched) !== JSON.stringify(single)) {
        throw new Error(`threads=${threads}: ${JSON.stringify(batched)}`);
      }
    }
  } finally {
    engine.close();
  }
}

// Choosing a compiled language, which the addon could not do at all before.
{
  const japanese = new Tokenizer({ language: "ja" });
  if (japanese.language !== "ja") throw new Error(`language = ${japanese.language}`);
  const words = japanese.lcut("\u6771\u4eac\u90fd\u306f\u65e5\u672c\u306e\u9996\u90fd\u3067\u3059\u3002");
  const expected = ["\u6771\u4eac\u90fd", "\u306f", "\u65e5\u672c", "\u306e", "\u9996\u90fd", "\u3067\u3059", "\u3002"];
  if (words.join("|") !== expected.join("|")) {
    throw new Error(`ja tokens: ${JSON.stringify(words)}`);
  }
  // The shipped Chinese dictionary must not be attached to another language: the loader checks
  // the fold, so construction would fail rather than segment badly.
  japanese.close();

  const english = new Tokenizer({ language: "en" });
  if (english.lcut("don't stop").join("|") !== "don't|stop") {
    throw new Error("en tokens are wrong");
  }
  english.close();

  // Both options name the primary language; refusing beats silently preferring one.
  let rejected = false;
  try {
    new Tokenizer({ language: "ja", profileJson: "{}" });
  } catch (error) {
    rejected = /not both/.test(error.message);
  }
  if (!rejected) throw new Error("language and profileJson were accepted together");
}

// A profile supplied as data becomes the engine's primary language.
{
  const profile = JSON.stringify({
    tag: "xx-Armn",
    name: "armn",
    scripts: ["armenian"],
    segmentation: "boundary",
    fold: { form: "nfkc", case_fold: true },
    unknown: "run",
    ngrams: { enabled: false }
  });
  const fromProfile = Tokenizer.fromProfile(profile);
  if (fromProfile.language !== "xx-Armn") {
    throw new Error(`fromProfile language = ${fromProfile.language}`);
  }
  const words = fromProfile.lcut("\u0532\u0561\u0580\u0565\u0582");
  if (words.length !== 1) throw new Error(`fromProfile tokens: ${JSON.stringify(words)}`);
  fromProfile.close();
}

// The engine reports its own primary language rather than a constructor default.
{
  const engine = new Tokenizer();
  if (engine.language !== "zh-Hans") {
    throw new Error(`language = ${engine.language}`);
  }
  engine.close();
}

// Sentence splitting is engine-free and script-neutral.
{
  const split = require("..").splitSentences;
  const latin = split("One. Two! Three?");
  if (latin.join("|") !== "One. |Two! |Three?") {
    throw new Error(`latin sentence split failed: ${JSON.stringify(latin)}`);
  }
  // SB8: a period after a lowercase word does not end the sentence.
  if (split("e.g. this stays together.").length !== 1) {
    throw new Error("SB8 abbreviation handling failed");
  }
  const quoted = 'He said "hi." Then he left.';
  if (split(quoted).join("") !== quoted) {
    throw new Error("sentences did not rebuild the input");
  }
  if (split("").length !== 0) throw new Error("empty input produced a sentence");
}

const tokenizer = new Tokenizer();

if (!(() => {
  try {
    tokenizer.tokenize({});
    return false;
  } catch (error) {
    return error instanceof TypeError && /text must be a string/.test(error.message);
  }
})()) throw new Error("tokenize accepted a non-string input");

function assertWords(text, expected) {
  const words = tokenizer.lcut(text);
  if (words.join("/") !== expected.join("/")) {
    throw new Error(`${text}: expected ${expected.join("/")}, got ${words.join("/")}`);
  }
}

function assertSearch(text, required, forbidden) {
  const words = tokenizer.tokenize(text, 2).map((token) => token.text);
  for (const word of required) {
    if (!words.includes(word)) throw new Error(`${text}: missing ${word} in ${words.join("/")}`);
  }
  for (const word of forbidden) {
    if (words.includes(word)) throw new Error(`${text}: unexpected ${word} in ${words.join("/")}`);
  }
}

assertWords("南京市长江大桥", ["南京市", "长江大桥"]);
assertWords("我们在日本东京做RAG中文检索实验", ["我们", "在", "日本", "东京", "做", "RAG", "中文", "检索", "实验"]);
assertWords("我爱北京天安门", ["我", "爱", "北京", "天安门"]);
assertWords("长春市长春节前发表讲话", ["长春", "市长", "春节前", "发表", "讲话"]);
assertWords("文档 秒", ["文档", "秒"]);
assertSearch("ChatGPT-5.5支持中文RAG检索。", ["ChatGPT-5.5", "中文", "RAG", "检索"], ["Ch", "Cha", "ha"]);
assertSearch("研究生命起源", ["研究", "生命", "起源"], ["研究生", "究生"]);
if (!tokenizer.lcut("研究生命起源", { mode: Mode.RECALL_SEARCH }).includes("研究生")) throw new Error("recall search missing candidate");
tokenizer.loadRulesJson('{"version":1,"rules":[{"name":"stock","kind":"prefixed_number","prefixes":["SH"],"digits":{"min":6,"max":6},"score":80}]}');
const stock = tokenizer.tokenize("买SH600519", Mode.ACCURATE).find((token) => token.text === "SH600519");
if (!stock || stock.source !== Source.RULE || stock.sourceName !== "rule" || stock.flags !== 1) {
  throw new Error(`bad custom rule token: ${JSON.stringify(stock)}`);
}
tokenizer.clearRules();
if (!fs.existsSync(hmmArtifactPath)) throw new Error(`missing HMM artifact: ${hmmArtifactPath}`);
if (!fs.existsSync(hmmManifestPath)) throw new Error(`missing HMM manifest: ${hmmManifestPath}`);
if (hmmManifest().quality.lattice_heldout.token_f1 < 0.98) throw new Error("bad HMM manifest quality");
if (!fs.existsSync(hmmPluginPath)) throw new Error(`missing HMM plugin: ${hmmPluginPath}`);
const hmmTokenizer = new Tokenizer();
hmmTokenizer.loadPlugin(hmmPluginPath, hmmArtifactPath);
const hmmWords = hmmTokenizer.lcut("并参与杭算项目");
if (hmmWords.join("/") !== "并/参与/杭算/项目") throw new Error(`HMM plugin inference failed: ${hmmWords.join("/")}`);
hmmTokenizer.close();
if (!fs.existsSync(entityArtifactPath)) throw new Error(`missing entity artifact: ${entityArtifactPath}`);
if (!fs.existsSync(entityManifestPath)) throw new Error(`missing entity manifest: ${entityManifestPath}`);
if (entityManifest().quality.test.f1 < 0.86) throw new Error("bad entity manifest quality");
if (!fs.existsSync(path.join(path.dirname(entityArtifactPath), "APACHE-2.0.txt"))) {
  throw new Error("missing Apache-2.0 license text");
}
if (!fs.existsSync(entityPluginPath)) throw new Error(`missing entity plugin: ${entityPluginPath}`);
const entityTokenizer = new Tokenizer();
entityTokenizer.loadPlugin(entityPluginPath, JSON.stringify({ artifact: entityArtifactPath }));
const entityTokens = entityTokenizer.tokenize("欧盟委员会", 0);
if (!entityTokens.some((token) => token.text === "欧盟委员会" && token.source === Source.PLUGIN && token.sourceName === "plugin")) {
  throw new Error(`entity plugin inference failed: ${JSON.stringify(entityTokens)}`);
}
entityTokenizer.close();

const preserveTokenizer = new Tokenizer({ preserveWhitespace: true });
if (preserveTokenizer.lcut("文档 秒").join("/") !== "文档/ /秒") throw new Error("preserveWhitespace failed");
preserveTokenizer.close();

console.log("node regression passed");
tokenizer.close();
tokenizer.close();
try {
  tokenizer.lcut("closed");
  throw new Error("closed tokenizer accepted lcut");
} catch (error) {
  if (!/tokenizer is closed/.test(error.message)) throw error;
}
