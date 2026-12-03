use std::{env, path::PathBuf};

fn main() {
    let data = PathBuf::from(env::var("CARGO_MANIFEST_DIR").unwrap()).join("data");
    println!("cargo:rerun-if-changed={}", data.display());
    // Consumed by nexaloid-sys, which copies the data next to the executable.
    println!("cargo:data_dir={}", data.display());
}
