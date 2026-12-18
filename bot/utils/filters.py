import asyncio
from collections import deque
import html
import logging
import re
import time
from dataclasses import dataclass

from aiogram import Bot
from aiogram.enums import ChatMemberStatus, MessageEntityType
from aiogram.types import Message, MessageOriginChannel, MessageOriginChat

from config import conf
from db.models.model import BadWord, BotSetting, Group, GroupAdmin, User

# 1. Severe unambiguous profanity (Uzbek Latin/Cyrillic, Russian, English)
# NOTE: Words that collide with normal chat/creator phrases ('am', 'profilda', 'oneni', 'sharmanda', 'iflos') are NOT here.
BASE_BAD_WORDS: tuple[str, ...] = (
    "jala",
    "jalap",
    "jallab",
    "jalab",
    "fohisha",
    "foxisha",
    "kotlar",
    "kotla",
    "kutlar",
    "ko't",
    "ko'tlar",
    "suka",
    "suchka",
    "gandon",
    "gandonla",
    "gandonlar",
    "amingni",
    "qotaq",
    "qotoq",
    "qoto",
    "qutaq",
    "qotogm",
    "qotog'im",
    "qo'toq",
    "dalbayob",
    "dalbayop",
    "dalbaeb",
    "dolbaeb",
    "oneni ski",
    "oneni ami",
    "onangni sik",
    "daxxuya",
    "daxuya",
    "pidaraz",
    "pidaras",
    "pidr",
    "pedik",
    "haromzoda",
    "xaromzoda",
    "yban",
    "yeban",
    "eban",
    "yiban",
    "ebanutiy",
    "sikaman",
    "skaman",
    "sikay",
    "sikey",
    "sikish",
    "naxuy",
    "nahuy",
    "xuy",
    "xuynya",
    "blya",
    "blyat",
    "пидараз",
    "пидарас",
    "сука",
    "сучка",
    "онени ски",
    "онени ами",
    "сикаман",
    "котлар",
    "гандон",
    "сикай",
    "бля",
    "блять",
    "нахуй",
    "хуй",
    "хуйня",
    "пиздец",
    "пизда",
    "ебать",
    "ебан",
    "далбаёб",
    "долбоеб",
    "шалава",
    "шлюха",
    "жала",
    "жалаб",
    "жалап",
    "жаллаб",
    "фоҳиша",
    "фохиша",
    "кўт",
    "кўтлар",
    "кутлар",
    "қўтоқ",
    "қотоқ",
    "қотақ",
    "қутақ",
    "қўтоғим",
    "амингни",
    "онангни сик",
    "сикиш",
    "ҳаромзода",
    "харомзода",
    "fuck",
    "fucking",
    "bitch",
    "asshole",
    "pussy",
)
# Removed on purpose (ordinary words / names that caused false deletes):
# "kot" (cat), "dick" (name), "amini"/"амини" (surname), "pashol" (moved to mild).

# 2. Mild insults / rude words (separate toggle, OFF by default to avoid deleting friendly jokes)
MILD_BAD_WORDS: tuple[str, ...] = (
    "jinni",
    "jinnivoy",
    "axmoq",
    "ahmoq",
    "tentak",
    "iflos",
    "maraz",
    "sharmanda",
    "haromi",
    "xaromi",
    "itvachcha",
    "itwachcha",
    "mol",
    "eshshak",
    "pashol",
    "дурак",
    "дебил",
    "идиот",
    "тупой",
    "мразь",
    "тварь",
    "урод",
    "хароми",
    "ҳароми",
    "жинни",
    "жиннивой",
    "ахмоқ",
    "аҳмоқ",
    "тентак",
    "ифлос",
    "мараз",
    "шарманда",
    "итвачча",
    "эшшак",
)

# 3. Syllable-split / symbol-obfuscated profanity (bo'g'imlarga bo'lib yozish: s u k a, q*o*t*o*q, ja lap, ko' t)
OBFUSCATED_SWEAR_PATTERN = re.compile(
    r"(?<!\w)(?:"
    r"s[\W_]{0,2}u[\W_]{0,2}k[\W_]{0,2}a|"
    r"j[\W_]{0,2}a[\W_]{0,2}l[\W_]{0,2}a[\W_]{0,2}[bp]|"
    r"k[\W_]{1,2}[o0u'][\W_]{1,2}t|"
    r"q[\W_]{0,2}[o0u'][\W_]{0,2}t[\W_]{0,2}[o0a][\W_]{0,2}q|"
    r"g[\W_]{0,2}a[\W_]{0,2}n[\W_]{0,2}d[\W_]{0,2}[o0][\W_]{0,2}n|"
    r"s[\W_]{0,2}i[\W_]{0,2}k[\W_]{0,2}a[\W_]{0,2}m[\W_]{0,2}a[\W_]{0,2}n|"
    r"d[\W_]{0,2}a[\W_]{0,2}l[\W_]{0,2}b[\W_]{0,2}a[\W_]{0,2}y[\W_]{0,2}[o0][\W_]{0,2}[bp]|"
    r"p[\W_]{0,2}i[\W_]{0,2}d[\W_]{0,2}a[\W_]{0,2}r[\W_]{0,2}a[\W_]{0,2}[sz]|"
    r"n[\W_]{0,2}a[\W_]{0,2}[xh][\W_]{0,2}u[\W_]{0,2}y|"
    r"b[\W_]{0,2}l[\W_]{0,2}y[\W_]{0,2}a[\W_]{0,2}t?|"
    r"x[\W_]{1,2}u[\W_]{1,2}y|"
    r"с[\W_]{0,2}у[\W_]{0,2}к[\W_]{0,2}а|"
    r"ж[\W_]{0,2}а[\W_]{0,2}л[\W_]{0,2}а[\W_]{0,2}[бп]|"
    r"к[\W_]{1,2}[ўу][\W_]{1,2}т|"
    r"[қк][\W_]{0,2}[ўоу][\W_]{0,2}т[\W_]{0,2}[оа][\W_]{0,2}[қк]|"
    r"г[\W_]{0,2}а[\W_]{0,2}н[\W_]{0,2}д[\W_]{0,2}о[\W_]{0,2}н|"
    r"с[\W_]{0,2}и[\W_]{0,2}к[\W_]{0,2}а[\W_]{0,2}м[\W_]{0,2}а[\W_]{0,2}н|"
    r"д[\W_]{0,2}а[\W_]{0,2}л[\W_]{0,2}б[\W_]{0,2}а[\W_]{0,2}[ёе][\W_]{0,2}[бп]|"
    r"п[\W_]{0,2}и[\W_]{0,2}д[\W_]{0,2}а[\W_]{0,2}р[\W_]{0,2}а[\W_]{0,2}[зс]|"
    r"н[\W_]{0,2}а[\W_]{0,2}х[\W_]{0,2}у[\W_]{0,2}й|"
    r"б[\W_]{0,2}л[\W_]{0,2}я[\W_]{0,2}т?ь?|"
    r"х[\W_]{1,2}у[\W_]{1,2}й|"
    r"п[\W_]{0,2}и[\W_]{0,2}з[\W_]{0,2}д[\W_]{0,2}е[\W_]{0,2}ц"
    r")(?!\w)",
    re.IGNORECASE,
)

# High-precision Vacancy / Job Ad / Resume / Freelance Service phrases
# "kerakmas" / "kerakmidi" (= NOT needed) are excluded on purpose.
_NEED_WORD = r"(?:kerak(?!mas|midi|emas)\w*|kere(?!mas)\w*|kerek\w*|kereg\w*|kk)"
_NOT_NEGATED = r"(?!\s+(?:emas|edi|ekan|bo'?lmaydi))"
_JOB_ROLE = (
    r"(?:ishchi(?:lar)?|xodim(?:lar)?|hodim(?:lar)?|sotuvchi(?:lar)?|kassir(?:lar)?|"
    r"haydovchi(?:lar)?|kurier(?:lar)?|kuryer(?:lar)?|menejer(?:lar)?|manager(?:lar)?|"
    r"m[ao]bil[ao]graf(?:lar)?|vid[ie]ograf(?:lar)?|m[ao]ntajor(?:lar)?|m[ao]ntajchi(?:lar)?|"
    r"operator(?:lar)?|smm(?:chi(?:lar)?)?|targetolog(?:lar)?|dizayner(?:lar)?|fotograf(?:lar)?|"
    r"syomkachi(?:lar)?|somkachi(?:lar)?|reelschi(?:lar)?|kamerachi(?:lar)?|kontentmeyker(?:lar)?|"
    r"content\s*creator(?:lar)?)"
)
_RU_JOB_ROLE = (
    r"(?:мобилограф\w*|видеограф\w*|монтажер\w*|монтажёр\w*|оператор\w*|смм\w*|"
    r"таргетолог\w*|дизайнер\w*|фотограф\w*|сотрудник\w*|работник\w*|продавец\w*|"
    r"курьер\w*|менеджер\w*|помощник\w*|девушк\w*|парн\w*)"
)
_SERVICE_NOUN = (
    r"(?:m[ao]ntaj|videom[ao]ntaj|video\s*m[ao]ntaj|video|vd|vid(?:yo|eo|o)?|rolik|"
    r"syomka|s'yomka|somka|reels|rilz|storis|stories|dizayn|logo|logotip|banner|"
    r"obloshka|oblojka|shapka|intro|prevyu|avatarka|target|smm|senariy|stsenariy|"
    r"sayt|veb\s*sayt|bot|slayd|prezentatsiya|animatsiya|vfx)"
)
_OFFER_FOR_YOU = (
    r"(?:[qk]ilib\s+ber(?:aman|amiz|amn|amz|voman|vomman)|"
    r"[qk]ib\s+ber(?:aman|amiz|amn|amz)|"
    r"[qk]b\s+ber(?:aman|amiz|amn|amz)|"
    r"[qk]ber(?:aman|amiz|amn|amz)|"
    r"tayyorlab\s+ber(?:aman|amiz|amn|amz)|"
    r"yasab\s+ber(?:aman|amiz|amn|amz)|"
    r"t[ao][xh]lab\s+ber(?:aman|amiz|amn|amz)|"
    r"yozib\s+ber(?:aman|amiz|amn|amz)|"
    r"chizib\s+ber(?:aman|amiz|amn|amz))"
)
_NON_HIRING_BRIDGE = (
    r"(?!.*\b(?:uchun|bo'?lish\w*|bolish\w*|sifatida|qanaqa|qaysi|qanday|nima\w*|"
    r"telefon\w*|kamera\w*|dastur\w*|programma\w*|kurs\w*|chiroq\w*|mikrofon\w*|noutbuk\w*|ilova\w*)\b)"
)

VACANCY_PATTERN = re.compile(
    r"(?:"
    r"(?<!\w)(?:vakansi?ya|vakansi?yalar|rezyume|вакансия|вакансии|резюме|подработка)(?!\w)|"
    r"ishga\s+taklif|"
    r"ishga\s+[qk]abul|"
    rf"(?<!\w)ish\s+(?:{_NEED_WORD}|bormi|[qk]idir\w*|izlay\w*)(?!\w){_NOT_NEGATED}|"
    rf"(?<!\w){_JOB_ROLE}(?!\w)(?=(?:[^\n.!?]{{0,35}}?)\b(?:{_NEED_WORD}|bormi|[qk]idir\w*|izlay\w*|olamiz|[qk]abul)(?!\w){_NOT_NEGATED}){_NON_HIRING_BRIDGE}(?:[^\n.!?]{{0,35}}?)\b(?:{_NEED_WORD}|bormi|[qk]idir\w*|izlay\w*|olamiz|[qk]abul)(?!\w){_NOT_NEGATED}|"
    rf"(?<!\w)(?:{_NEED_WORD}|izlay\w*|[qk]idir\w*)\s+(?:\S+\s+){{0,2}}{_JOB_ROLE}(?!\w)|"
    r"uydan\s+(?:turib\s+)?ishlash|"
    r"onlayn\s+ish\b|"
    r"online\s+ish\b|"
    r"kunlik\s+(?:to'lov|tolov|tulov|daromad|ish\s+[hx]a[qk]i)|"
    r"oylik\s+maosh|"
    r"[xh]i?zmatlar(?:im|imiz)\s*:?|"
    r"[xh]i?zmat(?:im|imiz|larim|larimiz)?ni\s+taklif|"
    r"(?<!\w)[xh]i?zmat(?:i|lar)?\s+(?:bor|mavjud|arzon)(?!\w)|"
    r"[xh]i?zmat\s+k(?:o'r|ur)sat(?:aman|amiz)|"
    r"yuritib\s+ber(?:aman|amiz)|"
    r"upakovka\s+bilan\s+yurit|"
    rf"(?<!\w){_SERVICE_NOUN}\s+(?:(?:va|[hx]amda|arzon|sifatli|tez|onlayn|online|professional)\s+){{0,3}}{_OFFER_FOR_YOU}(?!\w)|"
    rf"(?<!\w)(?:arzon|sifatli|pullik|zakazga|buyurtmaga)\s+(?:\S+\s+){{0,2}}{_SERVICE_NOUN}\s+[qk]i?lam(?:an|iz)(?!\w)|"
    rf"(?<!\w){_SERVICE_NOUN}\s+(?:arzon|sifatli|tez|pullik|zakazga)\s+[qk]i?lam(?:an|iz)(?!\w)|"
    rf"(?<!\w){_SERVICE_NOUN}\s+[qk]lam(?:an|iz)(?!\w)|"
    rf"(?<!\w){_SERVICE_NOUN}\s+[qk]ilam(?:an|iz)\b(?=[\s\S]{{0,80}}(?:\blichka|\bls\b|\bdm\b|yoz\w*|murojaat|nar[xh]|arzon|[xh]i?zmat|kimga|zakaz|buyurtma|p[ao]rtfoli|\+998|\$))|"
    rf"^\s*(?:video\s*)?{_SERVICE_NOUN}\s+[qk]i?laman[\s.!?,]*$|"
    r"p[ao]rtfoli(?:yo|o)\s+(?:beriladi|bor|mavjud|lichkada|lsda)|"
    rf"p[ao]rtfoli(?:yo|o)\s+uchun\s+[^\n.!?]{{0,35}}?(?:{_OFFER_FOR_YOU}|{_SERVICE_NOUN}\s+[qk]i?lam(?:an|iz)|bepul|tekin\w*|arzon|\d+\s*\$)|"
    rf"\b\d+\s*(?:\$|usd|ming|so'?m|sum|у\.?е\.?)\s*(?:ga|dan)?\b[^\n.!?]{{0,55}}?\b{_OFFER_FOR_YOU}(?!\w)|"
    rf"(?<!\w){_OFFER_FOR_YOU}\b[^\n.!?]{{0,40}}?\b\d+\s*(?:\$|usd|ming|so'?m|sum|у\.?е\.?)\b|"
    r"(?:[hx]amkorlik|murojaat|bog'?lanish|alo[qk]a)\s+uchun\s*:?\s*(?:@|\+998|lichka|\bls\b|\bdm\b|tel|raqam|\d{2})|"
    r"\d+\+?\s*yillik\s+tajriba|"
    r"loyihalar\s+bilan\s+[hx]amkorlik|"
    r"suratga\s+olish\s+va\s+m[ao]ntaj\s+[qk]ilish\s+bilan\s+shug'?ullanaman|"
    rf"(?:требуется|требуются|нужен|нужна|нужны|ищу|ищем)\s+(?:\S+\s+){{0,2}}{_RU_JOB_ROLE}|"
    rf"{_RU_JOB_ROLE}\s+(?:\S+\s+){{0,2}}(?:нужен|нужна|нужны)|"
    r"ищу\s+работу|"
    r"работа\s+на\s+дому|"
    r"удаленная\s+работа|"
    r"мои\s+услуги\s*:?|"
    r"для\s+сотрудничества\s*:?"
    r")",
    re.IGNORECASE,
)

# High-precision Commercial Sales / Order-taking / Account & Gear-selling / Phone-Ad phrases
SALES_PATTERN = re.compile(
    r"(?:"
    r"(?<!\w)(?:soti?ladi\w*|soti?lad\b|soti?laman|sotaman|sotamiz|sotuvda|sotyapman|sotvomman|soti?lvotti|sotishga\s+bor|optom|ulgurji|продается|продаётся|продам|продаю|продажа|распродажа)(?!\w)|"
    r"(?<!\w)(?:akk|akkaunt|account)\s+(?:sot\w*|arzon)(?!\w)|"
    r"(?<!\w)(?:akk|akkaunt|account)\s+(?:bor|mavjud)(?!\w)(?=[\s\S]{0,60}(?:sot\w*|arzon|nar[xh]|lichka|\bls\b|\bdm\b|kimga|obunachi|\$|so'?m|ming|\+998))|"
    r"(?<!\w)(?:tayyor|aktiv|obunachili|podpischikli)\s+(?:akk|akkaunt|account|kanal|profil|guruh)(?!\w)|"
    rf"(?<!\w)kimga\s+(?!(?:yoz\w*|murojaat|qilish|berish|tashlash|aytish|kirish|borish|yordam|maslahat|nima\w*|qaysi|qanaqa|qanday|reklama)\b)(?:[\w'+-]+\s+){{1,3}}{_NEED_WORD}(?!\w)(?!\s+(?:bo'?l?sa|bul?sa|edi|ekan))|"
    r"arzon\s+nar[xh](?:da|larda)\b|"
    r"optom\s+nar[xh]|"
    r"nar[xh]\w*\s+(?:kelish\w*|\d[\d\s.,]*(?:so'm|som|sum|ming|\$|usd|у\.е))|"
    r"(?<!\w)[hx]olati\s+(?:yangi|ideal|a'lo|alo)(?!\w)|"
    r"k[ao]robka\s+d[ao]kument|"
    r"(?<!\w)(?:obmen|barter)\s+(?:bor|[qk]ilaman|[qk]ilamiz)(?!\w)|"
    r"(?:zakaz|buyurtma)\s+(?:olamiz|olaman|[qk]abul\s+[qk]ilamiz|bering|asosida)|"
    r"(?:dostavka|dastavka|yetkazib\s+berish)\s+(?:bor|mavjud|bepul|[xh]i?zmati)|"
    r"\+998[\s\-()]?\d{2}[\s\-()]?\d{3}[\s\-()]?\d{2}[\s\-()]?\d{2}|"
    r"принимаем\s+заказы|"
    r"доставка\s+по\s+(?:городу|узбекистану|ташкенту)|"
    r"оптом\s+и\s+в\s+розницу|"
    r"в\s+наличии\s+и\s+под\s+заказ"
    r")",
    re.IGNORECASE,
)

# Bare "18+" / "adult" are NOT enough ("18+ yoshdagilar uchun", "adult education");
# "18+" only counts next to a content word.
ADULT_PATTERN = re.compile(
    r"(?:(?<!\w)(?:xxx|porn|porno|nsfw|onlyfans|erotik|erotika|sex|seks|"
    r"порно|секс|эротика|интим)(?!\w)|"
    r"18\+\s*(?:kontent|video|vidyo|kanal|guruh|content|channel|rasm|foto|видео|канал|контент))",
    re.IGNORECASE,
)

URL_PATTERN = re.compile(
    r"(?:https?://\S+|www\.[a-z0-9-]+\.[a-z]{2,}|"
    r"(?:t\.me|telegram\.me|telegram\.dog)/[a-zA-Z0-9_+]+|"
    r"(?<!\w)[a-z0-9-]{3,}\.(?:uz|ru|com|net|org|io|me|gg|cc|xyz|online|shop|vip|info|biz|pro)(?:/\S*)?(?!\w))",
    re.IGNORECASE,
)

MENTION_PATTERN = re.compile(r"@([a-zA-Z0-9_]{4,})")


@dataclass
class CachedGroupAdmins:
    admin_ids: set[int]
    admin_usernames: set[str]
    is_bot_admin: bool
    expires_at: float


_group_cache: dict[int, tuple[Group, float]] = {}
_admin_cache: dict[int, CachedGroupAdmins] = {}
_word_regex_cache: dict[int, tuple[re.Pattern[str] | None, float]] = {}
_superadmin_cache: tuple[set[int], float] | None = None
_admin_perms_cache: dict[int, tuple[dict[str, bool], float]] = {}
_bot_username_cache: str | None = None
_owner_contact_cache: tuple[str, float] | None = None

CACHE_TTL = 60.0

_logger = logging.getLogger(__name__)
# Strong references to fire-and-forget tasks so the GC never drops them mid-flight.
_background_tasks: set[asyncio.Task] = set()


def _on_task_done(task: asyncio.Task) -> None:
    _background_tasks.discard(task)
    if not task.cancelled() and task.exception() is not None:
        _logger.warning("Background task failed: %r", task.exception())


def spawn(coro) -> asyncio.Task:
    """Runs `coro` in the background, keeping a reference and logging failures."""
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_on_task_done)
    return task


async def get_bot_username(bot: Bot) -> str:
    global _bot_username_cache
    if not _bot_username_cache:
        me = await bot.get_me()
        _bot_username_cache = me.username or ""
    return _bot_username_cache


async def get_owner_contact_html(bot: Bot) -> str:
    """Returns '@OwnerUsername' or clickable link for OWNER_ID."""
    global _owner_contact_cache
    now = time.monotonic()
    if _owner_contact_cache and _owner_contact_cache[1] > now:
        return _owner_contact_cache[0]

    owner_id = conf.bot.OWNER_ID
    if not owner_id:
        return "bot ma'muriyati"

    uname: str | None = None
    u = await User.get(owner_id)
    if u and u.username:
        uname = u.username
    else:
        try:
            chat = await bot.get_chat(owner_id)
            if chat.username:
                uname = chat.username
        except Exception:
            pass

    if uname:
        contact = f"@{html.escape(uname.lstrip('@'))}"
    else:
        contact = f"<a href='tg://user?id={owner_id}'>Bot Admini</a>"

    _owner_contact_cache = (contact, now + 600.0)
    return contact


async def notify_group_disconnected(
    bot: Bot,
    chat_id: int,
    group_title: str,
    extra_user_ids: set[int] | None = None,
    post_in_group_before_leave: bool = False,
    is_channel: bool = False,
) -> int:
    """
    Sends a private DM to the group's owner/admins explaining that the group
    was disconnected from the bot and instructing them to contact the Owner.
    Returns count of private DMs successfully delivered.
    """
    contact = await get_owner_contact_html(bot)
    safe_title = html.escape(group_title or "Guruh")
    dm_text = (
        f"🚫 <b>«{safe_title}» botdan uzildi!</b>\n\n"
        "Bot ma'muriyati ushbu guruh/kanalda bot faoliyatini to'xtatdi.\n"
        f"Faollashtirish yoki ulanish bo'yicha bot admini bilan bog'laning: <b>{contact}</b>"
    )

    targets: set[int] = set(extra_user_ids or set())
    grp = await Group.get(chat_id)
    if grp and grp.added_by:
        targets.add(grp.added_by)
    targets |= await GroupAdmin.get_ids(chat_id)

    # Do not spam system super-admins/owner with client disconnect DMs
    skip_ids = set(conf.bot.ADMINS)
    if conf.bot.OWNER_ID:
        skip_ids.add(conf.bot.OWNER_ID)
    targets -= skip_ids

    sent = 0
    for uid in targets:
        if uid <= 0 or uid == 1087968824:
            continue
        try:
            await bot.send_message(chat_id=uid, text=dm_text, parse_mode="HTML")
            sent += 1
        except Exception:
            pass

    if sent == 0 and post_in_group_before_leave and not is_channel:
        try:
            await bot.send_message(chat_id=chat_id, text=dm_text, parse_mode="HTML")
        except Exception:
            pass

    return sent


def invalidate_group_cache(chat_id: int) -> None:
    _group_cache.pop(chat_id, None)


def invalidate_admin_cache(chat_id: int) -> None:
    _admin_cache.pop(chat_id, None)


def invalidate_word_cache(chat_id: int | None = None) -> None:
    if chat_id is None:
        _word_regex_cache.clear()
    else:
        _word_regex_cache.pop(chat_id, None)


def invalidate_superadmin_cache() -> None:
    global _superadmin_cache
    _superadmin_cache = None
    _admin_perms_cache.clear()


def invalidate_admin_perms_cache(user_id: int | None = None) -> None:
    if user_id is None:
        _admin_perms_cache.clear()
    else:
        _admin_perms_cache.pop(user_id, None)


def is_owner(user_id: int) -> bool:
    return bool(conf.bot.OWNER_ID) and user_id == conf.bot.OWNER_ID


async def is_superadmin(user_id: int) -> bool:
    global _superadmin_cache
    if is_owner(user_id) or user_id in conf.bot.ADMINS:
        return True
    now = time.monotonic()
    if _superadmin_cache is None or _superadmin_cache[1] < now:
        db_admins = {u.id for u in await User.get_superadmins()}
        _superadmin_cache = (db_admins, now + CACHE_TTL)
    return user_id in _superadmin_cache[0]


async def get_admin_perms_cached(user_id: int) -> dict[str, bool]:
    now = time.monotonic()
    cached = _admin_perms_cache.get(user_id)
    if cached and cached[1] > now:
        return cached[0]
    perms = await User.get_admin_perms(user_id)
    _admin_perms_cache[user_id] = (perms, now + CACHE_TTL)
    return perms


async def has_admin_perm(user_id: int, perm: str) -> bool:
    if is_owner(user_id):
        return True
    if not await is_superadmin(user_id):
        return False
    perms = await get_admin_perms_cached(user_id)
    return bool(perms.get(perm, False))


async def get_cached_group(
    chat_id: int,
    title: str = "Guruh",
    chat_type: str = "supergroup",
    username: str | None = None,
) -> Group:
    now = time.monotonic()
    cached = _group_cache.get(chat_id)
    if cached and cached[1] > now:
        return cached[0]
    group = await Group.get(chat_id)
    if group is None:
        group = await Group.upsert(
            chat_id=chat_id, title=title, chat_type=chat_type, username=username
        )
    _group_cache[chat_id] = (group, now + CACHE_TTL)
    return group


ADMIN_CACHE_TTL = 300.0
_admin_refreshing: set[int] = set()


async def _do_sync_group_admins(bot: Bot, chat_id: int) -> CachedGroupAdmins:
    now = time.monotonic()
    cached = _admin_cache.get(chat_id)
    admin_ids: set[int] = set()
    admin_usernames: set[str] = set()
    is_bot_admin = False

    try:
        chat = await asyncio.wait_for(bot.get_chat(chat_id), timeout=4.0)
        is_channel = chat.type == "channel"
        admins = await asyncio.wait_for(bot.get_chat_administrators(chat_id), timeout=4.0)
        for member in admins:
            if member.user.id == bot.id:
                if member.status == ChatMemberStatus.ADMINISTRATOR:
                    can_del = getattr(member, "can_delete_messages", False)
                    can_res = getattr(member, "can_restrict_members", False)
                    is_bot_admin = bool(can_del) if is_channel else bool(can_del and can_res)
                elif member.status == ChatMemberStatus.CREATOR:
                    is_bot_admin = True
            elif not member.user.is_bot:
                admin_ids.add(member.user.id)
                if member.user.username:
                    admin_usernames.add(member.user.username.lower())
            elif member.user.username:
                admin_usernames.add(member.user.username.lower())

        await GroupAdmin.sync_admins(chat_id, list(admin_ids))
        await Group.update_fields(
            chat_id,
            is_bot_admin=is_bot_admin,
            chat_type=chat.type,
            title=chat.title or "Guruh",
            username=chat.username,
        )
        invalidate_group_cache(chat_id)
    except Exception:
        if cached is not None:
            entry = CachedGroupAdmins(
                admin_ids=cached.admin_ids,
                admin_usernames=cached.admin_usernames,
                is_bot_admin=cached.is_bot_admin,
                expires_at=now + 15.0,
            )
        else:
            db_ids = await GroupAdmin.get_ids(chat_id)
            entry = CachedGroupAdmins(
                admin_ids=db_ids,
                admin_usernames=set(),
                is_bot_admin=False,
                expires_at=now + 15.0,
            )
        _admin_cache[chat_id] = entry
        return entry
    finally:
        _admin_refreshing.discard(chat_id)

    entry = CachedGroupAdmins(
        admin_ids=admin_ids,
        admin_usernames=admin_usernames,
        is_bot_admin=is_bot_admin,
        expires_at=now + ADMIN_CACHE_TTL,
    )
    _admin_cache[chat_id] = entry
    return entry


async def sync_group_admins(bot: Bot, chat_id: int, force: bool = False) -> CachedGroupAdmins:
    now = time.monotonic()
    cached = _admin_cache.get(chat_id)
    if not force and cached is not None:
        if cached.expires_at > now:
            return cached
        # Stale-while-revalidate: return cached admins in 0ms and refresh in background!
        if chat_id not in _admin_refreshing:
            _admin_refreshing.add(chat_id)
            spawn(_do_sync_group_admins(bot, chat_id))
        return cached

    _admin_refreshing.add(chat_id)
    return await _do_sync_group_admins(bot, chat_id)


async def is_chat_admin(bot: Bot, chat_id: int, user_id: int) -> bool:
    """True only for real Telegram administrators/creator of `chat_id`."""
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        return member.status in (
            ChatMemberStatus.ADMINISTRATOR,
            ChatMemberStatus.CREATOR,
        )
    except Exception:
        return False


async def can_manage_group(bot: Bot, chat_id: int, user_id: int) -> bool:
    """May change settings / punish in `chat_id`: real chat admins, the Owner,
    and bot sub-admins explicitly granted `manage_all_groups`."""
    if await has_admin_perm(user_id, "manage_all_groups"):
        return True
    return await is_chat_admin(bot, chat_id, user_id)


async def can_view_group(bot: Bot, chat_id: int, user_id: int) -> bool:
    """Read-only access: sub-admins with `view_all_groups` or anyone who can manage."""
    if await has_admin_perm(user_id, "view_all_groups"):
        return True
    return await can_manage_group(bot, chat_id, user_id)


APOSTROPHE_TRANS = str.maketrans({"‘": "'", "’": "'", "ʻ": "'", "ʼ": "'", "`": "'", "´": "'"})

_BASE_BAD_WORD_PATTERN = re.compile(
    r"(?<!\w)(?:"
    + "|".join(
        re.escape(w.translate(APOSTROPHE_TRANS).strip())
        for w in sorted(set(BASE_BAD_WORDS), key=len, reverse=True)
        if w.strip()
    )
    + r")(?!\w)",
    re.IGNORECASE | re.UNICODE,
)

_MILD_BAD_WORD_PATTERN = re.compile(
    r"(?<!\w)(?:"
    + "|".join(
        re.escape(w.translate(APOSTROPHE_TRANS).strip())
        for w in sorted(set(MILD_BAD_WORDS), key=len, reverse=True)
        if w.strip()
    )
    + r")(?!\w)",
    re.IGNORECASE | re.UNICODE,
)

# Ignore harmless English time/pronoun usages like "10 am", "9am", "I am"
_SAFE_AM_CONTEXT = re.compile(r"(?:\b\d{1,2}\s+am\b|\bi\s+am\b)", re.IGNORECASE)


_CYR_VOWELS_AND_SIGNS = frozenset("аеёиоуўэюяъь")
_CYR_TO_LAT_MAP: dict[str, str] = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "ғ": "g'",
    "д": "d",
    "ё": "yo",
    "ж": "j",
    "з": "z",
    "и": "i",
    "й": "y",
    "к": "k",
    "қ": "q",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ў": "o'",
    "ф": "f",
    "х": "x",
    "ҳ": "h",
    "ц": "ts",
    "ч": "ch",
    "ш": "sh",
    "щ": "sh",
    "ъ": "'",
    "ы": "i",
    "ь": "",
    "э": "e",
    "ю": "yu",
    "я": "ya",
}


def _norm_apostrophes(text: str) -> str:
    return text.translate(APOSTROPHE_TRANS)


def cyrillic_to_latin_uz(text: str) -> str:
    """Transliterates Uzbek/Russian Cyrillic (and mixed Cyrillic+Latin) into Uzbek Latin."""
    low = _norm_apostrophes(text).lower()
    out: list[str] = []
    for i, ch in enumerate(low):
        if ch == "е":
            prev = low[i - 1] if i > 0 else ""
            if not prev or not prev.isalpha() or prev in _CYR_VOWELS_AND_SIGNS:
                out.append("ye")
            else:
                out.append("e")
        elif ch in _CYR_TO_LAT_MAP:
            out.append(_CYR_TO_LAT_MAP[ch])
        else:
            out.append(ch)
    return "".join(out)


def _strip_safe_contexts(norm_text: str) -> str:
    return _SAFE_AM_CONTEXT.sub(" ", norm_text)


async def get_custom_word_pattern(chat_id: int) -> re.Pattern[str] | None:
    now = time.monotonic()
    cached = _word_regex_cache.get(chat_id)
    if cached and cached[1] > now:
        return cached[0]

    global_words = [w.word for w in await BadWord.get_list(None)]
    group_words = [w.word for w in await BadWord.get_list(chat_id)]
    all_words: set[str] = set()
    for w in global_words + group_words:
        if w and w.strip():
            nw = _norm_apostrophes(w).strip()
            all_words.add(nw)
            lw = cyrillic_to_latin_uz(nw).strip()
            if lw:
                all_words.add(lw)
    if not all_words:
        _word_regex_cache[chat_id] = (None, now + 120.0)
        return None

    escaped = [re.escape(w) for w in sorted(all_words, key=len, reverse=True)]
    pattern_str = r"(?<!\w)(?:" + "|".join(escaped) + r")(?!\w)"
    compiled = re.compile(pattern_str, re.IGNORECASE | re.UNICODE)
    _word_regex_cache[chat_id] = (compiled, now + 120.0)
    return compiled


def has_base_bad_word(text: str | None) -> bool:
    if not text:
        return False
    norm = _strip_safe_contexts(_norm_apostrophes(text))
    return bool(_BASE_BAD_WORD_PATTERN.search(norm))


def has_obfuscated_bad_word(text: str | None) -> bool:
    if not text:
        return False
    norm = _strip_safe_contexts(_norm_apostrophes(text))
    return bool(OBFUSCATED_SWEAR_PATTERN.search(norm))


def has_mild_bad_word(text: str | None) -> bool:
    if not text:
        return False
    return bool(_MILD_BAD_WORD_PATTERN.search(_norm_apostrophes(text)))


async def has_custom_word(text: str | None, chat_id: int) -> bool:
    if not text:
        return False
    pattern = await get_custom_word_pattern(chat_id)
    if pattern is None:
        return False
    norm = _strip_safe_contexts(_norm_apostrophes(text))
    if pattern.search(norm):
        return True
    lat = _strip_safe_contexts(cyrillic_to_latin_uz(norm))
    return bool(pattern.search(lat))


async def has_bad_word(text: str | None, chat_id: int) -> bool:
    if has_base_bad_word(text) or has_obfuscated_bad_word(text):
        return True
    return await has_custom_word(text, chat_id)


def has_vacancy_ad(text: str | None) -> bool:
    if not text:
        return False
    norm = _norm_apostrophes(text)
    if VACANCY_PATTERN.search(norm):
        return True
    return bool(VACANCY_PATTERN.search(cyrillic_to_latin_uz(norm)))


def has_sales_ad(text: str | None) -> bool:
    if not text:
        return False
    norm = _norm_apostrophes(text)
    if SALES_PATTERN.search(norm):
        return True
    return bool(SALES_PATTERN.search(cyrillic_to_latin_uz(norm)))


def extract_all_message_text(message: Message) -> str:
    """Extracts sender's text, caption, and media file names (excluding quoted text from other users)."""
    parts: list[str] = []
    if message.text:
        parts.append(message.text)
    if message.caption:
        parts.append(message.caption)
    for attr in ("video", "document", "animation", "audio"):
        media_obj = getattr(message, attr, None)
        if media_obj:
            fname = getattr(media_obj, "file_name", None)
            if fname:
                parts.append(fname.replace("_", " "))
            title = getattr(media_obj, "title", None)
            if title:
                parts.append(title)
    return "\n".join(parts).strip()


def message_has_visual_media(message: Message) -> bool:
    return bool(
        message.video
        or message.video_note
        or message.animation
        or message.photo
        or message.document
        or getattr(message, "story", None)
    )


def has_media_ad_tricks(
    message: Message,
    allowed_usernames: set[str] | None = None,
    group_ad_contact: str | None = None,
) -> bool:
    """
    Catches disguised video/media ads in 0ms:
    - Forwarded from external channel/group
    - External cross-chat reply (embedding channel video without forwarding)
    - Forwarded Telegram Story
    - Inline bot promo cards (via @PostBot etc.) or inline URL buttons
    - @channel / @shop / @contact promotional username inside a video/photo caption
    """
    if isinstance(message.forward_origin, (MessageOriginChannel, MessageOriginChat)):
        return True

    if getattr(message, "external_reply", None) is not None:
        return True

    if getattr(message, "story", None) is not None:
        return True

    if getattr(message, "via_bot", None) is not None:
        return True

    rm = getattr(message, "reply_markup", None)
    if rm and getattr(rm, "inline_keyboard", None):
        for row in rm.inline_keyboard:
            for btn in row:
                if getattr(btn, "url", None) or getattr(btn, "switch_inline_query", None) is not None:
                    return True

    # Plain text @mentions are allowed (calling group members),
    # EXCEPT when attached as a promotional caption on a video/photo/media post!
    if message_has_visual_media(message) and message.caption:
        allowed = {u.lower().lstrip("@") for u in (allowed_usernames or set())}
        if group_ad_contact:
            allowed.add(group_ad_contact.lower().lstrip("@"))
        for match in MENTION_PATTERN.finditer(message.caption):
            uname = match.group(1).lower()
            if uname not in allowed:
                return True

    return False


def has_link_or_ad(message: Message, allowed_usernames: set[str] | None = None) -> bool:
    if isinstance(message.forward_origin, (MessageOriginChannel, MessageOriginChat)):
        return True

    if getattr(message, "external_reply", None) is not None:
        return True

    for ent in (message.entities or []) + (message.caption_entities or []):
        if ent.type in (MessageEntityType.URL, MessageEntityType.TEXT_LINK):
            return True

    content = extract_all_message_text(message)
    if not content:
        return False

    if URL_PATTERN.search(content):
        return True

    # Calling/tagging users with @username in normal text chat is allowed
    return False


def has_18plus_content(message: Message) -> bool:
    parts: list[str] = []
    if message.text:
        parts.append(message.text)
    if message.caption:
        parts.append(message.caption)
    if message.video and message.video.file_name:
        parts.append(message.video.file_name)
    if message.document and message.document.file_name:
        parts.append(message.document.file_name)
    if message.animation and message.animation.file_name:
        parts.append(message.animation.file_name)
    if isinstance(message.forward_origin, MessageOriginChannel) and message.forward_origin.chat:
        if message.forward_origin.chat.title:
            parts.append(message.forward_origin.chat.title)
        if message.forward_origin.chat.username:
            parts.append(message.forward_origin.chat.username)

    combined = " ".join(parts)
    if not combined:
        return False
    return bool(ADULT_PATTERN.search(combined))


def format_duration_uz(minutes: int) -> str:
    if minutes < 60:
        return f"{minutes} daqiqa"
    if minutes < 1440:
        hours = minutes // 60
        return f"{hours} soat"
    days = minutes // 1440
    return f"{days} kun"


def format_user_footer(
    user_id: int, full_name: str | None = None, username: str | None = None
) -> str:
    """Returns '@username' if present, otherwise clickable user name mention."""
    if username:
        clean = username.lstrip("@")
        return f"👤 @{html.escape(clean)}"
    safe_name = html.escape(full_name or str(user_id))
    return f"👤 <a href='tg://user?id={user_id}'>{safe_name}</a>"


async def _delete_later(bot: Bot, chat_id: int, message_id: int, delay: float) -> None:
    await asyncio.sleep(delay)
    try:
        await bot.delete_message(chat_id, message_id)
    except Exception:
        pass


def schedule_delete(bot: Bot, chat_id: int, message_id: int, delay: float = 12.0) -> None:
    spawn(_delete_later(bot, chat_id, message_id, delay))


# ==================== ANTI-FLOOD SLIDING WINDOW TRACKER ====================

FLOOD_WINDOW_SECONDS = 6.0
FLOOD_NOTICE_COOLDOWN = 8.0

# (chat_id, user_id) -> deque of (timestamp, message_id)
_flood_buckets: dict[tuple[int, int], deque[tuple[float, int]]] = {}
# (chat_id, user_id) -> (last_media_group_id, timestamp)
_last_media_groups: dict[tuple[int, int], tuple[str, float]] = {}
# (chat_id, user_id) -> last flood alert timestamp
_flood_cooldowns: dict[tuple[int, int], float] = {}
_global_flood_cache: tuple[bool, float] | None = None


def invalidate_global_flood_cache() -> None:
    global _global_flood_cache
    _global_flood_cache = None
    _group_cache.clear()


async def is_global_anti_flood_enabled() -> bool:
    global _global_flood_cache
    now = time.monotonic()
    if _global_flood_cache is not None and _global_flood_cache[1] > now:
        return _global_flood_cache[0]
    val = await BotSetting.get_value("GLOBAL_ANTI_FLOOD")
    enabled = (val or "").strip() == "1"
    _global_flood_cache = (enabled, now + CACHE_TTL)
    return enabled


def check_flood(
    chat_id: int,
    user_id: int,
    message_id: int,
    media_group_id: str | None = None,
    limit: int = 5,
    window: float = FLOOD_WINDOW_SECONDS,
) -> tuple[bool, list[int], bool]:
    """
    Album-safe sliding window flood detector.
    Returns (is_flood, burst_message_ids_to_delete, should_notify_and_punish).
    """
    now = time.monotonic()
    key = (chat_id, user_id)

    # Deduplicate Telegram photo/video albums so a multi-photo album counts as 1 message
    if media_group_id:
        prev = _last_media_groups.get(key)
        if prev and prev[0] == media_group_id and (now - prev[1]) <= window:
            return False, [], False
        _last_media_groups[key] = (media_group_id, now)

    bucket = _flood_buckets.get(key)
    if bucket is None:
        bucket = deque()
        _flood_buckets[key] = bucket

    cutoff = now - window
    while bucket and bucket[0][0] < cutoff:
        bucket.popleft()

    bucket.append((now, message_id))

    if len(bucket) < max(3, limit):
        return False, [], False

    burst_ids = [mid for _, mid in bucket]
    bucket.clear()

    last_alert = _flood_cooldowns.get(key, 0.0)
    should_punish = (now - last_alert) >= FLOOD_NOTICE_COOLDOWN
    if should_punish:
        _flood_cooldowns[key] = now

    # Periodic lightweight cleanup to keep memory bounded
    if len(_flood_buckets) > 2000:
        stale = [k for k, dq in _flood_buckets.items() if not dq or (now - dq[-1][0]) > 30.0]
        for k in stale:
            _flood_buckets.pop(k, None)
            _last_media_groups.pop(k, None)
            _flood_cooldowns.pop(k, None)

    return True, burst_ids, should_punish
