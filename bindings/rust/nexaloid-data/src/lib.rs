//! Runtime data for the Nexaloid tokenizer.
//!
//! The platform crates carry only native code. The dictionary and models live here because the
//! text dictionary alone compresses to about 3.8 MB, while the binary form of the same data is
//! 78 MB and compresses to 9.9 MB - which put `nexaloid-sys` at roughly 10.02 MB, against
//! crates.io's 10 MB limit.
//!
//! The text dictionary is parsed into the in-memory trie on first use. That costs roughly a
//! second per process; set `NEXALOID_DICT` to a prebuilt `nexaloid.nxdict` to skip it.
//!
//! ```no_run
//! let dictionary = nexaloid_data::dict_path();
//! println!("{}", dictionary.display());
//! ```

use std::path::{Path, PathBuf};

/// Root of the data shipped with this crate.
pub fn data_dir() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("data")
}

/// Dictionary this crate ships: `NEXALOID_DICT` if set, else the binary form when one was built,
/// else the text dictionary.
///
/// `nexaloid-sys` resolves the staged copy next to the executable for runtime use; these helpers
/// describe the crate contents and are what its build script publishes.
pub fn dict_path() -> PathBuf {
    if let Some(value) = std::env::var_os("NEXALOID_DICT") {
        return PathBuf::from(value);
    }
    let binary = data_dir().join("dict").join("nexaloid.nxdict");
    if binary.is_file() {
        return binary;
    }
    data_dir().join("dict").join("nexaloid.tsv")
}

pub fn hmm_dir() -> PathBuf {
    data_dir().join("hmm")
}

pub fn hmm_artifact_path() -> PathBuf {
    hmm_dir().join("bmes_hmm_wordhub_lattice.nxhmm")
}

pub fn entity_dir() -> PathBuf {
    data_dir().join("entity")
}

pub fn entity_artifact_path() -> PathBuf {
    entity_dir().join("entity_bmes_perceptron.nxbmes")
}

/// Whether the shipped dictionary is present, which a packaging test asserts.
pub fn is_populated() -> bool {
    dict_path().is_file()
}