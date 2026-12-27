"""The 36 games and 10 worlds. Adding a game means one entry here and one rule in criteria.py."""

from __future__ import annotations

from dataclasses import dataclass, field

WORLDS = {
    1: {"name": "شهر نورِد", "skill": "سرعت مطالعه", "color": "#2B8CFF", "accent": "#7CF5FF"},
    2: {"name": "کارخانه جرقه", "skill": "سرعت و دقت محاسبه", "color": "#FF6A2B", "accent": "#FFD23F"},
    3: {"name": "جزیره خاطره", "skill": "حافظه", "color": "#9B5CFF", "accent": "#FF8AE2"},
    4: {"name": "برج زوم", "skill": "تمرکز", "color": "#FF3D81", "accent": "#FFC2D9"},
    5: {"name": "ساحل موج", "skill": "آرامش در فشار", "color": "#12C2C2", "accent": "#B6FFF0"},
    6: {"name": "دره فانوس", "skill": "حال خوب و انرژی", "color": "#FFB020", "accent": "#FFF1A8"},
    7: {"name": "رودخانه رها", "skill": "رها کردن", "color": "#4D7CFE", "accent": "#A8F0C6"},
    8: {"name": "محله رفاقت", "skill": "رابطه با دیگران", "color": "#1FC77E", "accent": "#D8FF6B"},
    9: {"name": "آزمایشگاه چرا", "skill": "یادگیری عمیق", "color": "#B8E62E", "accent": "#5B2BFF"},
    10: {"name": "قله من", "skill": "اعتمادبه‌نفس", "color": "#FF5A36", "accent": "#FFD9A0"},
}

CALM_WORLDS = frozenset({5, 6, 7, 8, 10})     # no ghost, no leaderboard, flat XP
GUARDED_WORLDS = frozenset({5, 6, 7, 10})     # behind the safety lock
CHALLENGE_GAMES = frozenset({"m1", "m2", "m3", "y2", "f4"})
BENCHMARK_GAMES = ("m1", "y2", "f4")
STARTER_GAMES = ("m1", "y2", "f4")


@dataclass(frozen=True)
class Game:
    id: str
    world: int
    name: str
    hero: str
    motto: str
    skill: str
    seconds: int                 # typical round length shown on the cover
    per_ch: int
    pass_need: int
    min_ms: int                  # a round can not honestly be shorter than this
    banks: tuple = ()            # content banks used by a round
    resumable: bool = False      # keeps a mid-round checkpoint
    resume_days: int = 1
    counsel_from: int | None = None  # chapters from here on need the consultant
    fields: tuple = field(default=())  # stored education_field codes it suits; empty = everyone

    @property
    def total(self) -> int:
        return 20 if self.id == "m5" else self.per_ch * 10

    @property
    def calm(self) -> bool:
        return self.world in CALM_WORLDS

    @property
    def guarded(self) -> bool:
        return self.world in GUARDED_WORLDS


def _g(id, world, name, hero, motto, skill, seconds, per_ch, pass_need, min_ms, **extra) -> Game:
    return Game(id, world, name, hero, motto, skill, seconds, per_ch, pass_need, min_ms, **extra)


_ALL = [
    _g("r1", 1, "ریل کلمه‌ها", "تاز", "تندتر بخوان، چیزی جا نگذار", "سرعت خواندن", 120, 3, 1, 15000,
       banks=("passages",), resumable=True),
    _g("r2", 1, "چشم عقاب", "تیزپر", "یک نگاه، چند کلمه", "دیدن گروهی کلمه‌ها", 60, 10, 2, 8000,
       banks=("spanWords",)),
    _g("r3", 1, "شکارچی سرنخ", "سرنخ", "جواب را شکار کن، همه را نخوان", "جست‌وجوی سریع در متن", 120, 3, 1, 8000,
       banks=("passages",)),
    _g("r4", 1, "تله‌یاب", "گوش‌به‌زنگ", "تله سؤال را قبل از او ببین", "دقت در صورت سؤال", 120, 3, 1, 10000,
       banks=("traps", "fillers")),
    _g("m1", 2, "باران حساب", "قطره", "قبل از زمین خوردن، حلش کن", "محاسبه سریع", 90, 10, 2, 9000),
    _g("m2", 2, "نبرد سرعت", "جرقه", "ده راند با سایه خودت", "تصمیم سریع", 75, 10, 2, 5000),
    _g("m3", 2, "حدس دقیق", "نشان", "تقریب بزن، وقت بخر", "تخمین زدن", 80, 10, 2, 6000),
    _g("m4", 2, "کارآگاه حساب", "ریزبین", "اشتباه کجای خط تولید است؟", "پیدا کردن اشتباه محاسبه", 110, 10, 2, 8000),
    _g("m5", 2, "هزارحساب", "هزار", "هزار ضربه تا سرعت کنکور", "محاسبه شبیه تست", 900, 2, 1, 50000,
       resumable=True, resume_days=60),
    _g("y1", 3, "پژواک نور", "پژواک", "چند قدم قبل را یادت هست؟", "حافظه کوتاه‌مدت", 80, 10, 2, 25000),
    _g("y2", 3, "ردپای نور", "ردپا", "مسیر را تکرار کن", "به یاد سپردن ترتیب", 75, 10, 2, 8000),
    _g("y3", 3, "خانه یادها", "یادو", "هر چیزی را جایی بگذار", "حافظه ماندگار", 180, 10, 2, 30000,
       banks=("palace",), resumable=True, resume_days=2),
    _g("f1", 4, "دیده‌بان ساحل", "ناخدا", "چشم از افق برندار", "تمرکز پیوسته", 150, 10, 2, 60000),
    _g("f2", 4, "فریب‌نخور", "رنگین", "مغزت می‌خواهد گولت بزند", "مهار پاسخ عجولانه", 60, 10, 2, 8000),
    _g("f3", 4, "سکوت اعلان", "هیس", "گوشی می‌لرزد، تو نمی‌لرزی", "نادیده گرفتن مزاحم", 80, 10, 2, 10000,
       banks=("notifications",)),
    _g("f4", 4, "عددیاب", "چابک", "به ترتیب، سریع، بدون گم شدن", "جست‌وجوی سریع", 45, 10, 2, 1500),
    _g("a1", 5, "لبخندیاب", "لبخند", "چهره آرام را پیدا کن", "تمرین توجه", 60, 10, 2, 6000),
    _g("a2", 5, "قایق نفس", "موجی", "با موج نفس بکش", "آرام شدن", 100, 5, 1, 45000, banks=("storms",)),
    _g("a3", 5, "قاضی منصف", "لاک‌پشت دانا", "فکرت را محاکمه کن", "سنجیدن فکرها", 150, 3, 1, 15000,
       banks=("court",)),
    _g("a4", 5, "آزمایش واقعیت", "جیک", "ترست راست می‌گوید؟", "امتحان کردن قدم کوچک", 120, 2, 1, 0,
       banks=("ladderAnxiety",), resumable=True, resume_days=7, counsel_from=6),
    _g("d1", 6, "نگهبان فانوس", "فانوس", "نگذار سایه‌ها به نور برسند", "نگاه متعادل", 110, 3, 1, 12000,
       banks=("negativeThoughts",)),
    _g("d2", 6, "هفت چراغ", "هفتی", "هر روز یک کار کوچک", "انرژی روزانه", 60, 1, 1, 0,
       banks=("energyCards",), resumable=True, resume_days=21, counsel_from=5),
    _g("d3", 6, "پایان روشن", "رنگو", "داستان می‌تواند خوب تمام شود", "نگاه روشن‌تر", 110, 3, 1, 12000,
       banks=("brightEndings",)),
    _g("o1", 7, "بگذار کج باشد", "باشه", "کامل نبودن هم قبول است", "کنار آمدن با ناتمامی", 100, 5, 1, 40000,
       counsel_from=6),
    _g("o2", 7, "برگ روی رود", "رها", "فکر آمد؟ بگذار برود", "رها کردن فکر", 90, 5, 1, 20000,
       banks=("leaves",)),
    _g("o3", 7, "یک‌بار و تمام", "تمام", "جواب دادی؟ برو بعدی", "جلو رفتن بدون برگشت", 90, 10, 2, 9000),
    _g("o4", 7, "تحویل سر وقت", "پیک", "خوبِ امروز، بهتر از عالیِ هیچ‌وقت", "تحویل به‌موقع", 150, 3, 1, 12000,
       banks=("deliveryTasks", "mistakes")),
    _g("s1", 8, "چت سخت", "رفیق", "محترمانه بگو نه", "نه گفتن محترمانه", 75, 3, 1, 4000, banks=("chats",)),
    _g("s2", 8, "حس‌خوان", "نگار", "پشت پیام چه حسی است؟", "فهمیدن حس دیگران", 90, 3, 1, 9000,
       banks=("messages",)),
    _g("s3", 8, "جمله‌ساز من", "پازل", "از خودت بگو، نه از او", "گفتن حرف دل", 110, 3, 1, 10000,
       banks=("iStatements",)),
    _g("l1", 9, "حدس اول", "چرا", "اول حدس بزن، بعد بخوان", "یادگیری ماندگار", 180, 3, 1, 20000,
       banks=("sections",), resumable=True, resume_days=7),
    _g("l2", 9, "کلید درست", "کلیدو", "اول بفهم کدام روش", "انتخاب روش حل", 150, 10, 2, 12000,
       fields=("mathematics", "experimental", "technical_vocational_work_knowledge")),
    _g("l3", 9, "نقشه‌ساز", "تارا", "مفهوم‌ها را به هم وصل کن", "ارتباط مفهوم‌ها", 180, 3, 1, 8000,
       banks=("maps",), resumable=True, resume_days=7),
    _g("e1", 10, "رفیق خودم", "برفی", "با خودت هم رفیق باش", "مهربانی با خود", 100, 3, 1, 10000,
       banks=("friend",)),
    _g("e2", 10, "گنج‌یاب توانایی", "گنجو", "توانایی پنهان را پیدا کن", "شناخت توانایی‌ها", 110, 3, 1, 10000,
       banks=("stories",)),
    _g("e3", 10, "پله‌های جسارت", "قله", "یک قدم کوچک، امروز", "قدم‌های شجاعانه", 120, 2, 1, 0,
       banks=("ladderCourage",), resumable=True, resume_days=7, counsel_from=6),
]

GAMES: dict[str, Game] = {game.id: game for game in _ALL}
GAME_IDS = tuple(GAMES)


def main_path_end(game: Game) -> int:
    """Last chapter of the official main path (the compass piece is earned here at the latest)."""
    return game.counsel_from - 1 if game.counsel_from else 5


def public_game(game: Game) -> dict:
    return {
        "id": game.id, "world": game.world, "name": game.name, "hero": game.hero, "motto": game.motto,
        "skill": game.skill, "seconds": game.seconds, "per_ch": game.per_ch, "total": game.total,
        "pass_need": game.pass_need, "calm": game.calm, "challenge": game.id in CHALLENGE_GAMES,
    }
