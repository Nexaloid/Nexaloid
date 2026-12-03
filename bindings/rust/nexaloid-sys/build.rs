use std::{
    env, fs,
    path::{Path, PathBuf},
};

fn copy_file(src: &Path, dst: &Path) {
    println!("cargo:rerun-if-changed={}", src.display());
    if !src.is_file() {
        panic!("missing runtime asset: {}", src.display());
    }
    fs::create_dir_all(dst.parent().expect("runtime asset parent")).unwrap();
    fs::copy(src, dst).unwrap_or_else(|err| {
        panic!(
            "failed to copy {} to {}: {err}",
            src.display(),
            dst.display()
        )
    });
}

fn profile_dir() -> PathBuf {
    let out_dir = PathBuf::from(env::var_os("OUT_DIR").expect("OUT_DIR"));
    // Cargo lays build output out as `<target>/<profile>/build/<pkg>[/<hash>]/out`
    // in both the old and the cargo 1.100+ nested layouts. The nearest ancestor
    // named "build" is cargo's build-script directory, so its parent is the
    // profile directory (which may be a custom profile name such as "portable").
    if let Some(dir) = out_dir
        .ancestors()
        .find(|path| path.file_name().is_some_and(|name| name == "build"))
        .and_then(Path::parent)
    {
        return dir.to_path_buf();
    }
    let profile = env::var("PROFILE").unwrap_or_else(|_| "debug".to_string());
    if let Some(dir) = out_dir
        .ancestors()
        .find(|path| path.file_name().and_then(|name| name.to_str()) == Some(profile.as_str()))
    {
        return dir.to_path_buf();
    }
    out_dir
        .ancestors()
        .nth(3)
        .expect("Cargo profile directory above OUT_DIR")
        .to_path_buf()
}

fn main() {
    let target = env::var("TARGET").unwrap_or_default();
    let manifest_dir = PathBuf::from(env::var("CARGO_MANIFEST_DIR").unwrap());
    let platform = if target.contains("windows") && target.contains("aarch64") {
        "windows-arm64"
    } else if target.contains("windows") {
        "windows-x64"
    } else if target.contains("apple-darwin") {
        if target.contains("aarch64") {
            "darwin-arm64"
        } else {
            "darwin-x64"
        }
    } else if target.contains("riscv64") {
        "riscv64"
    } else if target.contains("arm") && !target.contains("aarch64") {
        "linux-armv7"
    } else if target.contains("aarch64") {
        "linux-arm64"
    } else if target.contains("musl") {
        "linux-musl"
    } else {
        "linux-x64"
    };
    let native_dir = env::var(format!(
        "DEP_NEXALOID_PREBUILT_{}_NATIVE_DIR",
        platform.replace('-', "_").to_uppercase()
    ))
    .map(PathBuf::from)
    .unwrap_or_else(|_| manifest_dir.join("native").join(platform));
    let runtime_dir = profile_dir();

    let (core_name, extension) = if target.contains("windows") {
        ("nexaloid.dll", "dll")
    } else if target.contains("apple-darwin") {
        ("libnexaloid.dylib", "dylib")
    } else {
        ("libnexaloid.so", "so")
    };
    for name in [
        core_name.to_string(),
        format!("nexaloid_plugin_entity_bmes.{extension}"),
        format!("nexaloid_plugin_hmm_lattice.{extension}"),
    ] {
        copy_file(&native_dir.join(&name), &runtime_dir.join(name));
    }

    // Data lives in the nexaloid-data crate and is announced through DEP_NEXALOID_DATA_DATA_DIR.
    // It has to be copied next to the executable: the portability check deletes the source tree
    // before running the binary, so a manifest-relative path would not deploy.
    let source_data = env::var("DEP_NEXALOID_DATA_DATA_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|_| manifest_dir.join("data"));
    let data_dir = runtime_dir.join("nexaloid-data");
    for relative in [
        "dict/nexaloid.tsv",
        "dict/nexaloid.nxdict",
        "hmm/bmes_hmm_wordhub_lattice.nxhmm",
        "hmm/bmes_hmm_wordhub_lattice.nxhmm.sha256",
        "hmm/bmes_hmm_wordhub_lattice.manifest.json",
        "entity/entity_bmes_perceptron.nxbmes",
        "entity/entity_bmes_perceptron.nxbmes.sha256",
        "entity/entity_bmes_perceptron.manifest.json",
        "entity/APACHE-2.0.txt",
        "entity/MODEL_LICENSE.txt",
        "entity/THIRD_PARTY_NOTICES.txt",
    ] {
        let source = source_data.join(relative);
        if source.is_file() {
            copy_file(&source, &data_dir.join(relative));
        }
    }

    println!("cargo:rustc-link-search=native={}", native_dir.display());
}
