from app.ratelimit import MAX_KEYS, RateLimiter


class Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_allows_up_to_limit_then_blocks():
    clock = Clock()
    rl = RateLimiter(clock=clock)
    results = [rl.hit("chat", "u1", 3) for _ in range(4)]
    assert [r.allowed for r in results] == [True, True, True, False]
    assert [r.remaining for r in results] == [2, 1, 0, 0]
    assert results[-1].retry_after > 0
    assert results[0].retry_after == 0


def test_subjects_and_buckets_are_independent():
    rl = RateLimiter(clock=Clock())
    assert rl.hit("chat", "u1", 1).allowed
    assert not rl.hit("chat", "u1", 1).allowed
    assert rl.hit("chat", "u2", 1).allowed
    assert rl.hit("upload", "u1", 1).allowed


def test_window_resets():
    clock = Clock(60 * 1000 + 59.5)
    rl = RateLimiter(clock=clock)
    assert rl.hit("auth", "ip", 1).allowed
    blocked = rl.hit("auth", "ip", 1)
    assert not blocked.allowed
    assert blocked.retry_after == 1
    clock.now += 1
    assert rl.hit("auth", "ip", 1).allowed


def test_memory_is_bounded():
    clock = Clock()
    rl = RateLimiter(clock=clock)
    for i in range(MAX_KEYS):
        rl.hit("b", str(i), 5)
    clock.now += 60
    rl.hit("b", "new", 5)
    assert len(rl) == 1
    for i in range(MAX_KEYS + 10):
        rl.hit("c", str(i), 5)
    assert len(rl) <= MAX_KEYS
