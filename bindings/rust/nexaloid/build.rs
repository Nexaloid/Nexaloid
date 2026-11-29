use std::{env, fs, path::PathBuf};

fn profile_dir() -> PathBuf {
    let out_dir = PathBuf::from(env::var_os("OUT_DIR").expect("OUT_DIR"));
    let profile = env::var("PROFILE").unwrap_or_else(|_| "debug".to_string());
    // Cargo 1.100 nests build output as `build/<pkg>/<hash>/out`, so counting
    // ancestors is unreliable. The profile directory is the ancestor named after
    // the active profile ("debug", "release", or a custom profile name).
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
    let source = PathBuf::from(env::var("CARGO_MANIFEST_DIR").unwrap()).join("data/entity");
    let destination = profile_dir().join("nexaloid-data/entity");
    for name in [
        "entity_bmes_perceptron.nxbmes",
        "entity_bmes_perceptron.nxbmes.sha256",
        "entity_bmes_perceptron.manifest.json",
        "APACHE-2.0.txt",
        "MODEL_LICENSE.txt",
        "THIRD_PARTY_NOTICES.txt",
    ] {
        let src = source.join(name);
        let dst = destination.join(name);
        println!("cargo:rerun-if-changed={}", src.display());
        if !src.is_file() {
            panic!("missing runtime asset: {}", src.display());
        }
        fs::create_dir_all(dst.parent().expect("runtime asset parent")).unwrap();
        fs::copy(&src, &dst).unwrap_or_else(|err| {
            panic!(
                "failed to copy {} to {}: {err}",
                src.display(),
                dst.display()
            )
        });
    }
}
