"""Honest, perfect results of every game, used by several tests."""

PERFECT = {
    "r1": lambda p: {"correct": 5, "wpm": 200},
    "r2": lambda p: {"correct": 10, "total": 10},
    "r3": lambda p: {"correct": 5, "total": 5},
    "r4": lambda p: {"correct": 10, "spotted": 10},
    "m1": lambda p: {"solved": p["target"], "wrong": 0, "lost": 0},
    "m2": lambda p: {"wins": 10, "rounds": 10},
    "m3": lambda p: {"correct": 12, "total": 12},
    "m4": lambda p: {"correct": 5, "fast": 0},
    "m5": lambda p: {"correct": 48, "skipped": 0},
    "y1": lambda p: {
        k: v
        for prefix in (("", "l_") if p["dual"] else ("",))
        for k, v in {
            prefix + "hit": 6,
            prefix + "miss": 0,
            prefix + "fa": 0,
            prefix + "cr": p["length"] - p["n"] - 6,
        }.items()
    },
    "y2": lambda p: {"correct": 4, "total": 4},
    "y3": lambda p: {"correct": p["items"], "total": p["items"]},
    "f1": lambda p: {"hit": p["targets"], "miss": 0, "fa": 0},
    "f2": lambda p: {"correct": 24, "total": 24},
    "f3": lambda p: {"correct": 36, "notif_taps": 0},
    "f4": lambda p: {"found": p["cells"], "errors": 0},
    "a1": lambda p: {"correct": 20, "total": 20},
    "a2": lambda p: {"sync": 0.98},
    "a3": lambda p: {"points": 18, "cases": 3},
    "d1": lambda p: {"correct": 7, "total": 7},
    "d3": lambda p: {"correct": 7, "total": 7},
    "o1": lambda p: {"stayed": 1},
    "o2": lambda p: {"named": p["leaves"], "pushed": 0},
    "o3": lambda p: {"correct": 12, "answered": 12, "backs": 0},
    "o4": lambda p: {"delivered": 5, "cleared": 0, "tasks": 5},
    "s1": lambda p: {"rel": 90, "self": 90, "turns": 3},
    "s2": lambda p: {"correct": 12, "total": 12},
    "s3": lambda p: {"correct": 5, "total": 5},
    "l1": lambda p: {"first": 2, "correct": 6},
    "l2": lambda p: {"methods": 8, "answers": 8},
    "l3": lambda p: {"expert": 8, "correct": 8, "wrong": 0},
    "e1": lambda p: {"correct": 5, "total": 5},
    "e2": lambda p: {"points": 5, "cases": 5},
}


def duration(game_id):
    if game_id == "f4":
        return lambda p: int(p["target_ms"] * 0.6)
    if game_id == "m5":
        return lambda p: 600000
    if game_id in {"a2", "o1"}:
        return lambda p: p["seconds"] * 1000 + 500
    if game_id == "o3":
        return lambda p: p["seconds"] * 900
    return lambda p: 61000
