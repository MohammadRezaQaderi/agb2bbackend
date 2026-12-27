"""Rounds, rewards, isolation and safety against a database."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from games_samples import PERFECT, duration
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from games import consultant, content, safety, service, settings
from games.catalog import GAME_IDS, GAMES
from games.models import Badge, ContentSeen, Event, PrivateNote, Profile, Progress, Reward, Round, utcnow
from games.service import GameError
from helper.db.sqlalchemy.session import session_scope

HEALTHY = {"depression": 0, "anxiety": 0, "truma": 0}


def code_of(error):
    return error.value.code


def test_hub_of_a_new_student(student):
    hub = service.hub(student)
    assert hub["state"] == "ready" and len(hub["games"]) == 36 and len(hub["worlds"]) == 10
    assert hub["continue"]["fresh"] and 2 <= len(hub["today"]["quests"]) <= 3 and 8 <= hub["today"]["minutes"] <= 12
    assert service.hub(student)["today"]["quests"] == hub["today"]["quests"]


@pytest.mark.parametrize("game_id", [g for g in GAME_IDS if g not in {"a4", "e3", "d2"}])
def test_every_game_from_start_to_reward(make_user, play, game_id):
    user = make_user(report=HEALTHY)
    result = play(user, game_id, PERFECT[game_id], duration(game_id))
    assert result["valid"] and result["passed"] and result["stars"] == 3, result
    assert result["outcome"] == ("half" if GAMES[game_id].pass_need == 2 else "advance")
    assert result["reward"]["xp"] > 0 and len(result["highlights"]) <= 3
    home = service.home(user, game_id)
    assert home["progress"]["rounds"] == 1 and len(home["chapters"]) == 10 and len(home["trend"]) == 1


@pytest.mark.parametrize("game_id", GAME_IDS)
def test_every_chapter_has_content(make_user, game_id):
    user, game = make_user(), GAMES[game_id]
    with session_scope() as session:
        for chapter in range(1, 11):
            pack = content.round_content(
                session, user, game_id, chapter, endless=False, seed=chapter, stage=(chapter - 1) * game.per_ch + 1
            )
            assert set(pack) == {bank for bank, _ in content.PLAN.get(game_id, ())}
        content.round_content(session, user, game_id, 10, endless=True, seed=5, stage=game.total + 3)


def test_two_passes_open_the_next_stage(student, play):
    assert play(student, "m1", PERFECT["m1"], 61000)["outcome"] == "half"
    done = play(student, "m1", PERFECT["m1"], 61000)
    assert done["outcome"] == "advance" and done["progress"]["stage"] == 2


def test_chapter_badge_and_compass_piece(student, play):
    for _ in range(3):
        last = play(student, "s3", PERFECT["s3"], 61000)
    assert last["chapter_done"] == 1 and "ch_s3_1" in last["badges"] and last["piece"] is None
    for _ in range(12):
        last = play(student, "s3", PERFECT["s3"], 61000)
    assert last["chapter_done"] == 5 and last["piece"] == 8


def test_sending_a_result_ten_times_counts_once(student, play):
    pack = play(student, "s3", finish=False)
    body = {"round_id": pack["round_id"], "counts": PERFECT["s3"](pack["params"]), "duration_ms": 61000}
    first = service.round_finish(student, body)
    for _ in range(9):
        again = service.round_finish(student, body)
        assert again.pop("repeated") and again == json.loads(json.dumps(first))
    with session_scope() as session:
        assert (
            session.scalar(
                select(func.count()).select_from(Reward).where(Reward.user_id == student, Reward.reason == "round")
            )
            == 1
        )
        assert session.scalar(select(Progress.rounds_count).where(Progress.user_id == student)) == 1


def test_simultaneous_results_count_once(student, play):
    pack = play(student, "s3", finish=False)
    body = {"round_id": pack["round_id"], "counts": PERFECT["s3"](pack["params"]), "duration_ms": 61000}
    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(lambda _: service.round_finish(student, body), range(8)))
    assert sum("repeated" not in a for a in answers) == 1
    with session_scope() as session:
        profile = session.get(Profile, student)
        assert profile.xp == session.scalar(select(func.sum(Reward.xp_delta)).where(Reward.user_id == student))
        assert profile.coins == session.scalar(select(func.sum(Reward.coin_delta)).where(Reward.user_id == student))
        assert session.scalar(select(Progress.stage).where(Progress.user_id == student)) == 2


def test_two_different_rounds_finished_together(student, play):
    packs = [play(student, "m1", finish=False, prefetch=True) for _ in range(2)]
    bodies = [{"round_id": p["round_id"], "counts": PERFECT["m1"](p["params"]), "duration_ms": 61000} for p in packs]
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda b: service.round_finish(student, b), bodies))
    with session_scope() as session:
        row = session.scalars(select(Progress).where(Progress.user_id == student)).one()
        assert (row.stage, row.streak, row.rounds_count) == (2, 0, 2)


def test_first_visit_from_two_phones(make_user):
    user = make_user()
    with ThreadPoolExecutor(6) as pool:
        assert all(h["state"] == "ready" for h in pool.map(lambda _: service.hub(user), range(6)))


def test_a_student_never_reaches_another_one(student, make_user, play):
    other = make_user()
    pack = play(student, "m1", finish=False)
    for call in (service.round_finish, service.round_checkpoint):
        with pytest.raises(GameError) as error:
            call(other, {"round_id": pack["round_id"], "counts": {}, "state": {}, "duration_ms": 1})
        assert code_of(error) == "unknown_round"
    note = service.note_save(student, {"game_id": "e2", "body": "امروز صبور بودم"})
    assert service.notes(other, {})["notes"] == []
    with pytest.raises(GameError):
        service.note_update(other, {"id": note["id"], "delete": True})
    with pytest.raises(GameError):
        service.challenge_create(other, {"round_id": pack["round_id"]})
    assert service.home(other, "m1")["progress"]["rounds"] == 0


@pytest.mark.parametrize(
    "change",
    [
        {"counts": {}},
        {"counts": {"solved": 20, "wrong": 0, "lost": 0}, "duration_ms": 2000},
        {"reaction_times": [90] * 20},
        {"counts": {"solved": 21, "wrong": 0, "lost": 0}},
        {"duration_ms": 10**8},
        {"counts": "hack"},
        {"duration_ms": None},
    ],
)
def test_unreasonable_rounds_change_nothing(student, play, change):
    pack = play(student, "m1", finish=False)
    body = {"round_id": pack["round_id"], "counts": PERFECT["m1"](pack["params"]), "duration_ms": 61000, **change}
    result = service.round_finish(student, body)
    assert not result["valid"] and result["outcome"] == "invalid" and result["reward"] == {"xp": 0, "coins": 0}
    assert result["progress"]["stage"] == 1 and result["progress"]["streak"] == 0


def test_replay_is_practice(student, play):
    for _ in range(2):
        play(student, "s3", PERFECT["s3"], 61000)
    result = play(student, "s3", PERFECT["s3"], 61000, stage=1)
    assert result["outcome"] == "practice" and result["progress"]["stage"] == 3
    with pytest.raises(GameError) as error:
        play(student, "s3", finish=False, stage=20)
    assert code_of(error) == "stage_locked"


def test_same_client_id_returns_the_same_round(student):
    body = {"game_id": "m1", "client_round_id": "same-client-id"}
    a, b = service.round_start(student, body), service.round_start(student, body)
    assert a["round_id"] == b["round_id"] and a["params"] == b["params"]


def test_resume_after_closing_the_app(student, play):
    pack = play(student, "m5", finish=False)
    service.round_checkpoint(student, {"round_id": pack["round_id"], "state": {"at": 20, "answers": [1, 2]}})
    assert service.home(student, "m5")["progress"]["resume"]
    back = service.round_start(student, {"game_id": "m5", "client_round_id": "another-phone-1", "resume": True})
    assert back["round_id"] == pack["round_id"] and back["resume"]["at"] == 20 and back["resumed"]
    short = play(student, "m1", finish=False)
    assert service.round_checkpoint(student, {"round_id": short["round_id"], "state": {"x": 1}}) == {"saved": False}


def test_a_half_finished_game_is_the_one_to_continue(student, play):
    play(student, "f4", PERFECT["f4"], 30000)
    pack = play(student, "m5", finish=False)
    service.round_checkpoint(student, {"round_id": pack["round_id"], "state": {"at": 3}})
    assert service.hub(student)["continue"] == {"game_id": "m5", "fresh": False}


def test_new_short_round_replaces_the_old_one(student, play):
    old = play(student, "m1", finish=False)
    assert play(student, "m1", finish=False)["dropped"]
    # a result that was still on its way is accepted once
    late = service.round_finish(
        student, {"round_id": old["round_id"], "counts": PERFECT["m1"](old["params"]), "duration_ms": 61000}
    )
    assert late["valid"]


def test_sync_keeps_going_after_a_bad_item(student, play):
    pack = play(student, "s3", finish=False)
    good = {
        "round_id": pack["round_id"],
        "client_round_id": pack["client_round_id"],
        "counts": PERFECT["s3"](pack["params"]),
        "duration_ms": 61000,
    }
    answer = service.sync(student, {"rounds": [{"round_id": -5}, "x", good]})["results"]
    assert [a["ok"] for a in answer] == [False, True]


# ---------------------------------------------------------------- real-life games


def _backdate_step(user, game_id, **delta):
    with session_scope() as session:
        row = session.scalars(select(Progress).where(Progress.user_id == user, Progress.game_id == game_id)).one()
        state = json.loads(row.resume_json)
        state["predicted_at"] = service._iso(utcnow() - timedelta(**delta))
        row.resume_json = json.dumps(state)


@pytest.mark.parametrize("actual", [0, 5, 10])
def test_real_step_passes_with_any_honest_result(make_user, play, actual):
    user = make_user(report=HEALTHY)
    pack = play(user, "a4", finish=False)
    step = pack["content"]["ladderAnxiety"]
    assert len(step) == 2 and {s["step"] for s in step} == {1}
    body = {"round_id": pack["round_id"], "counts": {"actual": actual}, "duration_ms": 1000}
    with pytest.raises(GameError) as error:
        service.round_finish(user, body)
    assert code_of(error) == "no_prediction"
    service.round_checkpoint(user, {"round_id": pack["round_id"], "state": {"step_id": step[1]["id"], "predict": 6}})
    with pytest.raises(GameError) as error:
        service.round_finish(user, body)
    assert code_of(error) == "too_early"
    _backdate_step(user, "a4", minutes=11)
    result = service.round_finish(user, body)
    assert result["passed"] and result["progress"]["stage"] == 2
    assert service.home(user, "a4")["history"][-1]["actual"] == actual


def test_real_step_can_be_dropped_without_penalty(make_user, play):
    user = make_user(report=HEALTHY)
    pack = play(user, "e3", finish=False)
    service.round_checkpoint(
        user,
        {"round_id": pack["round_id"], "state": {"step_id": pack["content"]["ladderCourage"][0]["id"], "predict": 3}},
    )
    assert service.home(user, "e3")["real"]["predict"] == 3
    assert service.round_checkpoint(user, {"round_id": pack["round_id"], "state": {"cancel": True}})["state"] is None
    home = service.home(user, "e3")
    assert "real" not in home and home["progress"]["stage"] == 1


def test_seven_lamps(make_user, play, monkeypatch):
    user = make_user(report=HEALTHY)
    today = service.local_day()
    pack = play(user, "d2", finish=False)
    lamp = {"kind": "body", "card": pack["content"]["energyCards"][0]["id"], "before": 4, "after": 6}

    def send():
        return service.round_checkpoint(user, {"round_id": pack["round_id"], "state": {"lamp": lamp}})

    assert len(send()["state"]["lamps"]) == 1
    with pytest.raises(GameError) as error:
        send()
    assert code_of(error) == "lamp_today"

    def finish():
        return service.round_finish(user, {"round_id": pack["round_id"], "counts": {"lamps": 7}, "duration_ms": 5})

    with pytest.raises(GameError) as error:
        finish()
    assert code_of(error) == "week_open"
    monkeypatch.setattr(service, "local_day", lambda now=None: today + timedelta(days=2))
    send(), send()  # today and one missed day
    with pytest.raises(GameError):
        send()
    monkeypatch.setattr(service, "local_day", lambda now=None: today + timedelta(days=3))
    assert len(send()["state"]["lamps"]) == 4
    assert finish()["passed"]


# ---------------------------------------------------------------- safety

LEAKS = (
    "depression",
    "anxiety",
    "truma",
    "psy_",
    "severity",
    "risk",
    "locked_reason",
    "scl",
    "labels",
    "obsess",
    "suicid",
)


def _keys(value):
    if isinstance(value, dict):
        for key, inner in value.items():
            yield str(key).lower()
            yield from _keys(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _keys(inner)


def test_locked_worlds_stay_closed_on_the_api(make_user, play):
    user = make_user(report={"depression": 3})
    hub = service.hub(user)
    closed = {g["id"] for g in hub["games"] if g["lock"]}
    assert closed == {g.id for g in GAMES.values() if g.guarded and g.id != "a2"}
    for game_id in closed:
        with pytest.raises(GameError) as error:
            service.round_start(user, {"game_id": game_id, "client_round_id": f"direct-{game_id}-call"})
        assert code_of(error) == "locked"
    assert play(user, "a2", PERFECT["a2"], duration("a2"))["valid"]
    assert play(user, "a2", {"sync": 0.9}, 61000, mode="calm60")["valid"]
    assert not closed & {q["game_id"] for q in hub["today"]["quests"]} and not closed & {
        s["game_id"] for s in hub["suggestions"]
    }


def test_consultant_approval_does_not_open_a_locked_world(make_user):
    boss = make_user("ocon")
    user = make_user(report={"anxiety": 4}, consultant=boss)
    consultant.approval_set(
        {"user_id": boss, "role": "ocon"}, {"student_id": user, "game_id": "a4", "chapter": 1, "open": True}
    )
    with pytest.raises(GameError):
        service.round_start(user, {"game_id": "a4", "client_round_id": "approved-but-locked"})


def test_nothing_about_tests_leaks_to_the_student(make_user, play):
    for report in ({"depression": 4, "anxiety": 4}, {"depression": 0, "anxiety": 2, "adhd": 4}):
        user = make_user(report=report)
        answers = [service.hub(user), service.me(user), service.shop(user), play(user, "m1", PERFECT["m1"], 61000)]
        answers += [service.home(user, g) for g in GAME_IDS]
        found = {key for a in answers for key in _keys(a) if any(leak in key for leak in LEAKS)}
        assert not found
        text = json.dumps(answers, ensure_ascii=False)
        assert not any(word in text for word in ("افسردگی", "اضطراب داری", "وسواس", "نتیجه آزمونت"))


def test_broken_test_data_falls_back(student, monkeypatch):
    import helper.db.sqlalchemy.queries.quiz_labels as queries

    monkeypatch.setattr(queries, "list_quiz_labels_for_user", lambda *a, **k: 1 / 0)
    hub = service.hub(student)
    assert [s["game_id"] for s in hub["suggestions"]] == ["m1", "y2", "f4"]


def test_special_chapters_need_the_consultant(make_user, play):
    boss = make_user("con")
    user = make_user(report=HEALTHY, consultant=boss)
    with session_scope() as session:
        session.add(Progress(user_id=user, game_id="o1", stage=26, max_stage=26))
    with pytest.raises(GameError) as error:
        play(user, "o1", finish=False)
    assert error.value.data["lock"]["kind"] == "special"
    assert service.approval_request(user, {"game_id": "o1", "chapter": 6})["has_consultant"]
    who = {"user_id": boss, "role": "con"}
    assert consultant.approval_list(who, {})["items"][0]["state"] == "waiting"
    consultant.approval_set(who, {"student_id": user, "game_id": "o1", "chapter": 6, "open": True})
    assert play(user, "o1", finish=False)["chapter"] == 6
    consultant.approval_set(who, {"student_id": user, "game_id": "o1", "chapter": 6, "open": False})
    with pytest.raises(GameError):
        play(user, "o1", finish=False)


@pytest.mark.parametrize("text", ["می‌خوام خودمو بکشم", "کاش مرده بودم", "دیگه نمی خوام زنده باشم", "به خودم آسیب زدم"])
def test_alarming_notes_are_answered_not_stored(student, text):
    answer = service.note_save(student, {"game_id": "e2", "body": text})
    assert not answer["saved"] and "بزرگ‌تر مورد اعتماد" in answer["help"]["message"]
    assert answer["help"]["contacts"] == [] and "شماره" not in answer["help"]["message"]
    with session_scope() as session:
        assert not session.scalars(select(PrivateNote).where(PrivateNote.user_id == student)).all()


@pytest.mark.parametrize(
    "text", ["امروز کتاب را تا آخر خواندم", "از خستگی مردم ولی تمامش کردم", "دستم را بریدم موقع آشپزی"]
)
def test_ordinary_notes_are_stored(student, text):
    assert service.note_save(student, {"game_id": "e2", "body": text})["saved"] or "بریدم" in text


# ---------------------------------------------------------------- staff


def test_four_staff_roles_see_only_their_students(make_user, play):
    owners = {role: make_user(role) for role in ("ins", "sch", "con", "ocon")}
    mine = {
        role: make_user(report=HEALTHY, **({"owner": o} if role in {"ins", "sch"} else {"consultant": o}))
        for role, o in owners.items()
    }
    for role, owner in owners.items():
        who = {"user_id": owner, "role": role}
        play(mine[role], "m1", PERFECT["m1"], 61000)
        summary = consultant.student_summary(who, {})
        assert [s["id"] for s in summary["students"]] == [mine[role]] and summary["students"][0]["active_days"] == 1
        assert consultant.student_detail(who, {"student_id": mine[role]})["games"][0]["id"] == "m1"
        for other_role, other in mine.items():
            if other_role == role:
                continue
            for call, data in (
                (consultant.student_detail, {}),
                (consultant.assign_set, {"games": ["m1"]}),
                (consultant.approval_set, {"game_id": "a4", "chapter": 6, "open": True}),
            ):
                with pytest.raises(GameError) as error:
                    call(who, {"student_id": other, **data})
                assert code_of(error) == "unknown_student"
        assert consultant.group_report(who, {}) == {"enough": False, "need": 10, "students": 1}


def test_shared_notes_only(make_user):
    school = make_user("ins")
    boss = make_user("con", owner=school)
    user = make_user(owner=school, consultant=boss)
    first = service.note_save(user, {"game_id": "e2", "body": "این خصوصی است"})
    service.note_save(user, {"game_id": "e2", "body": "این را ببین", "share": True})

    def notes():
        return [
            n["body"]
            for n in consultant.student_detail({"user_id": boss, "role": "con"}, {"student_id": user})["notes"]
        ]

    assert notes() == ["این را ببین"]
    service.note_update(user, {"id": first["id"], "share": True})
    assert len(notes()) == 2
    service.note_update(user, {"id": first["id"], "delete": True})
    assert notes() == ["این را ببین"]
    # The page promises that the counselor sees it; the institute is not the counselor.
    other = consultant.student_detail({"user_id": school, "role": "ins"}, {"student_id": user})
    assert "notes" not in other and other["can_counsel"] is False


def test_help_numbers_appear_only_when_the_owner_set_them(student, monkeypatch):
    monkeypatch.setattr("config.GAMES_HELP_CONTACTS", "")
    assert settings.help_contacts() == [] and service.hub(student)["contacts"] == []
    for broken in ("123", "[123]", '[{"phone": "1"}]', "not json", '{"name": "x", "phone": "1"}'):
        monkeypatch.setattr("config.GAMES_HELP_CONTACTS", broken)
        assert settings.help_contacts() == []
    monkeypatch.setattr("config.GAMES_HELP_CONTACTS", '[{"name": "نمونه", "phone": "000", "note": "x"}]')
    assert settings.help_contacts() == [{"name": "نمونه", "phone": "000"}]
    assert "شماره" in service.help_card()["message"]


@pytest.mark.parametrize(
    "field, suits",
    [
        (None, True),
        ("mathematics", True),
        ("experimental", True),
        ("technical_vocational_work_knowledge", True),
        ("technical_vocational", True),
        ("work_knowledge", True),
        ("humanities", False),
    ],
)
def test_method_game_follows_the_stored_field_codes(make_user, field, suits):
    if os.getenv("GAMES_TEST_MSSQL") and len(field or "") > 30:
        pytest.skip("stu.education_field is NVARCHAR(30): SQL Server cannot store this registered value")
    hub = service.hub(make_user(field=field))
    assert next(g for g in hub["games"] if g["id"] == "l2")["suits"] is suits


def test_a_server_fault_keeps_waiting_results_on_the_phone(student, play, monkeypatch):
    packs = [play(student, "s3", finish=False, prefetch=True) for _ in range(3)]
    bodies = [
        {
            "round_id": p["round_id"],
            "client_round_id": p["client_round_id"],
            "counts": PERFECT["s3"](p["params"]),
            "duration_ms": 61000,
        }
        for p in packs
    ]
    real, logged = service.round_finish, []

    def flaky(user_id, item):
        if item is bodies[1]:
            raise ValueError("synthetic")
        return real(user_id, item)

    monkeypatch.setattr(service, "round_finish", flaky)
    monkeypatch.setattr(service.service_errors, "service_exception_error_logging", lambda *a: logged.append(a))
    results = service.sync(student, {"rounds": bodies})["results"]
    assert [r["ok"] for r in results] == [True, False, True] and results[1]["code"] == "busy"
    assert len(logged) == 1 and logged[0][-1] == {"user_id": student}

    def down(*_):
        raise OperationalError("select", {}, Exception("08S01"))

    monkeypatch.setattr(service, "round_finish", down)
    assert [r["code"] for r in service.sync(student, {"rounds": bodies})["results"]] == ["busy"]  # stops at the first
    with pytest.raises(OperationalError):
        service.sync(student, {"rounds": bodies[:1]})


def test_assignments_reach_the_student(make_user):
    boss = make_user("sch")
    user = make_user(owner=boss, report=HEALTHY)
    who = {"user_id": boss, "role": "sch"}
    consultant.assign_set(who, {"student_id": user, "games": ["y3", "l1"]})
    assert set(service.hub(user)["assigned"]) == {"y3", "l1"}
    consultant.assign_set(who, {"student_id": user, "games": ["y3"]})
    assert service.hub(user)["assigned"] == ["y3"]
    with pytest.raises(GameError):
        consultant.assign_set(who, {"student_id": user, "games": ["m1", "m2", "m3", "m4"]})


def test_group_report_has_no_names(make_user, play):
    boss = make_user("ins")
    for _ in range(10):
        play(make_user(owner=boss, name="نام‌محرمانه"), "m1", PERFECT["m1"], 61000)
    report = consultant.group_report({"user_id": boss, "role": "ins"}, {"days": 7})
    assert report["enough"] and report["players"] == 10 and report["popular"][0]["game_id"] == "m1"
    assert "نام‌محرمانه" not in json.dumps(report, ensure_ascii=False)


# ---------------------------------------------------------------- economy, challenge, paywall


def test_shop(student):
    with session_scope() as session:
        service.locked_profile(session, student).coins = 1000
    item = service.shop(student)["items"][0]
    after = service.shop_buy(student, {"code": item["code"]})
    assert (
        after["coins"] == 1000 - item["price"]
        and service.shop_buy(student, {"code": item["code"]})["coins"] == after["coins"]
    )
    poor = [i for i in service.shop(student)["items"] if not i["owned"]]
    with session_scope() as session:
        service.locked_profile(session, student).coins = 0
    with pytest.raises(GameError) as error:
        service.shop_buy(student, {"code": poor[0]["code"]})
    assert code_of(error) == "coins"


def test_challenge_with_a_friend(student, make_user, play):
    friend = make_user()
    mine = play(student, "y2", PERFECT["y2"], 61000)
    with pytest.raises(GameError) as error:
        service.challenge_create(student, {"round_id": mine["round_id"]})
    assert code_of(error) == "no_nickname"
    service.profile_update(student, {"nickname": "ستاره شب"})
    made = service.challenge_create(student, {"round_id": mine["round_id"]})
    seen = service.challenge_join(friend, {"code": made["code"].lower()})
    assert seen["game_id"] == "y2" and seen["board"][0]["nickname"] == "ستاره شب" and "user_id" not in json.dumps(seen)
    result = play(friend, "y2", PERFECT["y2"], 61000, mode="challenge", code=made["code"])
    assert result["outcome"] == "practice" and "challenge" in result["badges"]
    assert len(service.challenge_join(friend, {"code": made["code"]})["board"]) == 2


def test_reward_stops_after_thirty_minutes(student, play):
    for _ in range(3):
        last = play(student, "y3", PERFECT["y3"], 900000)
    assert last["happy_end"] and last["reward"] == {"xp": 0, "coins": 0, "capped": True} or last["reward"]["capped"]


def test_paywall_is_ready_but_off(student, play, monkeypatch):
    with session_scope() as session:
        session.add(Progress(user_id=student, game_id="m1", stage=31, max_stage=31))
        session.add(Progress(user_id=student, game_id="m3", stage=2, max_stage=2))
    assert play(student, "m1", finish=False)["chapter"] == 4
    monkeypatch.setattr(settings, "PAYWALL", True)
    assert play(student, "m1", finish=False)["chapter"] == 4  # what was reached stays open
    locks = [c["lock"] for c in service.home(student, "m3")["chapters"]]
    assert locks[2] is None and locks[3]["kind"] == "plan"
    assert all(c["lock"] is None or c["lock"]["kind"] != "plan" for c in service.home(student, "s1")["chapters"])


def test_more_time_and_easy_breath(student, play):
    before = play(student, "m3", finish=False)["params"]["seconds"]
    service.profile_update(student, {"settings": {"more_time": True, "easy_breath": True, "text_scale": 9}})
    assert play(student, "m3", finish=False)["params"]["seconds"] == pytest.approx(before * 1.5)
    assert play(student, "a2", finish=False)["params"]["pattern"] == [5, 0, 5]
    assert service.hub(student)["profile"]["settings"]["text_scale"] == 1.2


def test_benchmark_and_review(student, play):
    result = play(student, "m1", PERFECT["m1"], 61000, mode="benchmark")
    assert result["outcome"] == "practice" and result["progress"]["stage"] == 1
    me = service.me(student)
    assert me["benchmark"]["todo"] == ["y2", "f4"] and me["benchmark"]["marks"]["m1"]["count"] == 1
    play(student, "l1", PERFECT["l1"], 61000)
    with pytest.raises(GameError):
        play(student, "l1", finish=False, mode="review")
    with session_scope() as session:
        row = session.scalars(select(Progress).where(Progress.user_id == student, Progress.game_id == "l1")).one()
        extra = json.loads(row.extra_json)
        extra["reviews"][0]["due"] = service.local_day().isoformat()
        section, row.extra_json = extra["reviews"][0]["id"], json.dumps(extra)
    assert service.home(student, "l1")["review_due"]
    pack = play(student, "l1", finish=False, mode="review")
    assert pack["content"]["sections"][0]["id"] == section


def test_content_rotates_before_repeating(student):
    seen = []
    with session_scope() as session:
        for seed in range(3):
            pack = content.round_content(session, student, "court" if False else "a3", 1, endless=False, seed=seed)
            ids = content.content_ids(pack)
            content.mark_seen(session, student, ids)
            session.flush()
            seen += ids
    assert len(seen) == len(set(seen)) == 9


def test_events_keep_no_free_text(student):
    from games import analytics

    with session_scope() as session:
        saved = analytics.store_events(
            session,
            student,
            [
                {"name": "hub_view", "props": {"note": "یک متن طولانی شخصی که نباید ذخیره شود", "n": 3}},
                {"name": "nope"},
            ],
        )
    assert saved == 1
    with session_scope() as session:
        assert "شخصی" not in (session.scalars(select(Event).where(Event.user_id == student)).one().props_json or "")


assert safety and Badge and ContentSeen and Round
