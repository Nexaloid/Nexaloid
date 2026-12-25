const std = @import("std");

pub fn build(b: *std.Build) void {
    const target = b.standardTargetOptions(.{});
    const optimize = b.standardOptimizeOption(.{});

    // The native core, providers, browser module and their tests use C11.
    // Keep the same installation layout for cross builds and package staging.
    const windows = target.result.os.tag == .windows;
    const flags = &.{ "-std=c11", "-fvisibility=hidden", "-Dyyjson_api=", "-ffp-contract=off", "-D_POSIX_C_SOURCE=200809L" };
    inline for (.{ std.builtin.LinkMode.dynamic, std.builtin.LinkMode.static }) |linkage| {
        const mod = b.createModule(.{ .target = target, .optimize = optimize, .link_libc = true, .strip = optimize != .debug });
        mod.addIncludePath(b.path("include"));
        mod.addIncludePath(b.path("vendor/yyjson"));
        if (linkage == .dynamic) mod.addCMacro("NX_BUILD_SHARED", "1");
        mod.addIncludePath(b.path("src"));
        mod.addIncludePath(b.path("generated"));
        addGroup(b, mod, "components", flags);
        addGroup(b, mod, "portable", flags);
        addGroup(b, mod, "native", flags);
        mod.addCSourceFile(.{ .file = b.path("vendor/yyjson/yyjson.c"), .flags = flags });
        const lib = b.addLibrary(.{ .name = "nexaloid", .linkage = linkage, .root_module = mod });
        // Static consumers supply their own C compiler runtime.
        if (linkage == .static) lib.bundle_compiler_rt = false;
        const install = b.addInstallArtifact(lib, .{
            .dest_sub_path = if (windows and linkage == .static) "libnexaloid.a" else null,
        });
        b.getInstallStep().dependOn(&install.step);
    }
    const tests = b.step("test", "Run C11 component and Unicode conformance tests");
    inline for (.{ "test", "conformance" }) |name| {
        const mod = b.createModule(.{ .target = target, .optimize = optimize, .link_libc = true });
        mod.addIncludePath(b.path("src"));
        mod.addIncludePath(b.path("generated"));
        addGroup(b, mod, "components", flags);
        mod.addCSourceFile(.{ .file = b.path("tests/" ++ name ++ ".c"), .flags = flags });
        const exe = b.addExecutable(.{ .name = "c11_" ++ name, .root_module = mod });
        const run = b.addRunArtifact(exe);
        if (comptime std.mem.eql(u8, name, "conformance")) run.addDirectoryArg(b.path("tests/testdata"));
        tests.dependOn(&run.step);
    }

    const plugins = b.step("plugins", "Build the C11 model providers");
    const suffix = switch (target.result.os.tag) {
        .windows => ".dll",
        .macos => ".dylib",
        else => ".so",
    };
    inline for (.{ .{ "hmm_lattice", "hmm.c" }, .{ "entity_bmes", "entity.c" } }) |entry| {
        const name = "nexaloid_plugin_" ++ entry[0];
        const mod = b.createModule(.{ .target = target, .optimize = .ReleaseFast, .link_libc = true, .strip = true });
        mod.addIncludePath(b.path("include"));
        mod.addIncludePath(b.path("vendor/yyjson"));
        inline for (.{ "MINIZ_NO_DEFLATE_APIS", "MINIZ_NO_ARCHIVE_APIS", "MINIZ_NO_ZLIB_APIS", "MINIZ_NO_STDIO", "MINIZ_NO_TIME" }) |macro| mod.addCMacro(macro, "1");
        mod.addCSourceFiles(.{ .files = &.{
            "providers/" ++ entry[1], "providers/common.c", "providers/vendor/miniz/miniz_tinfl.c", "vendor/yyjson/yyjson.c",
        }, .flags = flags });
        const plugin = b.addLibrary(.{ .name = name, .linkage = .dynamic, .root_module = mod });
        plugins.dependOn(&b.addInstallFileWithDir(plugin.getEmittedBin(), if (windows) .bin else .lib, b.fmt("{s}{s}", .{ name, suffix })).step);
    }

    const wasm = b.addSystemCommand(&.{ if (@import("builtin").os.tag == .windows) "python" else "python3", "wasm/build.py", "--cc", b.graph.zig_exe, "-o" });
    wasm.setCwd(b.path("."));
    wasm.has_side_effects = true;
    const output = wasm.addOutputFileArg("nexaloid_wasm.wasm");
    b.step("wasm", "Build the standalone C11 browser module").dependOn(&b.addInstallFileWithDir(output, .bin, "nexaloid_wasm.wasm").step);
}

fn addGroup(b: *std.Build, mod: *std.Build.Module, comptime name: []const u8, flags: []const []const u8) void {
    const files = @embedFile("sources/" ++ name ++ ".txt");
    var lines = std.mem.tokenizeAny(u8, files, "\r\n");
    while (lines.next()) |file| {
        mod.addCSourceFile(.{ .file = b.path(file), .flags = flags });
    }
}
