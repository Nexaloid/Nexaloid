// Smoke test for the wasm32 module: build with `zig build wasm`, then run this file.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const wasmPath = path.resolve(here, "..", "zig-out", "bin", "nexaloid_wasm.wasm");
const module = await WebAssembly.compile(fs.readFileSync(wasmPath));
if (WebAssembly.Module.imports(module).length !== 0) {
  throw new Error("the wasm module must be self-contained (no imports)");
}
const instance = await WebAssembly.instantiate(module, {});
const api = instance.exports;
const memory = api.memory;

function allocate(text) {
  const encoded = new TextEncoder().encode(text);
  const ptr = api.demo_alloc(encoded.length);
  new Uint8Array(memory.buffer, ptr, encoded.length).set(encoded);
  return { ptr, encoded };
}

function withText(text, fn) {
  const { ptr, encoded } = allocate(text);
  try {
    return fn(ptr, encoded.length);
  } finally {
    api.demo_free(ptr, encoded.length);
  }
}

const status = withText("zh-Hans", (ptr, len) => api.demo_init(ptr, len));
if (status !== 0) throw new Error(`demo_init failed: ${status}`);

for (const [word, score] of [["武汉市", 100], ["长江大桥", 100], ["长江", 80], ["大桥", 80]]) {
  const code = withText(word, (ptr, len) => api.demo_add_word(ptr, len, score));
  if (code !== 0) throw new Error(`demo_add_word(${word}) failed: ${code}`);
}

const text = "武汉市长江大桥";
const count = withText(text, (ptr, len) => api.demo_tokenize(ptr, len));
const encoded = new TextEncoder().encode(text);
const tokens = [];
for (let i = 0; i < count; i += 1) {
  const start = api.demo_result_start(i);
  const end = api.demo_result_end(i);
  tokens.push(new TextDecoder().decode(encoded.slice(start, end)));
}
const expected = ["武汉市", "长江", "大桥"];
if (JSON.stringify(tokens) !== JSON.stringify(expected)) {
  throw new Error(`unexpected tokens: ${JSON.stringify(tokens)}`);
}
console.log(`wasm smoke PASS: ${tokens.join(" / ")} (${count} tokens)`);
