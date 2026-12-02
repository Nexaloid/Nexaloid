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
class Tokenizer extends native.Tokenizer {
  constructor(options = {}) {
    super(options.dictPath || (fs.existsSync(repoDictionary) ? repoDictionary : packagedDictionary), options.preserveWhitespace === true);
  }

  lcut(text, options = {}) {
    return super.lcut(text, options.mode || 0);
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
const SUPPORTED_CORE = ">=1.0,<2";

function coreSatisfies(required = SUPPORTED_CORE) {
  return native.coreSatisfies(required);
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

module.exports = {
  Tokenizer,
  SUPPORTED_CORE,
  coreSatisfies,
  runtimeVersion,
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
