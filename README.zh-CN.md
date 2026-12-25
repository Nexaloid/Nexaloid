# Nexaloid

[English](README.md) | [中文](README.zh-CN.md)

Nexaloid 是一个中文分词运行时。核心用 C11 实现，提供稳定的 C ABI，并带有 Python、Node.js、C++、Zig、Go 和 Rust 绑定。

面向需要正确性、吞吐和跨语言一致性的场景，例如搜索引擎、RAG 管道、电商商品库和文本分析。

---

## 支持的语言

核心内置十九个语言 profile。profile 决定文本如何折叠、单元如何切分、未知词采用什么策略、搜索如何扩展——所以同一个二进制对下列语言都能正确工作，无需分别构建：

| tag | 书写系统 | 说明 |
|---|---|---|
| `zh-Hans` | 汉字 | 词典，完整分词 |
| `zh-Hant` | 汉字 | 词典，繁体经由同一折叠 |
| `ja` | 汉字、假名 | lattice；已发布的语言包在 [`NexaloidJapanese`](https://github.com/Nexaloid/NexaloidJapanese) |
| `ko` | 谚文 | 词典；谚文音节保持完整 |
| `th` | 泰文 | lattice；已发布的语言包在 [`NexaloidThai`](https://github.com/Nexaloid/NexaloidThai) |
| `km` | 高棉文 | lattice；pilot 语言包已发布（`v0.1.0`，silver 金标）在 [`NexaloidKhmer`](https://github.com/Nexaloid/NexaloidKhmer) |
| `lo` | 老挝文 | lattice；pilot 语言包已发布（`v0.1.0`，silver 金标）在 [`NexaloidLao`](https://github.com/Nexaloid/NexaloidLao) |
| `my` | 缅甸文 | lattice；pilot 语言包已发布（`v0.1.0`，silver 金标）在 [`NexaloidMyanmar`](https://github.com/Nexaloid/NexaloidMyanmar) |
| `en` | 拉丁 | 树库式标点：`it.` 切成 `it` + `.`，缩写保留句点 |
| `de` `fr` `es` `vi` `tr` | 拉丁 | 逐语言折叠，含土耳其有点/无点 `i` |
| `ru` | 西里尔 | 词保持完整 |
| `el` | 希腊 | 词保持完整 |
| `ar` | 阿拉伯 | 音符与连字随基字 |
| `he` | 希伯来 | 词保持完整 |
| `hi` | 天城文 | 连字绝不拆开 |

`ja` 与 `th` 需要**语言包**（从对应语言仓的 release 下载的词典数据目录）才能达到测得的质量。不带包也能分词，但只有 profile 时粒度很粗（日语 0.5025 对 0.9471、泰语 0.0566 对 0.8480，边界 F1），Python 绑定遇到这种情况会警告一次。`km`、`lo`、`my` 的 pilot 包（`v0.1.0`）同样需要显式加载：它们各自过了对 silver 标注的 L1 门，但 silver 不是人工金标，所以停在 0.x。语言包需要显式加载：

```python
tokenizer = Tokenizer(language="ja")
tokenizer.load_language_pack("path/to/nexaloid-pack-ja-1.0.0")
```

### 哪些语言真的有证据

profile 能编译，不等于这门语言被测量过。下面是四种有冻结 gold 和发布门禁的语言，
由 [`NexaloidBench`](https://github.com/Nexaloid/NexaloidBench) 在同一份数据上与其他
分词器家族对比：

| 语言 | 我们的 F1 | 最强外部工具 | 测在哪 |
|---|---|---|---|
| 中文 | **0.7931** | jieba 0.7452、pkuseg 0.7450 | UD_Chinese-GSD test |
| 日文 | **0.9471** | 与语言包同粒度的 Sudachi C 为 0.9462；Sudachi A 0.9811 与 MeCab+UniDic 0.9911 切得更细 | UD_Japanese-GSD test |
| 泰文 | **0.8480** | attacut 0.8465 | UD_Thai-PUD test |
| 英文 | **0.9782** | Moses 0.9567、UAX #29 0.9457 | UD_English-EWT test |

其余十五个 profile 能正确分词，但没有质量结论。`km`、`lo`、`my` 在没有词典之前
按字素簇回退。

这十九种之外**仍然可以分词**：token 划分输入、各自带 `script_name`、`language_of` 报告 **`und`** 而不会编造标签：

```python
from nexaloid import Tokenizer

engine = Tokenizer(preserve_whitespace=True)
try:
    sample = "გამარჯობა მსოფლიო"
    tokens = engine.tokenize(sample)
    assert "".join(token.text for token in tokens) == sample
    assert all(token.script_name for token in tokens)
    assert engine.language_of(tokens[0]) == "und"
finally:
    engine.close()
```

语言包（`load_language_pack`）或运行时 profile（`load_profile`）可以把簇级切分变成词级切分，无需重建核心。

---

## Nexaloid 是什么

- 基于词典的中文分词引擎，使用双数组 trie 和 Viterbi 解码
- 提供保守的 **Search** 模式：只对 Accurate/Viterbi 最优路径做搜索扩展；另有 **RecallSearch** 模式用于对所有候选边进行更激进的召回
- 可解释的分词器：每个 token 都携带来源、偏移和分数
- 可选 CandidateProvider 插件 ABI；无插件时核心可独立运行
- `nexaloid` 命令行：不写代码即可分词，`--doctor` 报告安装状态
- C ABI 与所有语言绑定均保留 UTF‑8 字节偏移和 Unicode 字符偏移

---

## 快速开始

### 安装

| 注册表 | 包 | 命令 |
|---|---|---|
| PyPI | `nexaloid` | `pip install nexaloid`（会一并安装 `nexaloid-data`） |
| npm | `@nexaloid/nexaloid` | `npm install @nexaloid/nexaloid` |
| crates.io | `nexaloid` | `cargo add nexaloid` |
| Go modules | `github.com/Nexaloid/Nexaloid/bindings/go` | `go get github.com/Nexaloid/Nexaloid/bindings/go@v1.0.0` |
| 原生 SDK | C、C++、Zig | 从 [Releases](https://github.com/Nexaloid/Nexaloid/releases) 下载 `nexaloid-core-<version>-<platform>.zip` |

`pip install nexaloid` 会带上 `nexaloid-data`（78 MB 词典与模型）。如果用 `--no-deps`，请显式安装它；缺什么 `nexaloid --doctor` 会直接指出来。

词典、语言包、领域包都是独立发版的**数据**，不塞进 wheel：

| 内容 | 获取方式 | 用法 |
|---|---|---|
| 中文词典 | `pip install nexaloid-data`，或 [NexaloidDict releases](https://github.com/Nexaloid/NexaloidDict/releases) 的 `dict-v<版本>` | `Tokenizer()` |
| 日语包 1.0.0 | [`nexaloid-pack-ja-1.0.0.zip`](https://github.com/Nexaloid/NexaloidJapanese/releases/latest/download/nexaloid-pack-ja-1.0.0.zip) | `Tokenizer(language="ja").load_language_pack(<目录>)` |
| 泰语包 1.0.0 | [`nexaloid-pack-th-1.0.0.zip`](https://github.com/Nexaloid/NexaloidThai/releases/latest/download/nexaloid-pack-th-1.0.0.zip) | `Tokenizer(language="th").load_language_pack(<目录>)` |
| 高棉语 pilot 包 0.1.0 | [`nexaloid-pack-km-0.1.0.zip`](https://github.com/Nexaloid/NexaloidKhmer/releases/latest/download/nexaloid-pack-km-0.1.0.zip) | `Tokenizer(language="km").load_language_pack(<目录>)` |
| 老挝语 pilot 包 0.1.0 | [`nexaloid-pack-lo-0.1.0.zip`](https://github.com/Nexaloid/NexaloidLao/releases/latest/download/nexaloid-pack-lo-0.1.0.zip) | `Tokenizer(language="lo").load_language_pack(<目录>)` |
| 缅甸语 pilot 包 0.1.0 | [`nexaloid-pack-my-0.1.0.zip`](https://github.com/Nexaloid/NexaloidMyanmar/releases/latest/download/nexaloid-pack-my-0.1.0.zip) | `Tokenizer(language="my").load_language_pack(<目录>)` |
| 金融领域包 | [NexaloidFinance releases](https://github.com/Nexaloid/NexaloidFinance/releases) | `Tokenizer.load_domain_bundle(<目录>)`，且核心需满足包声明的 `compat.core` |

每个 zip 都带 `manifest.json` 与 `.sha256`。语言包解压后是一个目录，把它传给 `load_language_pack`。

当前版本是 **2026.1209.0**。同一版本下所有包版本一致，而发布由标签驱动：推送 `core-v<版本>` 即运行打包流水线——GitHub Release、PyPI、npm 与 crates.io 因此不会彼此漂移。

### 两条版本线

有两个数字都在描述运行时，但含义不同：

- **发布线** `2026.1209.0`：标签发布出来的版本，也是所有包携带的版本。
- **运行时线** `2.4.0`：原生库通过 `nx_runtime_version()` 报告、`core_satisfies()` 用来比较的版本。

日期形态的发布保留仓库里的运行时版本，并由它推导绑定接受的范围，因此 `2026.1209.0` 携带 `2.4.0` 运行时；领域包声明 `core >=2.0,<3`，可以直接加载。语义标签（`core-v2.5.0`）会同时移动两条线；`set_release_version.py --runtime-version` 是显式覆盖。语言包只是数据，不含这类兼容声明。

### 命令行

Python 包会安装一个 `nexaloid` 脚本（未加入 PATH 时可用 `python -m nexaloid`）：

```powershell
nexaloid "南京市长江大桥"                  # 空格分隔的词
echo 中文混排English | nexaloid -m search # 读 stdin，Search 模式
nexaloid --output json "南京市长江大桥"    # 词、偏移、词性、来源、分数
nexaloid --doctor                        # 装了什么、缺什么
```

### Python

```python
from nexaloid import Tokenizer

tokenizer = Tokenizer()
for token in tokenizer.tokenize("武汉市长江大桥"):
    print(token.text, token.start_byte, token.end_byte, token.source, token.score)

# jieba 兼容 API
import nexaloid.compat_jieba as jieba
print(jieba.lcut("研究生命起源"))
# ['研究', '生命', '起源']
```

```powershell
$env:PYTHONPATH = "$PWD\bindings\python\src"
python -c "import nexaloid.compat_jieba as jieba; print(jieba.lcut('武汉市长江大桥'))"
```

#### jieba API 兼容

已使用 jieba 的项目可以通过替换导入语句保留常见函数名：

```python
import nexaloid.compat_jieba as jieba
```

当前兼容的模块级 API 包括 `cut`、`lcut`、`cut_for_search`、`lcut_for_search`、`load_userdict`、`add_word`、`del_word` 和 `suggest_freq`。

`cut` 返回字符串迭代器，`lcut` 返回列表。`cut_for_search` 使用保守的 `Search` 模式，会避免如 `武汉市长江大桥` 中 `市长` 这类跨边界候选；需更激进召回时请直接使用原生 `Mode.RECALL_SEARCH`。`load_userdict` 接受 jieba 风格的 `word freq tag` 文本词典。`add_word` 传入 `tag` 时会警告：运行时 `nx_add_word` ABI 没有 tag 参数（带词性词条需来自词典），`use_paddle=True` 会抛出 `NotImplementedError`；`HMM=True` 会加载内置 BMES HMM 插件来恢复未知词。需要 offset、source、score 或批处理时，请直接使用 `nexaloid.Tokenizer`。

### Node.js

```javascript
const { Tokenizer } = require("@nexaloid/nexaloid");

const tokenizer = new Tokenizer();
console.log(tokenizer.lcut("武汉市长江大桥"));
// ['武汉市', '长江大桥']
tokenizer.close();
```

```powershell
cd bindings/node
npm run build
npm run test:binding
```

### C++

```cpp
#include <nexaloid.hpp>

NxConfig cfg{};
cfg.dict_path = "data/dict/nexaloid.tsv";   // 同样支持 .nxdict
nexaloid::Tokenizer tokenizer(cfg);
for (const auto& word : tokenizer.cut("武汉市长江大桥"))
    std::cout << word << "\n";
```

### Go

```go
tokenizer, _ := nexaloid.New("data/dict/nexaloid.tsv")
defer tokenizer.Close()
tokens, _ := tokenizer.Tokenize("武汉市长江大桥", nexaloid.Accurate)
```

### Rust

```rust
use nexaloid::{runtime_version, Mode, Tokenizer, VERSION};

assert_eq!(runtime_version()?, VERSION);
let tokenizer = Tokenizer::new_default()?;
let tokens = tokenizer.tokenize("武汉市长江大桥", Mode::Accurate)?;
```

每次创建 Rust engine 前都会比对 `nexaloid` crate、`nexaloid-sys` 与原生运行时版本。原生版本缺失或不一致时会在 engine 创建前失败；插件 ABI 与模型格式在加载插件时即时校验。

---

## 分词模式

| 模式 | 行为 |
|------|------|
| **Accurate** | Viterbi 最短路径解码；默认过滤纯空白 token（可通过 `preserve_whitespace` 关闭过滤） |
| **Search** | 完整保留 Accurate 最优路径上的非空白 token（包括单字及不同位置的重复词），再增加不跨路径边界的汉字 2‑gram / 3‑gram 扩展 |
| **RecallSearch** | 保留 Accurate 路径，再加入全部显式 lattice 候选及其汉字 2‑gram / 3‑gram 扩展，用于最大化召回 |
| **Full** | 为兼容 jieba 的 `cut_all` / 全模式 API 形状而保留；当前版本行为完全等同于 Accurate |

原始 `Search` / `RecallSearch` Token 输出保留位置信息，不按文本全局去重。`cut_for_search` 便利接口仍会过滤单字并按文本去重，以维持搜索词接口行为。

---

## 空白字符

Nexaloid 默认过滤纯空白 token，这通常更适合搜索和 RAG 管道。开启空白保留后，空格、tab、换行、全角空格等会作为独立 token 输出，便于需要还原输入形状的场景：

```python
tokenizer = Tokenizer(preserve_whitespace=True)
print(tokenizer.lcut("中文 English\t混排\n第二行"))
# ['中文', ' ', 'English', '\t', '混排', '\n', '第二行']
```

该开关同时通过 C ABI 的 `NxConfig.preserve_whitespace` 以及各语言绑定的构造参数暴露。

---

## 默认词典与格式

核心引擎同时支持文本格式（`.tsv`）和二进制 packed trie 格式（`.nxdict`）。  
`.nxdict` 体积紧凑（约 75 MiB），加载迅速，Windows 上可 mmap；`.tsv` 需逐行解析插入，启动较慢，主要用于开发和调试。生产环境推荐使用 `.nxdict`。

各语言绑定的默认构造行为：

| 语言 | 默认词典加载方式 |
|------|----------------|
| **Python** | `Tokenizer()` 优先查找包内 `nexaloid.nxdict`，回退到 `.tsv` |
| **Node.js** | `new Tokenizer()` 优先 `data/dict/nexaloid.nxdict`，找不到时回退 `nexaloid.tsv` |
| **命令行** | `nexaloid` 按与 `Tokenizer()` 相同的顺序解析词典，`--dict` 可覆盖 |
| **Rust** | `Tokenizer::new_default()` 加载内置 `nexaloid.nxdict` |
| **C++** | `Tokenizer(NxConfig{})` 不自动加载词典，需显式设置 `dict_path` |
| **Go** | `New("")` 不自动加载词典，需传入路径或使用 `NewWithOptions` |

### 磁盘布局

二进制格式为 `NXDICT4`，magic 自带版本，读取方不必猜：头部之后的各个表都从**八字节边界**开始，加载器会校验而不是假定。这一点很重要——v3 把第一张表放在第 22 字节，用对齐切片去读它属于未定义行为：x86 容忍，ARMv7 抛 `SIGBUS`，正是这样被发现的。现在遇到不对齐的文件会报错拒绝，而不是硬读。


---

## 内置规则配置

规则匹配器会为结构化 token 添加候选，例如 URL、email、ISO 时间戳、Windows 路径、IPv6、数字单位、`T+3日` 这样的市场日表达，以及 `GPT-5.5` 这样的混合 ASCII 术语。规则默认启用。

### 可配置的内置规则

| 规则名 | 识别示例 | 默认分数 |
|--------|----------|----------|
| `url` | `https://example.com/path` | 300.0 |
| `email` | `user@example.com` | 300.0 |
| `timestamp` | `2025-03-15T10:30:00` | 300.0 |
| `windows_path` | `C:\Users\name\file.txt` | 300.0 |
| `ipv6` | `::1`, `2001:db8::1` | 300.0 |
| `number_unit` | `100mg`, `5%` | 300.0 |
| `market_day` | `T+3日`, `T-1日` | 300.0 |
| `ascii_term` | `onnxruntime-gpu`, `GPT-5.5` | 3.0 |

分数是解码器内部权重，并非严格概率。Viterbi 解码时会将候选边的 `score` 与路径基础分数直接相加：300.0 的高分用于强保护（避免结构化 token 被切碎），3.0 的低分则容易被高分词典词条覆盖。

### 配置示例

```python
from nexaloid import Tokenizer

tokenizer = Tokenizer(rule_config={
    "ascii_term": False,        # 禁用 ascii_term 规则
    "scores": {
        "url": 120.0,
        "email": 120.0,
    },
})
```

> 规则配置仅控制规则生成的候选；base/user 词典中的词条仍可能覆盖同一片段并保留其来源。例如 `GPT-5.5` 若已在词典中，最终可能呈现 `source=base_dict`，尽管 `ascii_term` 规则也能提出同一跨度。

---

## 自定义规则

自定义规则以 JSON 定义，由 C11 核心解析，所有语言绑定行为一致。

### 支持的规则类型

| 类型 | 说明 | 示例 |
|------|------|------|
| `prefixed_number` | 前缀 + 数字 | `SH600519` |
| `charset_span` | 限定字符集连续片段 | 纯大写+数字 SKU |
| `ascii_chain` | 限定字符集，且必须包含指定子串 | `onnxruntime-gpu` |
| `number_unit` | 数字 + 单位 | `50mg`, `10%` |
| `literal_sequence` | 按顺序匹配 literal、数字或字符集 | `T+3日` 风格表达式 |
| `contains_span` | 左边界 + 中间字符集片段 + 右边界 | 领域特定包裹格式 |

公共字段：`name`、`kind`、`score`、`enabled`、`boundary`（取值 `none` / `ascii` / `ascii_or_han`）。

### JSON 规则示例

```json
{
  "version": 1,
  "rules": [
    {
      "name": "stock",
      "kind": "prefixed_number",
      "prefixes": ["SH", "SZ", "HK"],
      "digits": {"min": 4, "max": 6},
      "score": 80
    },
    {
      "name": "sku",
      "kind": "charset_span",
      "charset": "A-Z0-9-_",
      "min_len": 4,
      "max_len": 32,
      "score": 60
    },
    {
      "name": "model_name",
      "kind": "ascii_chain",
      "charset": "A-Za-z0-9.-",
      "must_contain": ["-", "."],
      "min_len": 4,
      "max_len": 32,
      "score": 80
    },
    {
      "name": "dose",
      "kind": "number_unit",
      "units": ["mg", "%", "mmol/L"],
      "score": 90
    }
  ]
}
```

### 加载接口

| 函数 | 说明 |
|------|------|
| `load_rules_json(json_str)` | 从 JSON 字符串加载规则 |
| `load_rules(file_path)` | 从 JSON 文件加载规则 |
| `clear_rules()` | 清空所有自定义规则 |

所有绑定（C、Node.js、C++、Zig、Go、Rust）均提供等效函数，并将 JSON 原样传递给核心，确保匹配行为一致。

### 自定义规则 token 的 flags

自定义规则产生的 token，其 `flags` 字段为 **JSON 规则数组中的 1‑based 索引**（第一条规则索引为 1）。该索引仅对自定义规则生效，不包含内置规则。禁用的规则仍占据数组位置，因此索引稳定，便于审计和调试。

### 审计工具

```powershell
python tools/rule_audit.py data/rules/v4_sample_rules.json data/badcases/rules_v4.json
```

---

## 架构

```text
UTF-8 text
  → Scanner（codepoints + byte/char offsets + class）
  → Dictionary Matcher（双数组 trie 遍历 + overlay trie）
  → Rule Matcher（内置/自定义规则）
  → CandidateProvider Plugins（可选 HMM/NER/领域候选）
  → Lattice（所有来自 dict/rule/plugin/unknown 的候选边）
  → Viterbi Decoder（全局最优路径）
  → Token Stream（过滤、偏移保持）
```

各语言绑定通过 `libnexaloid` 的 C ABI 调用分词器。默认原生库、HMM 和实体 BMES 插件以及[浏览器模块](core/c11/wasm/README.md)均使用 C11。保留 Zig 实现用于对照。

### 核心源文件

| `core/c11/` 下的文件 | 职责 |
|---|---|
| `runtime.c`、`batch.c` | 引擎生命周期、诊断、锁和批处理输出 |
| `utf8.c`、`unicode.c`、`breaks.c`、`segment.c` | Unicode 处理、原文偏移与分段 |
| `dict.c`、`profile.c`、`pack.c` | 词典、语言配置与语言包 |
| `rules.c`、`tokenize.c` | 规则、候选生成、约束与未登录词处理 |
| `lattice.c`、`output.c` | Viterbi 解码与四种输出模式 |
| `plugin.c`、`bundle.c`、`providers/` | 插件钩子、领域包与模型插件 |

---

## 功能

### 词典系统

| 特性 | 说明 |
|------|------|
| 基础词典 | 约 58.5 万词，双数组 trie；Windows 上可 mmap |
| 用户词典 | 运行时 overlay trie，支持 TSV 或二进制 NXDICT |
| 领域词典 | 通过 `NxConfig.domain_dict_path` 加载到独立 trie，token 来源为 `domain_dict` |
| NXDICT 二进制 | 紧凑 packed trie，约 75 MiB，加载快、可 mmap |

### 性能

| 特性 | 说明 |
|------|------|
| 批量分词 | 仅在未加载插件时使用多线程并行。加载任意插件（包括 HMM CandidateProvider）后，当前会串行执行，因为插件 ABI 尚未约定线程安全；回调仍严格按输入数组顺序输出，每条输入内 token 顺序不变 |
| 长文本分段 | 按句子边界切分为不超过 512 字符的片段 |
| lattice 索引 | 按起始字符 O(1) 查找候选边 |
| 线程模型 | 未加载插件时，同一 engine 可并发分词；加载插件后，除非所有插件都明确保证线程安全，否则调用方应自行串行化，因为插件 ABI 不提供该保证。分词期间不要调用 `nx_add_word` 或 `nx_reload_user_dict` |

### 跨语言一致性

所有绑定调用同一核心引擎。在相同输入和词典下，各语言产出的 token 文本和偏移应完全一致。

### 插件 ABI

`core/include/nexaloid_plugin.h` 定义了 8 类 hook 接口，当前仅 CandidateProvider 可用，其余为预留。

| Hook 类型 | ID | 说明 | 状态 |
|-----------|----|------|------|
| Candidate Provider | 1 | 向 lattice 注入额外候选边 | ✅ 已实现 |
| Boundary Scorer | 2 | 调整边界权重 | ❌ 预留 |
| Edge Scorer | 3 | 解码前调整边分数 | ✅ 已实现（ABI v3） |
| Token Filter | 4 | 过滤最终 token | ✅ 已实现（ABI v3） |
| Token Expander | 5 | 将 token 替换为子 Span | ✅ 已实现（ABI v3） |
| POS Tagger | 6 | 词性标注 | ❌ 预留 |
| Entity Recognizer | 7 | 实体识别 | ❌ 预留 |
| Normalizer | 8 | 文本归一化 | ❌ 预留 |

插件通过 `nx_load_plugin` 加载。ABI v2 会把 Scanner 已生成的码点、偏移、字符类别和 flags 直接交给 CandidateProvider，避免插件再次扫描 UTF-8；ABI v3 增加边打分与 token 过滤/扩展回调，加载器继续兼容 ABI v1/v2。Hook 插件是独立动态库：CandidateProvider 不能同时注册为过滤器。插件以字符偏移形式向 lattice 写入候选，核心会在 Viterbi 解码前映射回字节偏移。插件候选不能替换同 Span 的基础词典词，不能切穿或落在多字基础词内部；与用户词 Span 重叠时，除非两者完全相同，否则也会被拒绝。完整包含基础词的长 Span（实体超 Span）仍然允许。

只要加载了插件，批量分词默认串行；除非**所有**插件都在配置里声明线程安全：

```json
{"artifact":"data/hmm/bmes_hmm_wordhub_lattice.nxhmm","thread_safe":true}
```

只有当插件实例模型只读、每次调用独立分配时才能声明该标记。Python/JS/Go 绑定逐 token 回调会带来额外开销，即使核心开了多 worker，实测加速也可能有限。

### HMM 插件

可选 BMES HMM lattice artifact 位于：

```text
data/hmm/bmes_hmm_wordhub_lattice.nxhmm
data/hmm/bmes_hmm_wordhub_lattice.manifest.json
```

该 artifact 由 `NexaloidHMM` 项目生成，由 HMM CandidateProvider 插件消费，随 Python、Node.js、Rust 和 native SDK release 打包，绑定层为 opt‑in。

绑定暴露的内置 artifact 路径：

```python
from nexaloid import hmm_artifact_path, hmm_manifest
print(hmm_artifact_path())
print(hmm_manifest()["quality"]["lattice_heldout"]["token_f1"])
```

```javascript
const { hmmArtifactPath, hmmManifest } = require("@nexaloid/nexaloid");
console.log(hmmArtifactPath);
console.log(hmmManifest().quality.lattice_heldout.token_f1);
```

```rust
println!("{}", nexaloid::bundled_hmm_artifact_path().display());
```

HMM 插件配置示例（接受 artifact 路径或 JSON）。请传 JSON——裸路径无法携带 `thread_safe`，会让批量分词退回串行：

```json
{"artifact":"data/hmm/bmes_hmm_wordhub_lattice.nxhmm","hmm_score":-14.0,"lexicon_score":-5.0,"thread_safe":true}
```

Python 与 Node 绑定会代为生成该配置（`hmm_plugin_config()` / `hmmPluginConfig()`），并从 `manifest["runtime"]` 读取 `hmm_score` 与 `lexicon_score`，使发布二进制与绑定不会各说各话。`NexaloidHMM` 的 `check_nxhmm.py` 会把这块 manifest 与插件编译期默认值逐项比对。

`hmm_score` 是经验权重，直接作为候选边分数参与 Viterbi 解码（与规则分数、词典 log-probability 直接相加），用于控制未知词合并强度。默认值 -14.0 经过人工风险用例、WordHub 用例及结构化 token 探针审计（`tools/hmm_score_audit.py`），在召回与切分精度间取得平衡。

运行时指标请看 `manifest["runtime_plugin_baseline"]`，不是 `manifest["quality"]`：后者评的是比发布版更强的 Python 词典 lattice 解码器，且 WordHub heldout 与产物自带词典重叠 98.3%，HMM 解码通道在该集合上净增益为 0。详见 `NexaloidHMM/README.md`。

另外两个参数控制候选卫生：

| 参数 | 默认值 | 行为 |
|---|---|---|
| `lexicon_score` | `-5.0` | 词表候选分数。高于逐字回退（-10/字），低于普通词典词，因此提示不会切碎或压过更长的词典词。 |
| `max_unknown_len` | 产物头里的值（当前 `2`） | HMM 独有候选的最大字符数。超长解码直接丢弃，避免把多个已知词合并成一个长 token。 |

插件候选不能替换同 Span 的基础词典词，也不能切穿或落在多字基础词内部；完整包含基础词的长 Span 仍然允许（实体超 Span 依赖这条规则）。因此加载 HMM 后已知词的来源仍是 `base_dict`，只有真正的新词才标 `plugin`。插件级基线为 WordHub token F1 `0.9592`、精确命中 `360/400`（卫生规则前为 `0.9498`/`350`）。

### 实体 BMES 插件

`core/c11/providers/entity.c` 是面向实体名词的模型型 CandidateProvider。它通过 mmap 加载独立 `NexaloidBMES` 项目产出的 `.nxbmes` artifact，使用带字符、字符类别和 gazetteer 哈希特征的 O/B/M/E/S 平均感知机解码器，可以提出基础词典中不存在的实体候选，默认仍为显式启用。

源码仓库在核心库构建完成后，可用下面的命令构建并暂存原生插件：

```powershell
python tools/stage_assets.py
```

加载插件时可直接传入 artifact 路径，也可使用 JSON 配置：

```json
{"artifact":"data/entity/entity_bmes_perceptron.nxbmes","score_per_char":3.0,"edge_penalty":10.0,"min_margin":35.0,"min_chars":2,"max_chars":64,"flags":4,"thread_safe":true}
```

请传 JSON 而不是裸路径：`thread_safe` 只能在配置里声明，而该插件 init 之后不持有可变状态，漏掉这个标记会让批量分词无谓地串行化（8 线程批量实测慢 `1.26x`）。这些数值发布在 `manifest["runtime"]` 中，绑定会代为生成配置：

```python
from nexaloid import Tokenizer, entity_plugin_config, entity_plugin_path

tokenizer = Tokenizer()
tokenizer.load_plugin(entity_plugin_path(), entity_plugin_config())
```

每个解码实体都要通过 `min_margin` 的平均逐字符 emission margin 门槛；模型通用词表中已有的词不会再次作为实体输出。候选分数为 `min(400, score_per_char * margin - edge_penalty)`，因此长度本身不能稳定压过词典路径。插件会在加载时建立特征索引，并用高精度 gate 跳过缺少强实体信号文本的完整 Viterbi 推理。Unicode 空白和标点是硬边界；`·`、`-`、`‐`、`‑`、`&`、`/` 仅在两侧均为字母或数字时可保留在实体内部。ASCII 实体仍要求 ASCII 边界。输出 token 的 `source=plugin`，`flags` 默认为 `4`，与 HMM 插件使用的 `1`/`2` 不冲突。内置的 release-safe 模型只使用 THUOCL（MIT）、JD 评论（Apache-2.0）和确定性合成样本，manifest 中的 dev F1 为 `0.793487`、test F1 为 `0.864987`。运行时两道保守闸门（proposal gate 与 `min_margin`）使它更接近"高精度抽取器"而非"全量识别器"：对照人工 Span 标注实测精确率 `0.9355`/`0.9204`、召回率 `0.1815`/`0.1946`（dev/test）。只有插件声明 `thread_safe` 时批量分词才会并行，本插件已支持。

可用交错轮次和中位数门槛测量插件开销：

```powershell
python tools/entity_plugin_benchmark.py news.jsonl.gz --dict finance.tsv --rounds 7 --max-overhead 5
```

---

## C ABI

所有函数均以 `nx_` 前缀导出，头文件位于 `core/include/nexaloid.h`。

| 函数 | 用途 |
|------|------|
| `nx_runtime_version` | 返回原生运行时语义版本 |
| `nx_engine_new` | 创建引擎实例 |
| `nx_engine_free` | 销毁引擎 |
| `nx_tokenize` | 单条文本分词 |
| `nx_tokenize_batch` | 批量分词（可指定线程数） |
| `nx_add_word` | 运行时动态添加词条 |
| `nx_reload_user_dict` | 重新加载用户词典 |
| `nx_set_rule_config` | 设置内置规则启用掩码及分数 |
| `nx_load_rules_json` | 加载自定义规则 JSON |
| `nx_clear_rules` | 清空所有自定义规则 |
| `nx_load_plugin` | 加载动态插件 |

详细函数声明：

```c
NxStatus nx_engine_new(const NxConfig *config, NxEngine **out_engine);
void      nx_engine_free(NxEngine *engine);
NxStatus  nx_tokenize(NxEngine *engine, const char *text, size_t text_len,
                      NxMode mode, NxTokenCallback callback, void *user_data);
NxStatus  nx_tokenize_batch(NxEngine *engine, const char *const *texts,
                            const size_t *text_lens, size_t text_count,
                            NxMode mode, uint32_t thread_count,
                            NxBatchTokenCallback callback, void *user_data);
NxStatus  nx_add_word(NxEngine *engine, const char *word, size_t word_len,
                      uint32_t word_id, float score, uint16_t pos_id);
NxStatus  nx_reload_user_dict(NxEngine *engine, const char *user_dict_path);
NxStatus  nx_set_rule_config(NxEngine *engine, uint32_t enabled_mask,
                             const float *scores, size_t score_count);
NxStatus  nx_load_rules_json(NxEngine *engine, const char *json,
                             size_t json_len);
NxStatus  nx_clear_rules(NxEngine *engine);
NxStatus  nx_load_plugin(NxEngine *engine, const char *plugin_path,
                         const char *config_json);
```

`enabled_mask` 使用 `1u << NxRuleId`；默认值可传 `NX_RULE_ALL_MASK`。`scores` 可为 `NULL`，或提供按 `NxRuleId` 顺序排列的数组。

头文件：`core/include/nexaloid.h`、`core/include/nexaloid_plugin.h`

---

## Token 输出

每个 token 包含以下字段：

| 字段 | 说明 |
|------|------|
| `text` | 匹配到的子串 |
| `start_byte` / `end_byte` | 原始输入中的 UTF‑8 字节偏移 |
| `start_char` / `end_char` | Unicode 码点偏移 |
| `word_id` | 词典词 ID（unknown / rule token 为 0） |
| `pos_id` | 稳定词性 ID，`0` 表示未知，用 `nx_pos_tag_name` 解析 |
| `source` | 来源：`base_dict`、`user_dict`、`rule`、`unknown` 或 `plugin`；`domain_dict` 保留 |
| `flags` | 附加元数据；对于自定义规则 token，`flags` 为 JSON 规则数组的 1‑based 索引 |
| `score` | 解码器内部权重，越高越好；不同来源分数直接相加，不强制统一概率量纲 |

### 词性标注

词典词条从 TSV 第三列（或 NXDICT2 的词性区）携带 jieba 风格 tag。核心在 `core/c11/runtime.c` 维护稳定 ID 表：`0` 为未知，随后为 `a, ad, ag, an, b, c, d, df, dg, e, f, g, h, i, j, k, l, m, mg, mq, n, ng, nr, nrfg, nrt, ns, nt, nz, nx, o, p, q, r, rg, rr, rz, s, t, tg, u, ud, ug, uj, ul, uv, uz, v, vd, vg, vi, vn, vq, w, x, y, z, zg`，只允许追加。

`nx_pos_tag_name(uint16_t pos_id)` 返回静态 tag 名，`0` 或越界返回 `NULL`。Python 暴露 `token.pos`，Rust 为 `token.pos()`，Go 为 `token.Pos`，Node.js 为 `token.pos`，Zig 为 `token.posName()`；C/C++ 直接调用 ABI。运行时 `add_word(word, freq, tag)` 仍会警告，因为 `nx_add_word` ABI 没有 tag 参数；带词性词条请通过 TSV/NXDICT 词典提供。

---

## 词典管理

### 构建基础词典

```powershell
python tools/dict_builder.py --out data/dict/nexaloid.tsv
```

命令会自动发现已安装的 `jieba` 包；否则可通过 `--jieba-dict` 指定 `dict.txt`。`data/dict/demote.tsv` 会在 `overlay.tsv` 手工加权前降低噪声基础词的分数。

### 编译为二进制 NXDICT

```powershell
python tools/nxdict_builder.py data/dict/nexaloid.tsv data/dict/nexaloid.nxdict
```

构建器输出 `NXDICT4` 布局：头部声明折叠方式，每张表都从八字节边界开始，双数组元数据为 `(word_id, score)`，末尾追加按 `word_id - 1` 索引的 `uint16` 词性数组。加载器仍兼容旧 `NXDICT1`、`NXDICT2` 文件，但其 token 的 `pos_id` 为 `0`。

### 验证 overlay

```powershell
python tools/validate_overlay.py data/dict/overlay.tsv
```

### 维护者流程：导入 NexaloidData

> 普通用户无需关心此步骤。以下用于从外部 `NexaloidData` 仓库导入已审查的候选词条。

```powershell
python tools/import_nexaloid_data.py --data-root ../NexaloidData
python tools/validate_overlay.py data/dict/generated/overlay.generated.tsv
```

---

## 开发

使用 C11 编译器和 CMake 即可构建原生库和两个模型插件。下列命令适用于 Windows PowerShell 和 Ninja。交叉编译、Zig 对照与一致性检查见[构建指南](core/c11/README.md)。

```powershell
cd core
$build = ".work/native-$PID"
cmake -S . -B $build -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build $build
ctest --test-dir $build --output-on-failure
cmake --install $build --prefix "$build/install"
$env:NEXALOID_LIB = (Resolve-Path "$build/install/bin/nexaloid.dll").Path
cd ..

# Python 回归测试
$env:PYTHONPATH = "$PWD\bindings\python\src"
python tools\badcase_runner.py
python tools\validate_overlay.py
python tools\benchmark.py

cd bindings\go
go test ./nexaloid
```

## Benchmark

```powershell
$env:PYTHONPATH = "$PWD\bindings\python\src"
python tools\benchmark.py -n 1000
```

---

## 语言绑定

| 语言 | 目录 | 状态 |
|------|------|------|
| C | `core/include/` | 稳定 C ABI |
| Python | `bindings/python/` | jieba 兼容 API，支持 batch |
| Node.js | `bindings/node/` | N-API native addon |
| C++ | `bindings/cpp/` | RAII wrapper，header‑only |
| Zig | `bindings/zig/` | 基于 C ABI 的 SDK wrapper |
| Go | `bindings/go/` | cgo binding |
| Rust | `bindings/rust/` | safe wrapper + `-sys` crate |

### 使用 Native SDK（C / C++ / Zig）

1. 切换到对应 release 分支：`release/c`、`release/cpp` 或 `release/zig`
2. 从 [GitHub Releases](https://github.com/Nexaloid/Nexaloid/releases) 下载相同版本、相同平台的 zip 包
3. 解压后，将 zip 内的 `lib/` 目录复制到你 clone 的仓库根目录
4. 按示例编译运行

每个 SDK 包含头文件、平台 native library、示例和 `data/dict/nexaloid.nxdict`。

### 覆盖的平台

| 平台 |
|------|
| linux-x64 |
| windows-x64 |
| darwin-x64 |
| darwin-arm64 |
| linux-arm64 |
| windows-arm64 |
| linux-musl |
| linux-armv7 |
| riscv64 |

Python 和 npm 包仅覆盖其 pipeline 中实际构建并测试的平台。Rust 使用更细粒度的平台专用 native crate（如 `nexaloid-sys-linux-x64`），以符合 crates.io 大小限制。

---

## 文档

- **[Wiki](https://github.com/Nexaloid/Nexaloid/wiki)** —— 快速上手、语言矩阵、模式语义、词典格式与发布流程。
- **[Releases](https://github.com/Nexaloid/Nexaloid/releases)** —— SDK 归档，以及每个版本所依据的验证证据。
- **[已验证行为](https://github.com/Nexaloid/Nexaloid/wiki/Verified-Behaviour)** —— 发布前断言的一切，含本项目对自己施加的门禁契约。
- **`wiki/`** —— wiki 页面的源文件，与代码一同版本化，因此文档改动是可评审的 diff。
