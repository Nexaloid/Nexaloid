const std = @import("std");

pub fn build(b: *std.Build) void {
    const target = b.standardTargetOptions(.{});
    const optimize = b.standardOptimizeOption(.{});

    const lib = b.addLibrary(.{
        .linkage = .dynamic,
        .name = "nexaloid",
        .root_module = b.createModule(.{
            .root_source_file = b.path("src/nexaloid_ffi.zig"),
            .target = target,
            .optimize = optimize,
            .link_libc = true,
        }),
    });
    b.installArtifact(lib);

    if (target.result.os.tag != .windows) {
        const static_lib = b.addLibrary(.{
            .linkage = .static,
            .name = "nexaloid",
            .root_module = b.createModule(.{
                .root_source_file = b.path("src/nexaloid_ffi.zig"),
                .target = target,
                .optimize = optimize,
                .link_libc = true,
            }),
        });
        // Carry compiler-rt inside the archive. Without it a consumer linking `libnexaloid.a` has to
        // supply `roundq` and friends itself — the Windows cgo directive had learned to pass
        // -lquadmath, and Linux and macOS had no equivalent, which is how CI found this.
        static_lib.bundle_compiler_rt = true;
        b.installArtifact(static_lib);
    }

    const tests = b.addTest(.{
        .root_module = b.createModule(.{
            .root_source_file = b.path("src/root.zig"),
            .target = target,
            .optimize = optimize,
            .link_libc = true,
        }),
    });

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
}
