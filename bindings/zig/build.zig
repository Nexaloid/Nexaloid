const std = @import("std");

pub fn build(b: *std.Build) void {
    const target = b.standardTargetOptions(.{});
    const optimize = b.standardOptimizeOption(.{});

    // Zig 0.17 removed `@cImport`; the C header is translated once and imported as `c`.
    const c_translate = b.addTranslateC(.{
        .root_source_file = b.path("../../core/include/nexaloid.h"),
        .target = target,
        .optimize = optimize,
    });
    const c_mod = c_translate.createModule();

    const nexaloid = b.createModule(.{
        .root_source_file = b.path("nexaloid.zig"),
        .target = target,
        .optimize = optimize,
        .link_libc = true,
    });
    nexaloid.addImport("c", c_mod);

    const regression = b.addExecutable(.{
        .name = "nexaloid-zig-regression",
        .root_module = b.createModule(.{
            .root_source_file = b.path("tests/regression.zig"),
            .target = target,
            .optimize = optimize,
            .link_libc = true,
        }),
    });
    regression.root_module.addImport("nexaloid", nexaloid);
    regression.root_module.addLibraryPath(b.path("../../core/zig-out/lib"));
    regression.root_module.linkSystemLibrary("nexaloid", .{});

    const run_regression = b.addRunArtifact(regression);
    const separator = if (@import("builtin").os.tag == .windows) ";" else ":";
    const inherited_path = b.graph.environ_map.get("PATH") orelse "";
    const path_value = std.mem.concat(
        b.allocator,
        u8,
        &.{ "../../core/zig-out/bin", separator, inherited_path },
    ) catch @panic("out of memory");
    run_regression.setEnvironmentVariable("PATH", path_value);
    const regression_step = b.step("regression", "Run Zig SDK regression");
    regression_step.dependOn(&run_regression.step);
}
