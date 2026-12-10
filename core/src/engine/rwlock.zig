//! A small readers-writer lock for the engine.
//!
//! Zig's `std.Io.RwLock` needs an `Io` instance, which a C ABI function does not have, so
//! the engine brings its own. The state is one atomic word:
//!
//!   bit 31    writer holds the lock
//!   bits 0-30 number of readers
//!
//! Readers take the lock with a compare-exchange that only succeeds while the writer bit is
//! clear, so any number of them run concurrently. A writer sets the writer bit and then
//! waits for the reader count to reach zero, which gives writers priority: a waiting writer
//! blocks new readers instead of starving behind a stream of them.

const std = @import("std");

const writer_bit: u32 = 0x8000_0000;
const reader_mask: u32 = 0x7FFF_FFFF;

pub const RwLock = struct {
    state: std.atomic.Value(u32) = std.atomic.Value(u32).init(0),

    /// Take the lock for reading. Concurrent with other readers, exclusive with writers.
    pub fn lockShared(self: *RwLock) void {
        while (true) {
            const current = self.state.load(.acquire);
            // A writer is present or waiting: back off instead of adding a reader.
            if (current & writer_bit != 0) {
                std.atomic.spinLoopHint();
                continue;
            }
            if (self.state.cmpxchgWeak(current, current + 1, .acq_rel, .acquire) == null) return;
        }
    }

    pub fn unlockShared(self: *RwLock) void {
        _ = self.state.fetchSub(1, .acq_rel);
    }

    /// Take the lock for writing: waits for readers to drain, blocks new ones.
    pub fn lock(self: *RwLock) void {
        while (true) {
            const current = self.state.load(.acquire);
            if (current & writer_bit != 0) {
                std.atomic.spinLoopHint();
                continue;
            }
            if (self.state.cmpxchgWeak(current, current | writer_bit, .acq_rel, .acquire) == null) {
                // Wait for the readers that were already inside when the writer bit landed.
                while (self.state.load(.acquire) & reader_mask != 0) std.atomic.spinLoopHint();
                return;
            }
        }
    }

    pub fn unlock(self: *RwLock) void {
        _ = self.state.fetchAnd(~writer_bit, .acq_rel);
    }
};

test "the uncontended lock is cheaper than a tokenize call" {
    // The lock sits on the hot path, so its cost has to be irrelevant next to the work it
    // protects. A tokenize call on a short string is microseconds; one lock/unlock pair
    // must be tens of nanoseconds. The clock has millisecond resolution, so measure a
    // million iterations instead of one.
    const rounds = 1_000_000;
    var lock = RwLock{};

    const shared_ticks = timeReads(rounds);
    const shared_ns = ticksToNs(shared_ticks) / @as(f64, @floatFromInt(rounds));
    const exclusive_ticks = timeWrites(rounds);
    const exclusive_ns = ticksToNs(exclusive_ticks) / @as(f64, @floatFromInt(rounds));

    std.debug.print("\n  rwlock: shared {d:.1} ns, exclusive {d:.1} ns\n", .{ shared_ns, exclusive_ns });
    // Generous ceilings: the point is "not microseconds", not a precise number.
    try std.testing.expect(shared_ns < 500.0);
    try std.testing.expect(exclusive_ns < 500.0);
    _ = &lock;
}

extern "c" fn clock() c_long;

fn clockTicksPerSecond() f64 {
    // MSVC and the Windows CRT report milliseconds; glibc and macOS use 1e6.
    return if (@import("builtin").os.tag == .windows) 1000.0 else 1_000_000.0;
}

fn ticksToNs(ticks: c_long) f64 {
    return @as(f64, @floatFromInt(ticks)) / clockTicksPerSecond() * 1e9;
}

fn timeReads(rounds: usize) c_long {
    var lock = RwLock{};
    const started = clock();
    for (0..rounds) |_| {
        lock.lockShared();
        lock.unlockShared();
    }
    return clock() - started;
}

fn timeWrites(rounds: usize) c_long {
    var lock = RwLock{};
    const started = clock();
    for (0..rounds) |_| {
        lock.lock();
        lock.unlock();
    }
    return clock() - started;
}

test "readers run concurrently and a writer excludes them" {
    const allocator = std.testing.allocator;
    const Shared = struct {
        lock: RwLock = .{},
        counter: usize = 0,
        violations: usize = 0,
        writes: usize = 0,
    };

    var shared = Shared{};
    const Context = struct {
        shared: *Shared,

        fn reader(self: @This()) void {
            for (0..2_000) |_| {
                self.shared.lock.lockShared();
                // A writer holding the lock must never be observed here.
                const before = self.shared.counter;
                std.atomic.spinLoopHint();
                if (self.shared.counter != before) {
                    self.shared.lock.unlockShared();
                    @atomicStore(usize, &self.shared.violations, self.shared.violations + 1, .monotonic);
                    continue;
                }
                self.shared.lock.unlockShared();
            }
        }

        fn writer(self: @This()) void {
            for (0..500) |_| {
                self.shared.lock.lock();
                self.shared.counter += 1;
                self.shared.writes += 1;
                self.shared.lock.unlock();
            }
        }
    };

    const context = Context{ .shared = &shared };
    std.debug.print("\n  rwlock concurrency: spawning\n", .{});
    var threads: [7]std.Thread = undefined;
    for (0..4) |index| {
        threads[index] = try std.Thread.spawn(.{}, Context.reader, .{context});
    }
    for (4..7) |index| {
        threads[index] = try std.Thread.spawn(.{}, Context.writer, .{context});
    }
    for (&threads) |*thread| thread.join();
    std.debug.print(
        "  rwlock concurrency: joined writes={d} counter={d} violations={d}\n",
        .{ shared.writes, shared.counter, shared.violations },
    );
    _ = allocator;

    try std.testing.expectEqual(@as(usize, 1_500), shared.writes);
    try std.testing.expectEqual(@as(usize, 1_500), shared.counter);
    try std.testing.expectEqual(@as(usize, 0), shared.violations);
}
