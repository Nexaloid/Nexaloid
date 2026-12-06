const path = require("node:path");
const fs = require("node:fs");

const root = path.resolve(__dirname, "../..");
const platformArch = require("./platform");
const prebuildDir = path.join(__dirname, "prebuilds", platformArch);
const localBuild = path.join(__dirname, "build/Release/nexaloid_node.node");
if (process.platform === "win32" && fs.existsSync(localBuild)) {
  process.env.PATH = path.join(root, "core", "zig-out", "bin") + path.delimiter + process.env.PATH;
} else if (process.platform === "win32" && fs.existsSync(prebuildDir)) {
  process.env.PATH = prebuildDir + path.delimiter + process.env.PATH;
} else if (process.platform === "win32") {
  process.env.PATH = path.join(root, "core", "zig-out", "bin") + path.delimiter + process.env.PATH;
}

const prebuild = path.join(prebuildDir, "nexaloid_node.node");
const native = require(fs.existsSync(localBuild) ? localBuild : fs.existsSync(prebuild) ? prebuild : localBuild);
// Prefer the binary dictionary: the text one is parsed into a trie on every start, which
// measured ~900 ms instead of ~40 ms, and the resulting trie also tokenized slower
// (20.7k vs 37.7k texts/s on the benchmark corpus). Both files ship; the .tsv stays as a
// fallback for a source checkout that has not run stage_assets.
function preferredDict(directory) {
  const binary = path.join(directory, "nexaloid.nxdict");
  return fs.existsSync(binary) ? binary : path.join(directory, "nexaloid.tsv");
}
const packagedDictionary = preferredDict(path.join(__dirname, "data", "dict"));

// The shipped dictionary is a Chinese lexicon whose fold the loader checks. Attaching it to another
// language fails at construction, so a non-Chinese language must not get it.
function dictionaryFor(options) {
  if (options.dictPath) return options.dictPath;
  // A profile supplied as data, or a language other than Chinese, must not inherit the shipped
  // Chinese lexicon: the loader checks the fold and a mismatch is a hard error.
  if (options.profileJson) return undefined;
  const language = typeof options.language === "string" ? options.language : "zh-Hans";
  if (language.split(/[-_]/)[0].toLowerCase() !== "zh") return undefined;
  return fs.existsSync(repoDictionary) ? repoDictionary : packagedDictionary;
}
const repoDictionary = preferredDict(path.join(root, "data", "dict"));
const hmmArtifactName = "bmes_hmm_wordhub_lattice.nxhmm";
const hmmManifestName = "bmes_hmm_wordhub_lattice.manifest.json";
const packagedHmmArtifact = path.join(__dirname, "data", "hmm", hmmArtifactName);
const repoHmmArtifact = path.join(root, "data", "hmm", hmmArtifactName);
const packagedHmmManifest = path.join(__dirname, "data", "hmm", hmmManifestName);
const repoHmmManifest = path.join(root, "data", "hmm", hmmManifestName);
const hmmArtifactPath = fs.existsSync(repoHmmArtifact) ? repoHmmArtifact : packagedHmmArtifact;
const hmmManifestPath = fs.existsSync(repoHmmManifest) ? repoHmmManifest : packagedHmmManifest;
const hmmPluginName = process.platform === "win32"
  ? "nexaloid_plugin_hmm_lattice.dll"
  : process.platform === "darwin"
    ? "nexaloid_plugin_hmm_lattice.dylib"
    : "nexaloid_plugin_hmm_lattice.so";
const packagedHmmPlugin = path.join(prebuildDir, hmmPluginName);
const repoHmmPlugin = ["bin", "lib"]
  .map((dir) => path.join(root, "core", "zig-out", dir, hmmPluginName))
  .find((candidate) => fs.existsSync(candidate));
const hmmPluginPath = repoHmmPlugin || packagedHmmPlugin;
const entityArtifactName = "entity_bmes_perceptron.nxbmes";
const entityManifestName = "entity_bmes_perceptron.manifest.json";
const packagedEntityArtifact = path.join(__dirname, "data", "entity", entityArtifactName);
const repoEntityArtifact = path.join(root, "data", "entity", entityArtifactName);
const packagedEntityManifest = path.join(__dirname, "data", "entity", entityManifestName);
const repoEntityManifest = path.join(root, "data", "entity", entityManifestName);
const entityArtifactPath = fs.existsSync(repoEntityArtifact) ? repoEntityArtifact : packagedEntityArtifact;
const entityManifestPath = fs.existsSync(repoEntityManifest) ? repoEntityManifest : packagedEntityManifest;
const entityPluginName = process.platform === "win32"
  ? "nexaloid_plugin_entity_bmes.dll"
  : process.platform === "darwin"
    ? "nexaloid_plugin_entity_bmes.dylib"
    : "nexaloid_plugin_entity_bmes.so";
const packagedEntityPlugin = path.join(prebuildDir, entityPluginName);
const repoEntityPlugin = ["bin", "lib"]
  .map((dir) => path.join(root, "core", "zig-out", dir, entityPluginName))
  .find((candidate) => fs.existsSync(candidate));
const entityPluginPath = repoEntityPlugin || packagedEntityPlugin;
const Source = Object.freeze({
  BASE_DICT: 1,
  USER_DICT: 2,
  DOMAIN_DICT: 3,
  RULE: 4,
  UNKNOWN: 5,
  PLUGIN: 6
});

// JavaScript stays as a convenience shell; segmentation is implemented by the native addon.
const scriptName = native.scriptName;
const categoryName = native.categoryName;
const posTagId = native.posTagId;

class Tokenizer extends native.Tokenizer {
  constructor(options = {}) {
    // Refuse a core outside the declared range instead of producing tokens from a mismatched
    // ABI: `requireCore` existed but nothing called it, so a stale native library was only
    // visible as wrong offsets.
    requireCore();
    super(
      dictionaryFor(options),
      options.preserveWhitespace === true,
      options.profileJson,
      options.language
    );
  }

  /// Create an engine whose primary language is defined by a profile JSON document.
  ///
  /// This is how a language that exists only as data becomes an engine's primary language: its
  /// segmentation policy, folding, unknown-word strategy, and search expansion all come from the
  /// document instead of the compiled registry.
  static fromProfile(profileJson, options = {}) {
    return new Tokenizer({ ...options, profileJson });
  }

  lcut(text, options = {}) {
    return super.lcut(text, options.mode || 0);
  }

  /// BCP 47 tag of the language profile this engine uses for a script id, or undefined.
  ///
  /// `token.script` says which writing system a token is in; this says which language policy
  /// that system falls under for this engine, including a profile a language pack registered.
  languageOf(token) {
    return this.languageForScript(token.script);
  }

  /// Tokenize a document one sentence at a time.
  ///
  /// Each entry carries the sentence text and its tokens, with offsets relative to the
  /// sentence — what a per-sentence pipeline wants.
  tokenizeSentences(text, mode = 0) {
    return splitSentences(text).map((sentence) => ({
      sentence,
      tokens: super.tokenize(sentence, mode),
    }));
  }

  /// BCP 47 tag of this engine's primary language profile.
  ///
  /// The engine is the authority: a profile supplied as JSON reports its own tag, not the
  /// default the constructor would otherwise have assumed.
  /// Number of lexicons attached to this engine, including the primary one.
  ///
  /// This is how a caller confirms that a language pack actually installed: a pack that failed to
  /// load leaves the count unchanged, and nothing else reports it.
  get lexiconCount() {
    return super.lexiconCount();
  }

  /// Describe the providers loaded on this engine, in load order.
  ///
  /// Without this a caller cannot tell which provider answered a token, nor what config keys it
  /// accepts, without reading each plugin's README.
  get pluginInfo() {
    return super.plugins();
  }

  get language() {
    return super.language();
  }

  /// BCP 47 tags of the profiles this engine registered at runtime.
  ///
  /// Compiled profiles are always available and are not repeated here; this lists what was
  /// added afterwards, one entry per language a pack brought.
  runtimeProfileTags() {
    return super.runtimeProfileTags();
  }

  /// Install a language pack directory (`pack.json`, a lexicon, an optional matrix).
  ///
  /// The pack's tag must resolve to a compiled profile or its own `profile.json`, and its
  /// lexicon must have been folded with that profile's fold. Packs are script-scoped: they add
  /// a lexicon rather than replacing the primary one. `kind` names the token source the pack
  /// reports: "base", "domain", or "user".
  loadLanguagePack(packDir, kind = "base") {
    return super.loadLanguagePack(packDir, kind);
  }

  /// Add a script-scoped lexicon for `profileTag` and return its index.
  addLexicon(profileTag) {
    return super.addLexicon(profileTag);
  }

  /// Load one lexicon file into a lexicon slot.
  loadLexiconDict(index, path, kind = 0) {
    return super.loadLexiconDict(index, path, kind);
  }

  cutForSearch(text) {
    const seen = new Set();
    return super.lcut(text, 2)
      .filter((word) => word.length > 1 && !seen.has(word) && seen.add(word));
  }

  loadPlugins(dir, config) {
    const ext = process.platform === "win32" ? ".dll" : process.platform === "darwin" ? ".dylib" : ".so";
    for (const name of fs.readdirSync(dir).sort()) {
      if (name.startsWith("nexaloid_plugin") && name.endsWith(ext)) {
        this.loadPlugin(path.join(dir, name), config);
      }
    }
  }

  loadRules(file) {
    this.loadRulesJson(fs.readFileSync(file, "utf8"));
  }
}

function hmmRuntimeParams() {
  // The release manifest is the source of truth for candidate scores, mirroring the
  // Python binding, so a package cannot ship scores the plugin disagrees with.
  const fallback = { hmm_score: -14.0, lexicon_score: -5.0 };
  let runtime = null;
  try {
    runtime = JSON.parse(fs.readFileSync(hmmManifestPath, "utf8")).runtime;
  } catch {
    runtime = null;
  }
  if (!runtime || typeof runtime !== "object") return fallback;
  for (const key of Object.keys(fallback)) {
    if (typeof runtime[key] === "number") fallback[key] = runtime[key];
  }
  return fallback;
}

// Pass this to loadPlugin instead of the bare artifact path: a string config cannot
// carry thread_safe, which leaves nx_tokenize_batch serialized.
function hmmPluginConfig(artifact = hmmArtifactPath) {
  const runtime = hmmRuntimeParams();
  return JSON.stringify({
    artifact: String(artifact),
    hmm_score: runtime.hmm_score,
    lexicon_score: runtime.lexicon_score,
    thread_safe: true,
  });
}

function entityRuntimeParams() {
  // Mirrors the Python binding: the release manifest carries the runtime knobs, so the
  // package cannot ship scores the plugin binary disagrees with.
  const fallback = { score_per_char: 3.0, edge_penalty: 10.0, min_margin: 35.0 };
  let runtime = null;
  try {
    runtime = JSON.parse(fs.readFileSync(entityManifestPath, "utf8")).runtime;
  } catch {
    runtime = null;
  }
  if (!runtime || typeof runtime !== "object") return fallback;
  for (const key of Object.keys(fallback)) {
    if (typeof runtime[key] === "number") fallback[key] = runtime[key];
  }
  return fallback;
}

// Prefer this over the bare artifact path: a string config cannot carry thread_safe, and
// the entity provider is stateless after init, so omitting it serializes batch tokenization.
function entityPluginConfig(artifact = entityArtifactPath) {
  const runtime = entityRuntimeParams();
  return JSON.stringify({
    artifact: String(artifact),
    score_per_char: runtime.score_per_char,
    edge_penalty: runtime.edge_penalty,
    min_margin: runtime.min_margin,
    thread_safe: true,
  });
}

// The package is date-versioned, so its number says when it was built rather than what it
// works with. Compatibility is this range, and the native core decides it.
const SUPPORTED_CORE = ">=2.0,<3";

function coreSatisfies(required = SUPPORTED_CORE) {
  return native.coreSatisfies(required);
}

/// Split text into sentences with the UAX #29 rules.
///
/// Script-neutral, and needs no tokenizer: Latin abbreviations, CJK full stops, and Arabic
/// question marks go through the same rules. The pieces concatenate back to the input.
function splitSentences(text) {
  return native.splitSentences(text);
}

function runtimeVersion() {
  return native.runtimeVersion();
}

function requireCore(required = SUPPORTED_CORE) {
  if (coreSatisfies(required)) return;
  throw new Error(
    `native runtime ${runtimeVersion()} does not satisfy ${required}; ` +
      "install a @nexaloid/nexaloid build that supports this core, or downgrade the core"
  );
}

/// BCP 47 tags of every language profile compiled into this build.
///
/// A caller cannot hardcode a language list that stays true, and the runtime already knows it.
const availableLanguages = () => native.availableLanguages();

/// Built-in rule ids for `setRuleConfig`, and a mask enabling all of them.
const RULE = Object.freeze({
  URL: 0,
  EMAIL: 1,
  TIMESTAMP: 2,
  WINDOWS_PATH: 3,
  IPV6: 4,
  NUMBER_UNIT: 5,
  MARKET_DAY: 6,
  ASCII_TERM: 7,
  ALL: (1 << 8) - 1
});

module.exports = {
  Tokenizer,
  RULE,
  availableLanguages,
  SUPPORTED_CORE,
  coreSatisfies,
  runtimeVersion,
  splitSentences,
  scriptName,
  posTagId,
  categoryName,
  requireCore,
  hmmArtifactPath,
  hmmManifestPath,
  hmmManifest: () => JSON.parse(fs.readFileSync(hmmManifestPath, "utf8")),
  hmmRuntimeParams,
  hmmPluginConfig,
  hmmPluginPath,
  entityArtifactPath,
  entityManifestPath,
  entityManifest: () => JSON.parse(fs.readFileSync(entityManifestPath, "utf8")),
  entityRuntimeParams,
  entityPluginConfig,
  entityPluginPath,
  Source,
  Mode: {
    ACCURATE: 0,
    FULL: 1,
    SEARCH: 2,
    RECALL_SEARCH: 3
  }
};
