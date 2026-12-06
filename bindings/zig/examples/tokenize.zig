const std = @import("std");
const nx = @import("nexaloid");

// A runnable example, not the test file: `std.testing` is inert outside the test runner.
//
// The dictionary is chosen by trying each name in turn rather than by probing the filesystem:
// `std.fs` changed shape between Zig 0.15 and 0.16, and an example that only compiles on one of
// them is a bug report waiting to happen. The archive carries `nexaloid.nxdict`; a checkout has
// `nexaloid.tsv`.
pub fn main() !void {
    const allocator = std.heap.page_allocator;

    var tokenizer = nx.Tokenizer.init("data/dict/nexaloid.nxdict") catch
        nx.Tokenizer.init("data/dict/nexaloid.tsv") catch {
            std.debug.print("no dictionary at data/dict/nexaloid.nxdict or .tsv\n", .{});
            return error.DictionaryMissing;
        };
    defer tokenizer.deinit();

    var tokens = try tokenizer.tokenize(allocator, "南京市长江大桥", .accurate);
    defer tokens.deinit(allocator);

    for (tokens.items) |token| {
        std.debug.print("{s} ", .{token.text});
    }
    std.debug.print("\n", .{});
}