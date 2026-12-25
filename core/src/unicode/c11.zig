//! Buffer ownership for the optional C11 Unicode backend.
const std = @import("std");
const c = @import("c11");
const lang = @import("../lang/profile.zig");
const Allocator = std.mem.Allocator;
const List = std.ArrayListUnmanaged(u32);

pub fn checkLayout(comptime Host: type, comptime Native: type) void {
    if (@sizeOf(Host) != @sizeOf(Native) or @alignOf(Host) != @alignOf(Native))
        @compileError("C11 layout differs from " ++ @typeName(Host));
    for (@typeInfo(Host).@"struct".field_names) |name| {
        if (@offsetOf(Host, name) != @offsetOf(Native, name) or
            @sizeOf(@FieldType(Host, name)) != @sizeOf(@FieldType(Native, name)))
            @compileError("C11 field differs from " ++ @typeName(Host) ++ "." ++ name);
    }
}

pub fn boundaries(allocator: Allocator, cps: []const u32, comptime scan: anytype) ![]usize {
    const capacity = std.math.add(usize, cps.len, 1) catch return error.OutOfMemory;
    const cuts = try allocator.alloc(usize, capacity);
    errdefer allocator.free(cuts);
    const count = scan(cps.ptr, cps.len, cuts.ptr);
    return allocator.realloc(cuts, count);
}

fn options(fold: lang.Fold) c_uint {
    var flags: c_uint = switch (fold.form) {
        .none => 0,
        .nfc => c.NX_C11_NFC,
        .nfkc => c.NX_C11_NFKC,
    };
    if (fold.case_fold) flags |= c.NX_C11_CASE;
    if (fold.turkic_case) flags |= c.NX_C11_TURKIC;
    if (fold.strip_marks) flags |= c.NX_C11_STRIP;
    return flags;
}

fn grow(capacity: usize) error{OutOfMemory}!usize {
    return std.math.mul(usize, capacity, 2) catch error.OutOfMemory;
}

pub fn append(allocator: Allocator, out: *List, cps: []const u32, flags: c_uint) error{OutOfMemory}!void {
    if (cps.len == 0) return;
    try out.ensureUnusedCapacity(allocator, cps.len);
    while (true) {
        const tail = out.unusedCapacitySlice();
        const used = c.nx_c11_transform(cps.ptr, cps.len, flags, tail.ptr, tail.len, null);
        if (used != std.math.maxInt(usize)) {
            out.items.len += used;
            return;
        }
        try out.ensureUnusedCapacity(allocator, try grow(tail.len));
    }
}

pub fn key(allocator: Allocator, cps: []const u32, fold: lang.Fold) ![]u32 {
    var result: List = .empty;
    errdefer result.deinit(allocator);
    try append(allocator, &result, cps, options(fold));
    return result.toOwnedSlice(allocator);
}

pub fn origins(result: *const lang.Folded) c.NxC11Origins {
    return .{
        .starts = result.origin_start.ptr,
        .ends = result.origin_end.ptr,
        .first = result.group_starts.ptr,
        .last = result.group_ends.ptr,
        .changed = result.changed,
    };
}

pub fn foldText(allocator: Allocator, cps: []const u32, fold: lang.Fold) !lang.Folded {
    if (cps.len > std.math.maxInt(u32)) return error.OutOfMemory;
    var result = lang.Folded{
        .codepoints = &.{},
        .origin_start = &.{},
        .origin_end = &.{},
        .group_starts = &.{},
        .group_ends = &.{},
        .changed = false,
    };
    errdefer result.deinit(allocator);
    var capacity = cps.len;
    while (true) {
        try resize(allocator, &result, capacity);
        var map = origins(&result);
        const used = c.nx_c11_transform(cps.ptr, cps.len, options(fold), result.codepoints.ptr, capacity, &map);
        if (used != std.math.maxInt(usize)) {
            if (used != capacity) try resize(allocator, &result, used);
            result.changed = map.changed;
            return result;
        }
        capacity = try grow(capacity);
    }
}

fn resize(allocator: Allocator, result: *lang.Folded, len: usize) !void {
    result.codepoints = try allocator.realloc(result.codepoints, len);
    result.origin_start = try allocator.realloc(result.origin_start, len);
    result.origin_end = try allocator.realloc(result.origin_end, len);
    result.group_starts = try allocator.realloc(result.group_starts, len);
    result.group_ends = try allocator.realloc(result.group_ends, len);
}
