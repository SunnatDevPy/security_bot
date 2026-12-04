import asyncio
import base64
from collections import OrderedDict
import hashlib
import html
import io
import json
import logging
import re
import time

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from google import genai
from google.genai import types

from bot.utils import owner_log
from bot.utils.filters import (
    cyrillic_to_latin_uz,
    get_owner_contact_html,
    invalidate_group_cache,
    spawn,
)
from config import conf
from db.models.model import BotSetting, Group, GroupAdmin, GroupDailyStat

logger = logging.getLogger(__name__)

AI_MODEL = "gemini-3.5-flash-lite"
AI_FALLBACK_MODELS: tuple[str, ...] = ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite")

# Pre-filter: only spend AI quota on messages that have commercial/job/ad/profanity hints
# OR structured multi-line/long posts (>= 90 chars). Casual banter never reaches the API.
AI_CANDIDATE_PATTERN = re.compile(
    r"(?:"
    # numbers only when they look like a price, phone or amount (not "soat 5 da")
    r"\+?998|\d{3,}|\d+\s*(?:\$|usd|ming|mln|so'?m|sum|сум|тыс)|"
    r"kerak|kere|kerek|kereg|\bkk\b|"
    r"(?<!\w)ish(?:ga|chi\w*|la\w*|siz|ni|i)?(?!\w)|"
    r"[xh]i?zmat|narx|(?<!\w)pul\w*|\$|(?<!\w)usd(?!\w)|(?<!\w)sot\w*|zakaz|buyurtma|"
    r"hamkor|p[ao]rtfoli|tajriba|reklama|(?<!\w)kanal\w*|(?<!\w)kurs\w*|o'rgat|orgat|loyiha|"
    r"smm|target|creator|brend|brand|biznes|magazin|ofis|m[ao]ntaj|syomka|somka|m[ao]bil[ao]graf|vid[ie]ograf|\bvd\b|rolik|"
    r"murojaat|lichka|\bls\b|\bdm\b|kimga|beraman|[qk]ber|[qk]ib\s+ber|olaman|[qk]i?laman|olamiz|[qk]i?lamiz|"
    r"работа|услуг|цена|продам|куплю|заказ|опыт|портфолио|сотруднич|требует|ваканс|"
    r"18\+|intim|seks|sex|porn|xxx"
    r")",
    re.IGNORECASE,
)

# Per-(key_id, model) 429 cooldown & per-model overload circuit breaker.
# Overload (503 / timeout) is a model-wide condition on Google's side, so another key on the
# same model rarely helps: we skip to the fallback model and pause the overloaded one with a
# growing backoff (8s, 16s, 32s, max 60s) that resets on the first successful call.
_slot_cooldown_until: dict[tuple[str, str], float] = {}
_model_503_until: dict[str, float] = {}
_model_fail_streak: dict[str, int] = {}
_rr_index: int = 0

_OVERLOAD_BASE_S = 8.0
_OVERLOAD_MAX_S = 60.0
_RETRY_IN_RE = re.compile(r"retry in (\d+(?:\.\d+)?)\s*s", re.IGNORECASE)


def _is_rate_limited(exc: BaseException) -> bool:
    msg = str(exc)
    return "429" in msg or "too_many_requests" in msg.lower() or "RESOURCE_EXHAUSTED" in msg


def _is_overloaded(exc: BaseException) -> bool:
    if isinstance(exc, TimeoutError):  # asyncio.wait_for timeout (asyncio.TimeoutError on 3.11+)
        return True
    msg = str(exc).lower()
    return any(s in msg for s in ("503", "service_unavailable", "high demand", "timed out", "deadline"))


def _rate_limit_cooldown(exc: BaseException) -> float:
    """Use Google's own 'retry in Ns' hint when present, else 25s."""
    m = _RETRY_IN_RE.search(str(exc))
    if not m:
        return 25.0
    return min(max(float(m.group(1)) + 1.0, 5.0), 120.0)


def _mark_overloaded(breaker: str) -> float:
    streak = _model_fail_streak.get(breaker, 0) + 1
    _model_fail_streak[breaker] = streak
    pause = min(_OVERLOAD_BASE_S * 2 ** (streak - 1), _OVERLOAD_MAX_S)
    _model_503_until[breaker] = time.monotonic() + pause
    return pause


def _mark_healthy(breaker: str) -> None:
    _model_fail_streak.pop(breaker, None)
    _model_503_until.pop(breaker, None)


def _classify_ai_failure(exc: BaseException, *, model: str, key_tag: str, slot: tuple[str, str], breaker: str) -> str:
    """Update cooldown state for a failed Gemini call and return 'rate_limited' | 'overloaded' | 'error'."""
    if _is_rate_limited(exc):
        cooldown = _rate_limit_cooldown(exc)
        _slot_cooldown_until[slot] = time.monotonic() + cooldown
        logger.warning("Gemini %s (key ...%s) hit 429, cooling this key down %.0fs", model, key_tag, cooldown)
        return "rate_limited"
    if _is_overloaded(exc):
        pause = _mark_overloaded(breaker)
        logger.warning(
            "Gemini %s overloaded (%s), pausing it %.0fs and trying fallback model",
            breaker,
            str(exc)[:120] or type(exc).__name__,
            pause,
        )
        return "overloaded"
    logger.warning("Gemini %s (key ...%s) call failed: %s", model, key_tag, str(exc)[:300])
    owner_log.alert(
        f"ai:error:{model}:{type(exc).__name__}",
        f"AI so'rovida xatolik: {model}",
        f"Kalit ...{key_tag}\n{type(exc).__name__}: {str(exc)[:500]}",
    )
    return "error"


def _alert_unchecked(kind: str, chat_id, req: int, rl: int, err: int, last_err: str) -> None:
    """Alert only when no model answered, i.e. the message was checked by regex alone."""
    owner_log.alert(
        f"ai:unchecked:{kind}",
        f"AI {kind} xabarni tekshira olmadi — faqat regex bilan tekshirildi",
        f"Guruh: {chat_id}\nSo'rovlar: {req}, limit (429): {rl}, xato/timeout: {err}\n"
        f"Oxirgi sabab: {last_err}",
    )


MODERATION_SCHEMA = {
    "type": "object",
    "properties": {
        "category": {
            "type": "string",
            "enum": ["clean", "vacancy", "sales", "bad_words", "18plus", "link"],
            "description": (
                "clean: normal chat/question/discussion; "
                "vacancy: job offer, hiring announcement, looking for employees, or job-seeking ad; "
                "sales: selling goods/services, commercial price offer, taking orders (zakaz/dostavka); "
                "bad_words: profanity, severe insult, obfuscated swear words; "
                "18plus: adult/erotic/NSFW solicitation; "
                "link: disguised promotion of external Telegram channel/bot/group."
            ),
        },
        "confidence": {
            "type": "number",
            "description": "Confidence from 0.0 to 1.0 that the message violates the category.",
        },
    },
    "required": ["category", "confidence"],
}

SYSTEM_PROMPT = (
    "Sen O'zbek va Rus tillaridagi Telegram guruhlar uchun aniq xavfsizlik moderatorisan. "
    "Oddiy suhbatlarga ASLO xato tegma!\n"
    "Xabarni kontekst bo'yicha tahlil qil:\n"
    "- Oddiy suhbat, salomlashish, guruh mavzusidagi dastur/kamera/texnika haqida savol-javob, birovni @username bilan chaqirish, yordam/maslahat so'rash "
    "(masalan: 'bugun ishim ko'p edi', '@ali keling qarang', 'video profilda bor', 'lichkaga yozing tushuntirib beraman', "
    "'premiere yoki capcut tekinga bormi?', 'qaysi telefon yaxshi oladi?', 'qancha narxda oldingiz?') -> category='clean'.\n"
    "- Har qanday ish e'loni, mutaxassis qidirish/yollash (hatto qisqa bo'lsa ham: 'mobilograf kerak', 'syomka qiladigan bola bormi', 'montajchi qidiryapman', oylik, grafik, rezyume) yoki ish qidiruv / o'z xizmatlarini taklif qilish -> category='vacancy'.\n"
    "- Ochiq tijoriy mahsulot/xizmat sotish reklama posti (narxi ko'rsatilib sotuvga qo'yilgan, 'kimga iphone kk', zakaz/dostavka xizmati) -> category='sales'.\n"
    "- Aniq haqorat, uyatsiz so'kinish (bo'g'imlarga bo'lib/buzib yozilgan bo'lsa ham) -> category='bad_words'.\n"
    "- Haqiqiy 18+, pornografik yoki intim xizmat takliflari -> category='18plus'.\n"
    "- Boshqa Telegram kanal/bot/guruhni reklama qilib obuna bo'lishga chaqirish -> category='link'."
)

_api_keys_cache: tuple[list[str], float] | None = None
_client_cache: dict[str, genai.Client] = {}
_decision_lru: OrderedDict[str, tuple[str, float]] = OrderedDict()
MAX_LRU_SIZE = 500


def parse_api_keys(raw: str | None) -> list[str]:
    if not raw:
        return []
    seen: set[str] = set()
    keys: list[str] = []
    for part in re.split(r"[,\n;\s]+", raw):
        k = part.strip()
        if len(k) >= 15 and k not in seen:
            seen.add(k)
            keys.append(k)
    return keys


def invalidate_ai_key_cache() -> None:
    global _api_keys_cache
    _api_keys_cache = None
    _client_cache.clear()
    _slot_cooldown_until.clear()


async def get_active_gemini_keys() -> list[str]:
    global _api_keys_cache
    now = time.monotonic()
    if _api_keys_cache is not None and _api_keys_cache[1] > now:
        return _api_keys_cache[0]

    db_val = await BotSetting.get_value("GEMINI_API_KEY")
    raw = db_val if (db_val is not None and db_val.strip()) else (conf.bot.GEMINI_API_KEY or "")
    keys = parse_api_keys(raw)
    _api_keys_cache = (keys, now + 60.0)
    return keys


async def get_active_gemini_key() -> str:
    keys = await get_active_gemini_keys()
    return keys[0] if keys else ""


def _get_client(api_key: str) -> genai.Client:
    client = _client_cache.get(api_key)
    if client is None:
        client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                timeout=25000,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
        _client_cache[api_key] = client
    return client


async def _notify_quota_exhausted(bot: Bot, group: Group) -> None:
    safe_title = html.escape(group.title or "Guruh")
    limit_val = group.ai_quota_limit or 0

    if conf.bot.OWNER_ID:
        kb = InlineKeyboardBuilder()
        kb.row(
            InlineKeyboardButton(
                text="➕ Yana +10,000 qo'shish",
                callback_data=f"grp:sa_pkg_add:{group.chat_id}:10000",
            ),
            InlineKeyboardButton(
                text="⚙️ Guruh sozlamalari",
                callback_data=f"grp:open:{group.chat_id}",
            ),
        )
        owner_msg = (
            "📦 <b>AI Paket Limiti yakunlandi!</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"👥 <b>Guruh:</b> {safe_title} (<code>{group.chat_id}</code>)\n"
            f"📊 <b>Sarflandi:</b> <b>{limit_val:,} / {limit_val:,}</b> ta AI so'rov\n"
            "🔒 Ushbu guruhda AI avtomatik to'xtatildi (tezkor filtrlar ishlashda davom etmoqda)."
        )
        try:
            await bot.send_message(
                chat_id=conf.bot.OWNER_ID,
                text=owner_msg,
                reply_markup=kb.as_markup(),
                parse_mode="HTML",
            )
        except Exception:
            pass

    contact = await get_owner_contact_html(bot)
    client_msg = (
        f"📦 <b>«{safe_title}» guruhingiz uchun {limit_val:,} ta AI so'rov paketi yakunlandi!</b>\n\n"
        "🤖 Gemini AI tahlil vaqtincha to'xtatildi (oddiy tezkor filtrlar ishlashda davom etmoqda).\n"
        f"🔄 Yangi paket ulash uchun bot admini bilan bog'laning: <b>{contact}</b>"
    )
    targets: set[int] = set()
    if group.added_by:
        targets.add(group.added_by)
    targets |= await GroupAdmin.get_ids(group.chat_id)
    skip_ids = set(conf.bot.ADMINS)
    if conf.bot.OWNER_ID:
        skip_ids.add(conf.bot.OWNER_ID)
    targets -= skip_ids

    for uid in targets:
        if uid <= 0 or uid == 1087968824:
            continue
        try:
            await bot.send_message(chat_id=uid, text=client_msg, parse_mode="HTML")
        except Exception:
            pass


async def classify_with_ai(
    text: str, group: Group, bot: Bot | None = None
) -> str | None:
    """
    Returns violation category ('vacancy', 'sales', 'bad_words', '18plus', 'link')
    if Gemini detects a violation that is enabled on `group`, otherwise None.
    """
    if not getattr(group, "ai_allowed", False) or not group.ai_enabled:
        return None
    q_limit = getattr(group, "ai_quota_limit", None)
    q_used = getattr(group, "ai_quota_used", 0) or 0
    if q_limit is not None and q_used >= q_limit:
        return None

    cleaned = text.strip()
    # Skip tiny everyday messages to save latency & quota
    if len(cleaned) < 8 or " " not in cleaned:
        return None

    # Smart pre-filter: skip short ordinary chat with no commercial/job/ad hints
    # so high-volume groups don't exhaust Free Tier RPM on casual banter!
    is_structured = len(cleaned) >= 90 or cleaned.count("\n") >= 2
    if (
        not is_structured
        and not AI_CANDIDATE_PATTERN.search(cleaned)
        and not AI_CANDIDATE_PATTERN.search(cyrillic_to_latin_uz(cleaned))
    ):
        return None

    # Only run AI if at least one AI-assisted filter is active
    if not (
        group.anti_vacancy
        or group.anti_sales
        or group.anti_bad_words
        or group.anti_18plus
        or group.anti_link
    ):
        return None

    api_keys = await get_active_gemini_keys()
    if not api_keys:
        return None

    chat_id = getattr(group, "chat_id", None)
    digest = hashlib.sha256(cleaned.lower().encode("utf-8")).hexdigest()[:24]
    cached = _decision_lru.get(digest)
    from_cache = False
    req_inc = 0
    rl_inc = 0
    err_inc = 0

    if cached is not None:
        _decision_lru.move_to_end(digest)
        cat, conf_score = cached
        from_cache = True
    else:
        global _rr_index
        start_idx = _rr_index % len(api_keys)
        _rr_index += 1
        rotated_keys = api_keys[start_idx:] + api_keys[:start_idx]

        cat, conf_score = "clean", 0.0
        now = time.monotonic()
        called = False
        last_err = "barcha modellar vaqtincha to'xtatilgan (oldingi xatolardan keyin)"

        for model_name in AI_FALLBACK_MODELS:
            if _model_503_until.get(model_name, 0.0) > now:
                continue
            for api_key in rotated_keys:
                key_tag = api_key[-6:]
                slot = (key_tag, model_name)
                if _slot_cooldown_until.get(slot, 0.0) > now:
                    continue
                client = _get_client(api_key)
                req_inc += 1
                try:
                    interaction = await asyncio.wait_for(
                        client.aio.interactions.create(
                            model=model_name,
                            input=cleaned[:1500],
                            system_instruction=SYSTEM_PROMPT,
                            generation_config={"thinking_level": "minimal"},
                            response_format={
                                "type": "text",
                                "mime_type": "application/json",
                                "schema": MODERATION_SCHEMA,
                            },
                            store=False,
                            timeout=4.5,
                        ),
                        timeout=5.0,
                    )
                    raw = (interaction.output_text or "").strip()
                    if not raw:
                        err_inc += 1
                        continue
                    parsed = json.loads(raw)
                    cat = str(parsed.get("category", "clean"))
                    conf_score = float(parsed.get("confidence", 0.0))
                    called = True
                    _mark_healthy(model_name)
                    break
                except Exception as exc:
                    last_err = f"{model_name}: {str(exc)[:160] or type(exc).__name__}"
                    kind = _classify_ai_failure(
                        exc, model=model_name, key_tag=key_tag, slot=slot, breaker=model_name
                    )
                    if kind == "rate_limited":
                        rl_inc += 1
                        continue
                    err_inc += 1
                    if kind == "overloaded":
                        break  # same model on another key would most likely fail too
                    continue
            if called:
                break

        if not called:
            _alert_unchecked("matn", chat_id, req_inc, rl_inc, err_inc, last_err)
            if chat_id and (req_inc or rl_inc or err_inc):
                await GroupDailyStat.record(
                    chat_id, ai_requests=req_inc, ai_429=rl_inc, ai_errors=err_inc
                )
            return None

        _decision_lru[digest] = (cat, conf_score)
        if len(_decision_lru) > MAX_LRU_SIZE:
            _decision_lru.popitem(last=False)

    enabled_map = {
        "vacancy": group.anti_vacancy,
        "sales": group.anti_sales,
        "bad_words": group.anti_bad_words,
        "18plus": group.anti_18plus,
        "link": group.anti_link,
    }
    violated = (cat != "clean" and conf_score >= 0.86 and enabled_map.get(cat, False))

    if chat_id:
        await GroupDailyStat.record(
            chat_id,
            ai_requests=req_inc,
            ai_cached=1 if from_cache else 0,
            ai_caught=1 if violated else 0,
            ai_429=rl_inc,
            ai_errors=err_inc,
        )
        if not from_cache and q_limit is not None:
            just_exhausted, updated_grp = await Group.consume_ai_quota(chat_id, 1)
            if updated_grp is not None:
                group.ai_quota_used = updated_grp.ai_quota_used
                group.ai_allowed = updated_grp.ai_allowed
            if just_exhausted:
                invalidate_group_cache(chat_id)
                if bot is not None and updated_grp is not None:
                    spawn(_notify_quota_exhausted(bot, updated_grp))

    return cat if violated else None


MEDIA_SYSTEM_PROMPT = (
    "Sen O'zbek va Rus tillaridagi Telegram guruhlar uchun video va rasm moderatorisan.\n"
    "MUHIM: Guruh a'zolari o'zlari olgan oddiy ijodiy videolarni (tabiat, mashina, tadbir syomkasi, montaj namunasi — ichida reklama kontakti/narxi yo'q bo'lsa), "
    "dastur skrinshotlarini yoki oddiy suratlarni tashlasa -> ASLO tegma, category='clean' qaytar!\n"
    "Faqat ANIQ REKLAMA yoki TAQIQLANGAN kontentni ushla:\n"
    "- Video/rasm ichida yozilgan yoki ovozda aytilgan ish e'loni, xodim qidirish ('mobilograf kerak', 'vakansiya', oylik), yoki tijoriy xizmat/kurs/portfolio reklamasi (+998 raqam, murojaat uchun) -> category='vacancy'.\n"
    "- Video/rasm ichida mahsulot, texnika, telefon, akkaunt sotish e'loni (narxi, chegirma, zakaz/dostavka, +998 raqam) -> category='sales'.\n"
    "- Video/rasm ustida boshqa Telegram kanal/bot/do'kon (@kanal, t.me/..., 1xbet/melbet/kazino logotipi) reklamasi -> category='link'.\n"
    "- 18+, pornografik yoki ochiq erotik tasvir/video -> category='18plus'."
)

# (chat_id, media_group_id) -> monotonic expiry so multi-item clean albums only call AI once
_clean_album_seen: dict[tuple[int, str], float] = {}


async def _extract_media_part(
    message: Message, bot: Bot
) -> tuple[str, dict[str, str]] | None:
    """
    Returns (cache_key, interaction_content_dict) for video/animation/photo, or None.
    Uses inline MP4 for short promo videos (<= 6 MB & <= 45s) so Gemini hears audio + sees frames;
    falls back to lightweight JPEG thumbnail for large videos or medium photo size for images.
    """
    file_id: str | None = None
    unique_id: str | None = None
    part_type = "image"
    mime = "image/jpeg"

    vid = message.video or message.animation or message.video_note
    if vid is not None:
        unique_id = vid.file_unique_id
        fsize = getattr(vid, "file_size", 0) or 0
        dur = getattr(vid, "duration", 0) or 0
        if 0 < fsize <= 6 * 1024 * 1024 and dur <= 45:
            file_id = vid.file_id
            part_type = "video"
            mime = getattr(vid, "mime_type", None) or "video/mp4"
            if mime not in ("video/mp4", "video/mpeg", "video/quicktime", "video/webm"):
                mime = "video/mp4"
        else:
            thumb = getattr(vid, "thumbnail", None)
            if thumb is not None:
                file_id = thumb.file_id
                part_type = "image"
                mime = "image/jpeg"
    elif message.photo:
        chosen = message.photo[-2] if len(message.photo) >= 2 else message.photo[-1]
        unique_id = chosen.file_unique_id
        if (chosen.file_size or 0) <= 5 * 1024 * 1024:
            file_id = chosen.file_id
            part_type = "image"
            mime = "image/jpeg"

    if not file_id or not unique_id:
        return None

    buf = io.BytesIO()
    try:
        await asyncio.wait_for(bot.download(file_id, destination=buf), timeout=10.0)
    except Exception:
        return None

    raw_bytes = buf.getvalue()
    if not raw_bytes:
        return None

    b64 = base64.b64encode(raw_bytes).decode("utf-8")
    return (
        f"media:{unique_id}",
        {"type": part_type, "data": b64, "mime_type": mime},
    )


# (chat_id, media_group_id) -> in-flight AI verdict shared by every item of one album,
# so a 10-photo album costs ONE Gemini request instead of ten parallel ones.
_album_inflight: dict[tuple[int, str], asyncio.Future] = {}


async def classify_media_with_ai(
    message: Message, group: Group, bot: Bot
) -> str | None:
    """Multimodal Gemini check; album siblings share the first item's verdict."""
    chat_id = getattr(group, "chat_id", None)
    if not (message.media_group_id and chat_id):
        return await _classify_media_with_ai(message, group, bot)

    key = (chat_id, message.media_group_id)
    existing = _album_inflight.get(key)
    if existing is not None:
        try:
            return await asyncio.shield(existing)
        except Exception:
            # First item's check was cancelled/failed: check this item on its own.
            return await _classify_media_with_ai(message, group, bot)

    fut: asyncio.Future = asyncio.get_running_loop().create_future()
    _album_inflight[key] = fut
    try:
        result = await _classify_media_with_ai(message, group, bot)
        fut.set_result(result)
        return result
    except BaseException as exc:
        if not fut.done():
            # Let siblings run their own check if this one was cancelled or failed.
            fut.set_exception(exc if isinstance(exc, Exception) else RuntimeError("cancelled"))
            fut.exception()  # mark retrieved
        raise
    finally:
        loop = asyncio.get_running_loop()
        loop.call_later(30.0, _album_inflight.pop, key, None)


async def _classify_media_with_ai(
    message: Message, group: Group, bot: Bot
) -> str | None:
    """Multimodal Gemini check for captionless or disguised video/banner ads."""
    if (
        not getattr(group, "ai_allowed", False)
        or not group.ai_enabled
        or not getattr(group, "anti_video_ad", True)
    ):
        return None

    q_limit = getattr(group, "ai_quota_limit", None)
    q_used = getattr(group, "ai_quota_used", 0) or 0
    if q_limit is not None and q_used >= q_limit:
        return None

    if not (
        group.anti_vacancy
        or group.anti_sales
        or group.anti_link
        or group.anti_18plus
    ):
        return None

    if not (message.video or message.video_note or message.animation or message.photo):
        return None

    chat_id = getattr(group, "chat_id", None)
    now = time.monotonic()

    # Skip secondary items of an already-verified clean album
    if message.media_group_id and chat_id:
        alb_key = (chat_id, message.media_group_id)
        if _clean_album_seen.get(alb_key, 0.0) > now:
            return None

    api_keys = await get_active_gemini_keys()
    if not api_keys:
        return None

    # Fast cache check by file_unique_id before downloading bytes!
    vid = message.video or message.animation or message.video_note
    pre_uid = (
        vid.file_unique_id
        if vid is not None
        else (
            (message.photo[-2] if len(message.photo) >= 2 else message.photo[-1]).file_unique_id
            if message.photo
            else None
        )
    )
    cache_key = f"media:{pre_uid}" if pre_uid else ""
    cached = _decision_lru.get(cache_key) if cache_key else None

    from_cache = False
    req_inc = 0
    rl_inc = 0
    err_inc = 0

    if cached is not None:
        _decision_lru.move_to_end(cache_key)
        cat, conf_score = cached
        from_cache = True
    else:
        extracted = await _extract_media_part(message, bot)
        if extracted is None:
            return None
        cache_key, media_part = extracted

        global _rr_index
        start_idx = _rr_index % len(api_keys)
        _rr_index += 1
        rotated_keys = api_keys[start_idx:] + api_keys[:start_idx]

        caption_hint = (message.caption or "").strip()[:400]
        prompt_txt = (
            f"Ushbu media xabarni tekshir. Izoh matni: {caption_hint}"
            if caption_hint
            else "Ushbu video/rasm ichida reklama, vakansiya, sotuv, kanal targ'iboti yoki 18+ bormi?"
        )

        cat, conf_score = "clean", 0.0
        called = False
        last_err = "barcha modellar vaqtincha to'xtatilgan (oldingi xatolardan keyin)"

        for model_name in AI_FALLBACK_MODELS:
            breaker = f"{model_name}:media"
            if _model_503_until.get(breaker, 0.0) > now:
                continue
            for api_key in rotated_keys:
                key_tag = api_key[-6:]
                slot = (key_tag, model_name)
                if _slot_cooldown_until.get(slot, 0.0) > now:
                    continue
                client = _get_client(api_key)
                req_inc += 1
                try:
                    interaction = await asyncio.wait_for(
                        client.aio.interactions.create(
                            model=model_name,
                            input=[
                                {"type": "text", "text": prompt_txt},
                                media_part,
                            ],
                            system_instruction=MEDIA_SYSTEM_PROMPT,
                            generation_config={"thinking_level": "minimal"},
                            response_format={
                                "type": "text",
                                "mime_type": "application/json",
                                "schema": MODERATION_SCHEMA,
                            },
                            store=False,
                            timeout=18.0,
                        ),
                        timeout=20.0,
                    )
                    raw = (interaction.output_text or "").strip()
                    if not raw:
                        err_inc += 1
                        continue
                    parsed = json.loads(raw)
                    cat = str(parsed.get("category", "clean"))
                    conf_score = float(parsed.get("confidence", 0.0))
                    called = True
                    _mark_healthy(breaker)
                    break
                except Exception as exc:
                    last_err = f"{model_name}: {str(exc)[:160] or type(exc).__name__}"
                    kind = _classify_ai_failure(
                        exc, model=model_name, key_tag=key_tag, slot=slot, breaker=breaker
                    )
                    if kind == "rate_limited":
                        rl_inc += 1
                        continue
                    err_inc += 1
                    if kind == "overloaded":
                        break
                    continue
            if called:
                break

        if not called:
            _alert_unchecked("media", chat_id, req_inc, rl_inc, err_inc, last_err)
            if chat_id and (req_inc or rl_inc or err_inc):
                await GroupDailyStat.record(
                    chat_id, ai_requests=req_inc, ai_429=rl_inc, ai_errors=err_inc
                )
            return None

        _decision_lru[cache_key] = (cat, conf_score)
        if len(_decision_lru) > MAX_LRU_SIZE:
            _decision_lru.popitem(last=False)

    enabled_map = {
        "vacancy": group.anti_vacancy,
        "sales": group.anti_sales,
        "bad_words": group.anti_bad_words,
        "18plus": group.anti_18plus,
        "link": group.anti_link,
    }
    violated = cat != "clean" and conf_score >= 0.86 and enabled_map.get(cat, False)

    if not violated and message.media_group_id and chat_id:
        _clean_album_seen[(chat_id, message.media_group_id)] = time.monotonic() + 30.0
        if len(_clean_album_seen) > 500:
            _clean_album_seen.clear()

    if chat_id:
        await GroupDailyStat.record(
            chat_id,
            ai_requests=req_inc,
            ai_cached=1 if from_cache else 0,
            ai_caught=1 if violated else 0,
            ai_429=rl_inc,
            ai_errors=err_inc,
        )
        if not from_cache and q_limit is not None:
            just_exhausted, updated_grp = await Group.consume_ai_quota(chat_id, 1)
            if updated_grp is not None:
                group.ai_quota_used = updated_grp.ai_quota_used
                group.ai_allowed = updated_grp.ai_allowed
            if just_exhausted and updated_grp is not None:
                invalidate_group_cache(chat_id)
                spawn(_notify_quota_exhausted(bot, updated_grp))

    return cat if violated else None
