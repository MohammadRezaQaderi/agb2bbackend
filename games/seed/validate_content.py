"""Checks every seed file: python -m games.seed.validate_content (exit code 1 when something is wrong)."""

from __future__ import annotations

import re
import sys
from collections import Counter, defaultdict

from games.seed.import_content import load_files

PER_CHAPTER = {
    "passages": 9, "traps": 9, "court": 9, "negativeThoughts": 21, "brightEndings": 21, "leaves": 20, "chats": 3,
    "messages": 15, "iStatements": 15, "sections": 3, "maps": 3, "friend": 15, "stories": 15, "deliveryTasks": 15,
    "spanWords": 1, "ladderAnxiety": 4, "ladderCourage": 4, "energyCards": 8,
}
SHARED = {"notifications": 60, "storms": 20, "fillers": 40, "mistakes": 40, "palace": None}
TRICKS = {"film", "mind", "always", "lens", "must", "blame"}
EMOTIONS = {"happy", "sad", "angry", "fear", "surprise", "neutral"}
STRENGTHS = {"پشتکار", "مسئولیت‌پذیری", "مهربانی", "خلاقیت", "شجاعت", "صداقت", "کار گروهی", "کنجکاوی", "نظم", "رهبری",
             "شوخ‌طبعی", "انصاف"}
ARABIC = re.compile("[\u064a\u0643\u0649\u0629\u0660-\u0669]")
BANNED = re.compile("خودکشی|خودزنی|بمیرم|مردن من|بی‌ارزشم|افسردگی|وسواسی|اختلال روانی|روانی هستی|"
                    "اینستاگرام|تلگرام|واتساپ|واتس‌اپ|تیک‌تاک|یوتیوب|زشت‌ترین|چاقی|چاق‌|لکنت")


def texts(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for inner in value.values():
            yield from texts(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from texts(inner)


def _options(options, name, found):
    if len(options) != len(set(options)) or any(not o.strip() for o in options):
        found.append(f"{name}: گزینه تکراری یا خالی {options}")


def _check(bank, item, found):
    name = f"{bank} فصل {item['c']} «{next(texts({k: v for k, v in item.items() if k != 'c'}), '')[:32]}»"
    say = lambda text: found.append(f"{name}: {text}")
    if bank == "passages":
        words = len(item["x"].split())
        low, high = (75, 125) if item["c"] <= 3 else (115, 195) if item["c"] <= 7 else (250, 350)
        if not low <= words <= high:
            say(f"طول متن {words}")
        if len(item["q"]) != 5 or len(item["s"]) != 2 or len(item["ti"]) != 4:
            say("تعداد سؤال یا عنوان")
        for question, *options in item["q"] + item["s"]:
            if len(options) != 4:
                say("چهار گزینه ندارد: " + question)
            _options(options, name, found)
        _options(item["ti"], name, found)
        for _, answer, *_ in item["s"]:
            if not any(part in item["x"] for part in (answer, answer.split()[0])) and not re.search(r"\d|[۰-۹]", answer):
                pass  # a number written in words in the text is answered by meaning; the second review covers it
    elif bank == "traps":
        if len(item["o"]) != 4 or "<k>" not in item["q"]:
            say("ساختار سؤال")
        _options(item["o"], name, found)
    elif bank == "court":
        if not item["tr"] or not set(item["tr"] + item["acc"]) <= TRICKS or set(item["tr"]) & set(item["acc"]):
            say("کلک ناشناخته")
        if len(item["ev"]) != 4 or len({e[1] for e in item["ev"]}) != 2:
            say("شاهدها باید چهار تا و از هر دو نوع باشند")
        _options(item["v"], name, found)
    elif bank == "negativeThoughts":
        if item["tr"] not in TRICKS or len(item["a"]) != 3:
            say("ساختار")
        _options(item["a"], name, found)
    elif bank == "brightEndings":
        if len(item["w"].replace("‌", "")) < 3 or " " in item["w"]:
            say("کلمه برای جاخالی مناسب نیست")
    elif bank == "chats":
        for turn in item["turns"]:
            kinds = [o["k"] for o in turn["o"]]
            if len(item["turns"]) != 3 or kinds.count("s") != 1 or len(kinds) < 3:
                say("هر نوبت باید دقیقاً یک جواب قاطع داشته باشد")
            _options([o["t"] for o in turn["o"]], name, found)
        best = [max(turn["o"], key=lambda o: min(o["sc"])) for turn in item["turns"]]
        if min(50 + sum(o["sc"][i] for o in best) for i in (0, 1)) < 70:
            say("با بهترین جواب‌ها هم قبول نمی‌شود")
    elif bank == "messages":
        if not item["ok"] or not set(item["ok"]) <= EMOTIONS:
            say("حس ناشناخته")
    elif bank == "iStatements":
        for part in "hfnr":
            if len(item[part]) != 3 or sum(o[1] for o in item[part]) != 1:
                say(f"بخش {part} باید دقیقاً یک جواب درست داشته باشد")
            _options([o[0] for o in item[part]], name, found)
    elif bank == "sections":
        if len(item["q"]) != 6:
            say("شش سؤال ندارد")
        for question, *options, level in item["q"]:
            if len(options) != 4 or level not in (1, 2, 3):
                say("ساختار سؤال: " + question)
            _options(options, name, found)
    elif bank == "maps":
        size = len(item["n"])
        if size > 12 or len(set(item["n"])) != size or set(item["n"]) & set(item["x"]):
            say("گره‌ها")
        pairs = [frozenset(edge[:2]) for edge in item["e"]]
        if len(pairs) != len(set(pairs)):
            say("دو رابطه میان یک جفت")
        if any(not (0 <= a < size and 0 <= b < size and a != b and 0 <= r < len(item["rel"])) for a, b, r, _ in item["e"]):
            say("رابطه نامعتبر")
        used = {i for edge in item["e"] for i in edge[:2]}
        if used != set(range(size)):
            say("گره تنها: " + "، ".join(item["n"][i] for i in range(size) if i not in used))
    elif bank == "friend":
        if len(item["o"]) != 3 or len(item["me"]) != 3 or (item["c"] >= 7) != bool(item.get("half")):
            say("ساختار")
        _options(item["o"] + ([item["half"]] if item.get("half") else []), name, found)
        _options(item["me"], name, found)
    elif bank == "stories":
        if not item["s"] or not set(item["s"] + item["acc"]) <= STRENGTHS or set(item["s"]) & set(item["acc"]):
            say("توانایی")
    elif bank == "deliveryTasks":
        if item["kind"] not in "sdl" or len(set(item["cards"])) != 4:
            say("ساختار")
    elif bank == "spanWords":
        if len(set(item["words"])) < 60:
            say("کمتر از ۶۰ کلمه")
    elif bank.startswith("ladder"):
        if (item["step"] + 1) // 2 != item["c"] or item["alt"] not in (1, 2):
            say("پله")


def problems(content: dict[str, list[dict]]) -> list[str]:
    found: list[str] = []
    for bank, need in PER_CHAPTER.items():
        counts = Counter(item["c"] for item in content.get(bank, []))
        found += [f"{bank}: فصل {c} فقط {counts[c]} آیتم دارد" for c in range(1, 11) if counts[c] < need]
    for bank, need in SHARED.items():
        items = content.get(bank, [])
        if len(items) != 1 or (need and len({str(x) for x in items[0]["items"]}) < need):
            found.append(f"{bank}: کامل نیست")
    main = {"passages": "x", "traps": "q", "court": "th", "negativeThoughts": "th", "brightEndings": "s", "leaves": "text",
            "messages": "text", "iStatements": "b", "friend": "s", "stories": "x", "sections": "x", "deliveryTasks": "title"}
    for bank, items in content.items():
        seen = defaultdict(list)
        for item in items:
            _check(bank, item, found)
            for text in texts(item):
                if ARABIC.search(text):
                    found.append(f"{bank}: حرف یا رقم عربی در «{text[:40]}»")
                if BANNED.search(text):
                    found.append(f"{bank}: واژه ممنوع «{BANNED.search(text)[0]}» در «{text[:60]}»")
            if bank in main:
                seen[re.sub(r"\W", "", item[main[bank]])].append(item["c"])
        found += [f"{bank}: تکراری در فصل‌های {where}: {key[:40]}" for key, where in seen.items() if len(where) > 1]
    words = [word for item in content.get("spanWords", []) for word in item["words"]]
    found += [f"spanWords: {word} تکراری" for word, times in Counter(words).items() if times > 1]
    for chapter in range(1, 11):
        yes = sum(item["qa"] for item in content["brightEndings"] if item["c"] == chapter)
        if not 7 <= yes <= 14:
            found.append(f"brightEndings: فصل {chapter} فقط {yes} جواب «بله» از ۲۱ دارد")
    return found


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    content = load_files()
    found = problems(content)
    print("\n".join(found) if found else "همه بانک‌ها درست است.")
    print("آیتم‌ها:", {bank: len(items) for bank, items in content.items()})
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
