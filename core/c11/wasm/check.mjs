// Run on a candidate alone or compare every result with a reference module.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const [, , candidate, reference] = process.argv;
if (!candidate) throw new Error("usage: node check.mjs CANDIDATE.wasm [REFERENCE.wasm]");

function load(path) {
  const module = new WebAssembly.Module(readFileSync(path));
  assert.deepEqual(WebAssembly.Module.imports(module), [], `${path} must have no imports`);
  const api = new WebAssembly.Instance(module, {}).exports;
  assert(api.memory instanceof WebAssembly.Memory, `${path} must export memory`);
  for (const name of ["alloc", "free", "init", "add_word", "tokenize", "result_start", "result_end", "result_source"]) {
    assert.equal(typeof api[`demo_${name}`], "function", `${path} lacks demo_${name}`);
  }
  function call(fn, text, ...args) {
    const bytes = Buffer.from(text);
    const capacity = Math.max(1, bytes.length);
    const ptr = api.demo_alloc(capacity);
    assert(ptr, `${path} allocation failed`);
    try {
      new Uint8Array(api.memory.buffer, ptr, bytes.length).set(bytes);
      return fn(ptr, bytes.length, ...args);
    } finally {
      api.demo_free(ptr, capacity);
    }
  }
  return {
    init: tag => call(api.demo_init, tag),
    add: (word, score) => call(api.demo_add_word, word, score),
    tokenize(text) {
      const count = call(api.demo_tokenize, text);
      return Array.from({ length: count }, (_, i) => [
        api.demo_result_start(i), api.demo_result_end(i), api.demo_result_source(i),
      ]);
    },
  };
}

const words = [["武汉市", 100], ["长江大桥", 100], ["长江", 80], ["大桥", 80]];
const actual = load(candidate);
assert.equal(actual.add("武汉市", 100), 1);
assert.deepEqual(actual.tokenize("武汉市"), []);
assert.equal(actual.init("unknown"), 1);
assert.equal(actual.init("zh-Hans"), 0);
for (const [word, score] of words) assert.equal(actual.add(word, score), 0);
assert.equal(actual.init("unknown"), 1);
assert.deepEqual(actual.tokenize("武汉市长江大桥"), [[0, 9, 2], [9, 15, 2], [15, 21, 2]]);
assert.deepEqual(actual.tokenize(Buffer.from([0xff])), []);
assert.equal(actual.init("en-US"), 0);
assert.deepEqual(actual.tokenize("武汉市").map(row => row[1]), [3, 6, 9]);
assert.deepEqual(actual.tokenize("e.g.").map(row => row[1]), [4]);

if (reference) {
  const expected = load(reference);
  const tags = [
    "zh-Hans", "zh-Hant", "ja", "ko", "th", "km", "lo", "my", "en", "de", "fr",
    "es", "vi", "tr", "ru", "el", "ar", "he", "hi",
  ];
  const samples = [
    "", "武汉市长江大桥", "https://example.org/ok?ab=10 中文 3.14%", "Dr. X can't wait!!!",
    "e\u0301 👨‍👩‍👧‍👦 ไทย देवनागरी", "İstanbul カタカナ 한글 Русский Ελληνικά",
    "عَرَبِيّ עברית မြန်မာ ភាសាខ្មែរ ລາວ", "A".repeat(520) + "。武汉市",
  ];
  for (const tag of tags) {
    for (const api of [actual, expected]) {
      assert.equal(api.init(tag), 0, tag);
      for (const [word, score] of words) assert.equal(api.add(word, score), 0, word);
    }
    for (const text of samples) {
      assert.deepEqual(actual.tokenize(text), expected.tokenize(text), `${tag} ${text}`);
    }
  }
  console.log(`Wasm parity passed for ${tags.length * samples.length} cases`);
}
console.log("Wasm demo passed");
