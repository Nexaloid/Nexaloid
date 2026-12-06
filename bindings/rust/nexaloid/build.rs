use std::{
    env, fs,
    path::{Path, PathBuf},
};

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
    // Prefer the directory announced by nexaloid-data; fall back to a locally staged tree so a
    // checkout without the data crate staged still builds.
    let source = env::var("DEP_NEXALOID_DATA_DATA_DIR")
        .map(|dir| PathBuf::from(dir).join("entity"))
        .unwrap_or_else(|_| {
            PathBuf::from(env::var("CARGO_MANIFEST_DIR").unwrap()).join("data/entity")
        });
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
