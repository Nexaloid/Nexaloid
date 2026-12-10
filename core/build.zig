const std = @import("std");

pub fn build(b: *std.Build) void {
    const target = b.standardTargetOptions(.{});
    const optimize = b.standardOptimizeOption(.{});

    // Zig 0.17 removed `@cImport`; the C surface is translated here once and shared by
    // every module that talks to libc or the OS loading API.
    const c_translate = b.addTranslateC(.{
        .root_source_file = b.path("src/c_headers.h"),
        .target = target,
        .optimize = optimize,
    });
    const c_mod = c_translate.createModule();

    const lib_mod = b.createModule(.{
        .root_source_file = b.path("src/nexaloid_ffi.zig"),
        .target = target,
        .optimize = optimize,
        .link_libc = true,
    });
    lib_mod.addImport("c", c_mod);
    const lib = b.addLibrary(.{
        .linkage = .dynamic,
        .name = "nexaloid",
        .root_module = lib_mod,
    });
    b.installArtifact(lib);

    {
        const static_mod = b.createModule(.{
            .root_source_file = b.path("src/nexaloid_ffi.zig"),
            .target = target,
            .optimize = optimize,
            .link_libc = true,
        });
        static_mod.addImport("c", c_mod);
        const static_lib = b.addLibrary(.{
            .linkage = .static,
            .name = "nexaloid",
            .root_module = static_mod,
        });
        // Carry compiler-rt inside the archive. Without it a consumer linking `libnexaloid.a` has to
        // supply `roundq` and friends itself — the Windows cgo directive had learned to pass
        // -lquadmath, and Linux and macOS had no equivalent, which is how CI found this.
        static_lib.bundle_compiler_rt = true;
        // Windows gives both the DLL import library and the static archive the name
        // `nexaloid.lib`, and whichever step installed last won. Packaging then read a different
        // library on different runs (an import library one time, a 4 MB static archive the next),
        // which also made the examples link differently. Name the static archive `libnexaloid.a`
        // everywhere; MinGW's convention, and what package_native_sdk expects.
        const static_install = b.addInstallArtifact(static_lib, .{
            .dest_sub_path = if (target.result.os.tag == .windows) "libnexaloid.a" else null,
        });
        b.getInstallStep().dependOn(&static_install.step);
    }

    const test_mod = b.createModule(.{
        .root_source_file = b.path("src/root.zig"),
        .target = target,
        .optimize = optimize,
        .link_libc = true,
    });
    test_mod.addImport("c", c_mod);
    const tests = b.addTest(.{ .root_module = test_mod });

    const run_tests = b.addRunArtifact(tests);
    const test_step = b.step("test", "Run core tests");
    test_step.dependOn(&run_tests.step);

    // A self-contained wasm32 module for the browser demo: no imports, its own memory,
    // and only the tokenizer surface. The wrapper adds words at runtime, so the demo
    // does not need to ship the 580k-entry dictionary.
    const wasm = b.addExecutable(.{
        .name = "nexaloid_wasm",
        .root_module = b.createModule(.{
            .root_source_file = b.path("src/wasm_ffi.zig"),
            .target = b.resolveTargetQuery(.{ .cpu_arch = .wasm32, .os_tag = .freestanding }),
            .optimize = .ReleaseSmall,
        }),
    });
    wasm.entry = .disabled;
    wasm.rdynamic = true;
    const install_wasm = b.addInstallArtifact(wasm, .{});
    const wasm_step = b.step("wasm", "Build the wasm32 tokenizer module");
    wasm_step.dependOn(&install_wasm.step);

    // Provider plugins are loaded by the core, so they are built with the same translated
    // C module instead of the CLI (which can no longer use @cImport).
    const plugins_step = b.step("plugins", "Build the provider plugins");
    inline for ([_][2][]const u8{
        .{ "nexaloid_plugin_hmm_lattice", "hmm_lattice_plugin" },
        .{ "nexaloid_plugin_entity_bmes", "entity_bmes_plugin" },
    }) |entry| {
        const name, const source = entry;
        const plugin_mod = b.createModule(.{
            .root_source_file = b.path("../tools/" ++ source ++ ".zig"),
            .target = target,
            .optimize = .ReleaseFast,
            .link_libc = true,
        });
        plugin_mod.addImport("c", c_mod);
        const plugin = b.addLibrary(.{
            .linkage = .dynamic,
            .name = name,
            .root_module = plugin_mod,
        });
        // Install without the `lib` prefix so the loader and the packaging tools find the
        // same name on every platform.
        const suffix = switch (target.result.os.tag) {
            .windows => ".dll",
            .macos => ".dylib",
            else => ".so",
        };
        const install_dir: std.Build.InstallDir = if (target.result.os.tag == .windows) .bin else .lib;
        const install_name = std.fmt.allocPrint(b.allocator, "{s}{s}", .{ name, suffix }) catch @panic("out of memory");
        plugins_step.dependOn(
            &b.addInstallFileWithDir(plugin.getEmittedBin(), install_dir, install_name).step,
        );
    }

    // The provider sources carry their own unit tests, but they are not part of the
    // core test root; this step builds and runs them with the same translated C module.
    const test_plugins_step = b.step("test-plugins", "Run provider plugin unit tests");
    inline for ([_][2][]const u8{
        .{ "nexaloid_plugin_hmm_lattice", "hmm_lattice_plugin" },
        .{ "nexaloid_plugin_entity_bmes", "entity_bmes_plugin" },
    }) |entry| {
        _ = entry[0];
        const source = entry[1];
        const plugin_test_mod = b.createModule(.{
            .root_source_file = b.path("../tools/" ++ source ++ ".zig"),
            .target = target,
            .optimize = optimize,
            .link_libc = true,
        });
        plugin_test_mod.addImport("c", c_mod);
        const plugin_test = b.addTest(.{ .root_module = plugin_test_mod });
        test_plugins_step.dependOn(&b.addRunArtifact(plugin_test).step);
    }
}
