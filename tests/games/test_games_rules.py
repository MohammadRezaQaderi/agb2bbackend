"""The stage engine and the pass rules, without a database."""

import json
import random

import pytest
from games_samples import PERFECT, duration

from games import criteria, engine
from games.catalog import GAME_IDS, GAMES
from games.seed import import_content, validate_content

REAL = {"a4", "e3", "d2"}


def test_catalog_is_complete():
    assert len(GAMES) == 36 == len({g.name for g in GAMES.values()}) == len({g.hero for g in GAMES.values()})
    assert set(criteria.PARAMS) == set(criteria.VERDICTS) == set(GAMES)


def test_memory_house_accepts_a_shorter_list_of_study_terms_only():
    terms = next(
        p
        for p in (criteria.params_for(GAMES["y3"], s) for s in range(1, 101))
        if p["kind"] == "concepts" and p["items"] >= 10
    )
    least = -(-terms["items"] * 6 // 10)
    assert criteria.judge("y3", {"correct": least, "total": least}, terms, 200000).passed
    things = next(p for p in (criteria.params_for(GAMES["y3"], s) for s in range(1, 101)) if p["kind"] != "concepts")
    for params, total in ((terms, least - 1), (things, things["items"] - 1)):
        with pytest.raises(criteria.BadCounts):
            criteria.judge("y3", {"correct": total, "total": total}, params, 200000)


def test_content_is_valid():
    assert validate_content.problems(import_content.load_files()) == []


@pytest.mark.parametrize("per_ch", [1, 2, 3, 5, 10])
def test_position_is_monotonic(per_ch):
    values = [engine.position(s, per_ch) for s in range(1, per_ch * 10 + 15)]
    assert values[0].d == 0 and values[0].chapter == 1
    assert all(a.d <= b.d for a, b in zip(values, values[1:])) and values[-1].d <= 1.3
    assert values[per_ch * 10 - 1].chapter == 10 and values[per_ch * 10].endless


def _step(state, passed=True, accuracy=1.0, need=2, stage=None):
    return engine.apply_round(
        state,
        played_stage=stage or state.stage,
        passed=passed,
        accuracy=accuracy,
        valid=True,
        per_ch=10,
        pass_need=need,
    )


def test_pass_near_fail_and_soft_step_back():
    half = _step(engine.State(5, 5))
    assert half.outcome == "half" and half.state.stage == 5 and half.state.streak == 1
    assert _step(half.state).state.stage == 6
    near = _step(half.state, passed=False, accuracy=0.7)
    assert near.outcome == "near" and near.state.stage == 5 and near.state.fails == 0
    state = engine.State(5, 9)
    for expected in ("fail", "fail", "back"):
        step = _step(state, passed=False, accuracy=0.2)
        assert step.outcome == expected
        state = step.state
    assert state.stage == 4 and state.max_stage == 9 and step.show_tip


def test_replaying_an_old_stage_changes_nothing():
    state = engine.State(8, 8, 1, 1, 0.25)
    assert _step(state, stage=3).state == state
    assert _step(engine.State(1, 1), passed=False, accuracy=0).state.stage == 1


def test_chapter_end_gives_the_badge():
    step = _step(engine.State(10, 10, 1))
    assert step.outcome == "badge" and step.chapter_done == 1


@pytest.mark.parametrize("game_id", [g for g in GAME_IDS if g not in REAL])
def test_perfect_play_passes_every_stage(game_id):
    game = GAMES[game_id]
    for stage in range(1, game.total + 8):
        params = criteria.params_for(game, stage)
        json.dumps(params, allow_nan=False)
        verdict = criteria.judge(game_id, PERFECT[game_id](params), params, duration(game_id)(params))
        assert verdict.passed and verdict.stars == 3, (stage, verdict)


@pytest.mark.parametrize("game_id", [g for g in GAME_IDS if g not in REAL])
def test_difficulty_never_gets_easier(game_id):
    game = GAMES[game_id]
    # the parameters that shrink or grow with difficulty, compared at the start of every chapter
    shrinking = {"show_ms", "sec_per_150", "fall_s", "rival_ms", "gap", "limit_ms", "arrive_s", "place_s", "gap_ms"}
    rows = [criteria.params_for(game, (c - 1) * game.per_ch + 1) for c in range(1, 11)]
    for a, b in zip(rows, rows[1:]):
        for key in shrinking & set(a):
            assert a[key] >= b[key], key


def _sum(rng, chances, total):
    return sum(rng.random() < chances for _ in range(total))


def _yn(rng, p, press, lure=None):
    out = {}
    for prefix in ("", "l_") if p["dual"] else ("",):
        total = p["length"] - p["n"]
        targets = round(total * 0.3)
        hit, false = _sum(rng, press, targets), _sum(rng, press, total - targets)
        out |= {
            prefix + "hit": hit,
            prefix + "miss": targets - hit,
            prefix + "fa": false,
            prefix + "cr": total - targets - false,
        }
    return out


def _guess(total_key, chance):
    return lambda rng, p: {"correct": _sum(rng, chance, p[total_key]), "total": p[total_key]}


# A player who presses without thinking (random), and one who always does the same thing.
RANDOM = {
    "r1": lambda rng, p: {"correct": _sum(rng, 0.25, 5), "wpm": 600},
    "r2": _guess("trials", 0.25),
    "r3": _guess("missions", 0.25),
    "r4": lambda rng, p: {"correct": _sum(rng, 0.25, 10), "spotted": 0},
    "m1": lambda rng, p: {"solved": _sum(rng, 0.05, 20), "wrong": 40, "lost": 3},
    "m2": lambda rng, p: {"wins": _sum(rng, 0.25, 10), "rounds": 10},
    "m3": _guess("questions", 0.5),
    "m4": lambda rng, p: {"correct": _sum(rng, 1 / p["steps"], 5), "fast": 0},
    "m5": lambda rng, p: {"correct": _sum(rng, 0.25, 50), "skipped": 0},
    "y1": lambda rng, p: _yn(rng, p, 0.5),
    "y2": lambda rng, p: {"correct": _sum(rng, 1 / p["stones"] ** 2, 4), "total": 4},
    "y3": lambda rng, p: {"correct": _sum(rng, 0.25, p["items"]), "total": p["items"]},
    "f1": lambda rng, p: (
        lambda h: {"hit": h, "miss": p["targets"] - h, "fa": _sum(rng, 0.5, p["ships"] - p["targets"])}
    )(_sum(rng, 0.5, p["targets"])),
    "f2": _guess("trials", 0.5),
    "f3": lambda rng, p: {"correct": _sum(rng, 0.5, 36), "notif_taps": 3},
    "f4": lambda rng, p: {"found": p["cells"], "errors": p["cells"] * 2},
    "a1": lambda rng, p: {"correct": _sum(rng, 1 / p["faces"], 20), "total": 20},
    "a3": lambda rng, p: {"points": _sum(rng, 0.45, 18), "cases": 3},
    "d1": _guess("shadows", 0.34),
    # a story counts when the letters were right at the first try (four tiles or more) and the answer is right too
    "d3": _guess("stories", 0.5 * 0.25),
    "o4": lambda rng, p: {"delivered": _sum(rng, 0.1, 5), "cleared": 0, "tasks": 5},
    "s2": lambda rng, p: {"correct": _sum(rng, 1 / 6, 12), "total": 12},
    "s3": _guess("sentences", 0.0625),
    "l1": lambda rng, p: {"first": 1, "correct": _sum(rng, 0.25, 6)},
    "l2": lambda rng, p: {"methods": _sum(rng, 1 / p["methods"], 8), "answers": _sum(rng, 0.25, 8)},
    "l3": lambda rng, p: {"expert": 8, "correct": _sum(rng, 0.2, 8), "wrong": 12},
    "e1": _guess("cases", 1 / 3),
    "e2": lambda rng, p: {"points": _sum(rng, 0.25, 5), "cases": 5},
}
ZERO = {
    "r1": {"correct": 0, "wpm": 200},
    "r4": {"correct": 0, "spotted": 0},
    "m1": {"solved": 0, "wrong": 0, "lost": 3},
    "m2": {"wins": 0, "rounds": 10},
    "m4": {"correct": 0, "fast": 0},
    "m5": {"correct": 0, "skipped": 50},
    "f3": {"correct": 0, "notif_taps": 0},
    "f4": {"found": 0, "errors": 0},
    "a3": {"points": 0, "cases": 3},
    "o4": {"delivered": 0, "cleared": 0, "tasks": 5},
    "s1": {"rel": 50, "self": 50, "turns": 3},
    "l1": {"first": 0, "correct": 0},
    "l2": {"methods": 0, "answers": 0},
    "l3": {"expert": 8, "correct": 0, "wrong": 0},
    "e2": {"points": 0, "cases": 5},
}
CONSTANT = {
    "y1": lambda rng, p: _yn(rng, p, rng.choice([0, 1])),
    "f1": lambda rng, p: rng.choice(
        [{"hit": p["targets"], "miss": 0, "fa": p["ships"] - p["targets"]}, {"hit": 0, "miss": p["targets"], "fa": 0}]
    ),
    "d3": lambda rng, p: {"correct": _sum(rng, 0.25, rng.choice([3, 4])), "total": 7},
    "f2": lambda rng, p: {"correct": _sum(rng, 0.5, 24), "total": 24},
}


@pytest.mark.parametrize("game_id", sorted(RANDOM))
def test_random_and_constant_players_do_not_pass(game_id):
    rng, game = random.Random(7), GAMES[game_id]
    for bots in (RANDOM, CONSTANT):
        if game_id not in bots:
            continue
        for start in (1, game.total // 2, game.total):
            params, wins = criteria.params_for(game, start), 0
            ms = max(duration(game_id)(params), game.min_ms)
            for _ in range(2000):
                wins += criteria.judge(game_id, bots[game_id](rng, params), params, ms).passed
            assert wins / 2000 < 0.05, (start, wins)


@pytest.mark.parametrize("game_id", sorted(ZERO))
def test_doing_nothing_does_not_pass(game_id):
    params = criteria.params_for(GAMES[game_id], 1)
    verdict = criteria.judge(game_id, ZERO[game_id], params, max(60000, GAMES[game_id].min_ms))
    assert not verdict.passed and verdict.stars == 0


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        {"correct": 11, "total": 10},
        {"correct": -1, "total": 10},
        {"correct": "9", "total": 10},
        {"correct": True, "total": 10},
        {"correct": float("nan"), "total": 10},
        {"correct": 9, "total": 9},
    ],
)
def test_impossible_numbers_are_refused(bad):
    with pytest.raises(criteria.BadCounts):
        criteria.judge("r2", bad or {}, criteria.params_for(GAMES["r2"], 1), 30000)


def test_too_short_rounds_are_refused():
    with pytest.raises(criteria.BadCounts):
        criteria.judge("r2", {"correct": 10, "total": 10}, criteria.params_for(GAMES["r2"], 1), 900)


def test_robot_reaction_times():
    assert engine.too_fast([90] * 10) and not engine.too_fast([400] * 10) and not engine.too_fast([90] * 3)


def test_rate_limit_counts_and_never_holds_a_round_when_redis_is_away(monkeypatch):
    import time

    from games.actions import _Limiter

    class Pipe:
        count = 0

        def incr(self, key):
            Pipe.count += 1

        def expire(self, key, seconds):
            assert seconds >= 60

        def execute(self):
            return [Pipe.count, True]

    near = _Limiter()
    monkeypatch.setattr(near, "_connect", lambda: type("Client", (), {"pipeline": lambda self: Pipe()})())
    assert [near.allows("round", 1, 2) for _ in range(3)] == [True, True, False]

    import config

    monkeypatch.setattr(config, "REDIS_HOST", "127.0.0.1")
    monkeypatch.setattr(config, "REDIS_PORT", 1)
    away, start = _Limiter(), time.monotonic()
    assert away.allows("round", 1, 2) and time.monotonic() - start < 1
