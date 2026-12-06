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
}
