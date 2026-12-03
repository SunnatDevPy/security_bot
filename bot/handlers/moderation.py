import asyncio
from datetime import datetime, timedelta, timezone
import html
import logging
import time

from aiogram import Bot, F, Router
from aiogram.types import ChatPermissions, Message

from bot.utils import owner_log
from bot.utils.ai_moderator import classify_media_with_ai, classify_with_ai
from bot.utils.filters import (
    check_flood,
    extract_all_message_text,
    format_duration_uz,
    format_user_footer,
    get_cached_group,
    has_18plus_content,
    has_base_bad_word,
    has_custom_word,
    has_link_or_ad,
    has_media_ad_tricks,
    has_mild_bad_word,
    has_obfuscated_bad_word,
    has_sales_ad,
    has_vacancy_ad,
    is_global_anti_flood_enabled,
    is_owner,
    schedule_delete,
    spawn,
    sync_group_admins,
)
from db.models.model import Group, GroupDailyStat, GroupWarning, User

logger = logging.getLogger(__name__)

router = Router(name="moderation")

SHORT_REASONS = {
    "18plus": "🔞 18+ Kontent",
    "link": "🔗 Reklama/Link",
    "bad_words": "🤬 So'kinish",
    "custom_word": "🚫 Taqiqlangan so'z",
    "vacancy": "💼 Vakansiya",
    "sales": "🛒 Sotuv/Buyurtma",
    "sticker": "🎭 Stiker",
    "flood": "🌊 Flood / Spam",
}

REASON_TEXTS = {
    "18plus": "🔞 Nomaqbul (18+) kontent tashlash taqiqlangan!",
    "link": "🔗 Guruhda reklama va havola tarqatish taqiqlangan!",
    "bad_words": "🤬 Haqoratli va yomon so'zlar yozish mumkin emas!",
    "custom_word": "🚫 Guruhda taqiqlangan qo'shimcha so'z ishlatish mumkin emas!",
    "vacancy": "💼 Guruhda vakansiya va ish e'lonlarini joylash taqiqlangan!",
    "sales": "🛒 Guruhda oldi-sotdi va buyurtma reklamasi taqiqlangan!",
    "sticker": "🎭 Guruhda stiker yuborish cheklangan!",
    "flood": "🌊 Ketma-ket ko'p xabar (Flood/Spam) yuborish taqiqlangan!",
}

AD_CATEGORIES = {"link", "vacancy", "sales"}


def _ad_contact_note(group: Group, cat: str) -> str:
    ad_contact = getattr(group, "ad_contact", None)
    if cat in AD_CATEGORIES and ad_contact:
        return f"\n\n📢 E'lon berish uchun shu userga yozing: {html.escape(ad_contact)}"
    return ""


async def _notify_violator(
    bot: Bot,
    group: Group,
    chat_title: str,
    user_id: int,
    dm_body: str,
    group_body: str,
    group_delete_delay: float = 45.0,
    allow_group_fallback: bool = True,
) -> bool:
    """
    Sends violation/punishment notice privately to `user_id` when `group.dm_warnings`
    is enabled; falls back to an auto-deleting message in the group if allowed and
    the user has never started the bot.
    """
    if getattr(group, "dm_warnings", True):
        safe_title = html.escape(chat_title or "Guruh")
        try:
            await bot.send_message(
                chat_id=user_id,
                text=f"📌 <b>Guruh:</b> {safe_title}\n\n{dm_body}",
                parse_mode="HTML",
            )
            return True
        except Exception:
            pass

    if not allow_group_fallback:
        return False

    try:
        notice = await bot.send_message(
            chat_id=group.chat_id,
            text=group_body,
            parse_mode="HTML",
        )
        schedule_delete(bot, group.chat_id, notice.message_id, delay=group_delete_delay)
    except Exception:
        pass
    return False


async def _apply_mute_or_ban_strike(
    bot: Bot,
    group: Group,
    chat_id: int,
    chat_title: str,
    user_id: int,
    full_name: str,
    username: str | None,
    cat: str,
    deleted_count: int,
    reason_text: str,
    short_reason: str,
    warns: int | None = None,
) -> None:
    """Escalates to 1st/2nd Mute and 3rd-strike Ban (unless `mute_only`), notifying the user privately first."""
    can_ban = getattr(group, "punish_mode", "mute_ban") == "mute_ban" and group.ban_after_mutes
    until = datetime.now(timezone.utc) + timedelta(minutes=group.mute_minutes)
    strike = await GroupWarning.register_mute_strike(
        chat_id,
        user_id,
        muted_until=until,
        full_name=full_name,
        username=username,
        reason=short_reason,
    )
    footer = format_user_footer(user_id, full_name, username)
    ad_note = _ad_contact_note(group, cat)

    banned_ok = False
    if strike >= 3 and can_ban:
        try:
            await bot.ban_chat_member(chat_id=chat_id, user_id=user_id)
            banned_ok = True
        except Exception:
            logger.warning("Ban failed chat=%s user=%s, falling back to mute", chat_id, user_id)

    if banned_ok:
        # Only mark as banned once Telegram actually confirmed the ban.
        await GroupWarning.mark_banned(
            chat_id,
            user_id,
            full_name=full_name,
            username=username,
            reason=f"3-marta limit ({short_reason})",
        )
        spawn(Group.record_event(chat_id, deleted=deleted_count, banned=1, category=cat))
        await _notify_violator(
            bot,
            group,
            chat_title,
            user_id,
            dm_body=(
                f"{reason_text}\n"
                "🚫 Avval <b>2 marta Mute</b> qilinganingizga qaramay yana qoida buzganingiz "
                f"uchun guruhdan chiqarib yuborildingiz.{ad_note}\n\n{footer}"
            ),
            group_body=(
                f"{reason_text}\n"
                "🚫 Avval <b>2 marta Mute</b> qilinganiga qaramay yana qoida buzgani "
                f"sababli guruhdan butunlay chiqarib yuborildi!{ad_note}\n\n{footer}"
            ),
            group_delete_delay=90.0,
        )
        return

    muted_ok = False
    try:
        await bot.restrict_chat_member(
            chat_id=chat_id,
            user_id=user_id,
            permissions=ChatPermissions(can_send_messages=False),
            until_date=until,
        )
        muted_ok = True
    except Exception:
        pass

    spawn(
        Group.record_event(
            chat_id, deleted=deleted_count, muted=1 if muted_ok else 0, category=cat
        )
    )
    strike_note = (
        f"\nMute bosqichi: <b>{strike}/2</b> "
        + (
            "<i>(keyingi 3-safarda guruhdan chiqariladi!)</i>"
            if strike == 2
            else "<i>(3-safarda guruhdan chiqariladi)</i>"
        )
        if can_ban
        else ""
    )
    warn_prefix = (
        f"<b>{warns}/{group.warn_limit}</b> ogohlantirish olganingiz sababli "
        if warns is not None
        else ""
    )
    group_warn_prefix = (
        f"<b>{warns}/{group.warn_limit}</b> ogohlantirish olgani sababli "
        if warns is not None
        else ""
    )
    dur = format_duration_uz(group.mute_minutes)
    await _notify_violator(
        bot,
        group,
        chat_title,
        user_id,
        dm_body=(
            f"{reason_text}\n"
            f"🔇 Siz {warn_prefix}<b>{dur}</b> muddatga yozishdan cheklandingiz."
            f"{strike_note}{ad_note}\n\n{footer}"
        ),
        group_body=(
            f"{reason_text}\n"
            f"🔇 {group_warn_prefix}<b>{dur}</b> muddatga yozishdan cheklandi."
            f"{strike_note}{ad_note}\n\n{footer}"
        ),
        group_delete_delay=60.0,
    )


# Tracks violating (chat_id, media_group_id) -> (category, expires_at) so sibling items
# of a multi-video/photo ad album are silently deleted too without duplicate warnings.
_violating_albums: dict[tuple[int, str], tuple[str, float]] = {}

ANON_ADMIN_BOT_ID = 1087968824
ADMIN_ALLOWED_AI_CATS = frozenset({"bad_words", "18plus"})


async def _detect_regex(
    message: Message,
    group: Group,
    admin_usernames: set[str],
    admin_only_profanity: bool = False,
) -> str | None:
    """Layer 1: instant (<1 ms) rule, media-trick & phrase checks. No network calls."""
    text_body = extract_all_message_text(message)

    if group.anti_18plus and has_18plus_content(message):
        return "18plus"
    if not admin_only_profanity and group.anti_link and has_link_or_ad(message, admin_usernames):
        return "link"
    if (
        not admin_only_profanity
        and getattr(group, "anti_video_ad", True)
        and has_media_ad_tricks(message, admin_usernames, getattr(group, "ad_contact", None))
    ):
        return "link"
    if group.anti_custom_words and await has_custom_word(text_body, group.chat_id):
        return "custom_word"
    if group.anti_bad_words and has_base_bad_word(text_body):
        return "bad_words"
    if getattr(group, "anti_obfuscated", True) and has_obfuscated_bad_word(text_body):
        return "bad_words"
    if getattr(group, "anti_mild_words", False) and has_mild_bad_word(text_body):
        return "bad_words"
    if not admin_only_profanity and group.anti_vacancy and has_vacancy_ad(text_body):
        return "vacancy"
    if not admin_only_profanity and group.anti_sales and has_sales_ad(text_body):
        return "sales"
    if not admin_only_profanity and group.anti_sticker and message.sticker is not None:
        return "sticker"
    return None


async def _detect_ai(message: Message, group: Group, bot: Bot) -> str | None:
    """
    Layer 2: Gemini text and media checks run IN PARALLEL. The first one that
    reports a violation wins and the other request is cancelled right away.
    """
    if not (group.ai_enabled and getattr(group, "ai_allowed", False)):
        return None

    coros = []
    text_body = extract_all_message_text(message)
    if text_body:
        coros.append(classify_with_ai(text_body, group, bot=bot))
    if getattr(group, "anti_video_ad", True) and (
        message.video or message.video_note or message.animation or message.photo
    ):
        coros.append(classify_media_with_ai(message, group, bot))
    if not coros:
        return None

    tasks = [asyncio.create_task(c) for c in coros]
    try:
        pending = set(tasks)
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                if t.cancelled() or t.exception() is not None:
                    if not t.cancelled():
                        logger.warning("AI check failed: %r", t.exception())
                    continue
                cat = t.result()
                if cat:
                    return cat
        return None
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()


async def _detect_violation(
    message: Message,
    group: Group,
    admin_usernames: set[str],
    admin_only_profanity: bool = False,
    bot: Bot | None = None,
) -> tuple[str | None, bool]:
    """Returns (violation_category, caught_by_regex). Regex first, then parallel AI."""
    cat = await _detect_regex(message, group, admin_usernames, admin_only_profanity)
    if cat:
        return cat, True
    # Admin posts skip AI entirely: regex already covers profanity / 18+ for them,
    # and AI quota is not wasted on messages whose ads are allowed anyway.
    if admin_only_profanity or bot is None:
        return None, False
    return await _detect_ai(message, group, bot), False


@router.message(
    F.chat.type.in_({"group", "supergroup"}),
    F.new_chat_members
    | F.left_chat_member
    | F.new_chat_title
    | F.new_chat_photo
    | F.delete_chat_photo,
)
async def clean_service_messages(message: Message):
    group = await get_cached_group(
        message.chat.id,
        message.chat.title or "Guruh",
        message.chat.type,
        message.chat.username,
    )
    if not group.is_active or getattr(group, "is_ignored", False) or not group.clean_service_msg:
        return
    try:
        await message.delete()
    except Exception:
        pass


@router.channel_post()
@router.edited_channel_post()
async def moderate_channel_post(message: Message, bot: Bot):
    """Channel moderation: ONLY deletes violating posts if enabled, NEVER kicks/bans subscribers."""
    chat = message.chat
    is_edit = message.edit_date is not None
    group = await get_cached_group(chat.id, chat.title or "Kanal", "channel", chat.username)
    if not group.is_active or getattr(group, "is_ignored", False):
        return

    admins_info = await sync_group_admins(bot, chat.id)
    cat, is_regex = await _detect_violation(message, group, admins_info.admin_usernames, bot=bot)
    if not cat:
        if not is_edit:
            spawn(GroupDailyStat.record(chat.id, messages=1))
        return

    try:
        await message.delete()
    except Exception:
        return
    owner_log.report_deletion(
        message, group, cat, source="regex" if is_regex else "AI", is_edit=is_edit
    )
    spawn(
        GroupDailyStat.record(
            chat.id, messages=0 if is_edit else 1, regex_caught=1 if is_regex else 0
        )
    )
    spawn(Group.record_event(chat.id, deleted=1, category=cat))


@router.message(F.chat.type.in_({"group", "supergroup"}))
@router.edited_message(F.chat.type.in_({"group", "supergroup"}))
async def moderate_group_message(message: Message, bot: Bot):
    chat = message.chat
    # Edited messages are checked too: otherwise a clean post could be edited into an ad.
    is_edit = message.edit_date is not None
    group = await get_cached_group(chat.id, chat.title or "Guruh", chat.type, chat.username)
    if not group.is_active or getattr(group, "is_ignored", False):
        return

    if message.is_automatic_forward:
        return
    if message.sender_chat and message.sender_chat.id == chat.id:
        return

    user = message.from_user
    if user is None or user.id == bot.id:
        return
    # Anonymous group admin bot posts on behalf of group admins
    if user.id == ANON_ADMIN_BOT_ID:
        return

    # Cached (stale-while-revalidate) and invalidated instantly by chat_member updates,
    # so there is no per-message network round-trip before deleting.
    admins_info = await sync_group_admins(bot, chat.id)
    user_is_admin = user.id in admins_info.admin_ids

    # 0. Anti-Flood (new messages only; editing is not flooding)
    if (
        not is_edit
        and group.anti_flood
        and await is_global_anti_flood_enabled()
        and (not user_is_admin or group.check_admins)
    ):
        is_flood, burst_ids, should_punish = check_flood(
            chat.id,
            user.id,
            message.message_id,
            media_group_id=message.media_group_id,
            limit=group.flood_limit or 5,
        )
        if is_flood:
            results = await asyncio.gather(
                *(bot.delete_message(chat.id, mid) for mid in burst_ids),
                return_exceptions=True,
            )
            deleted_cnt = sum(1 for r in results if not isinstance(r, Exception))
            if deleted_cnt:
                owner_log.report_deletion(
                    message, group, "flood", source="flood", count=deleted_cnt
                )

            if not should_punish:
                if deleted_cnt:
                    spawn(Group.record_event(chat.id, deleted=deleted_cnt, category="flood"))
                return

            footer = format_user_footer(user.id, user.full_name, user.username)
            if user_is_admin:
                spawn(Group.record_event(chat.id, deleted=max(1, deleted_cnt), category="flood"))
                await _notify_violator(
                    bot,
                    group,
                    chat.title or "Guruh",
                    user.id,
                    dm_body=f"🧪 <b>[Test rejimi]</b> {REASON_TEXTS['flood']}\n\n{footer}",
                    group_body=f"🧪 <b>[Test rejimi]</b> {REASON_TEXTS['flood']}\n\n{footer}",
                    group_delete_delay=45.0,
                )
                return

            if getattr(group, "punish_mode", "mute_ban") == "delete_only":
                spawn(Group.record_event(chat.id, deleted=max(1, deleted_cnt), category="flood"))
                if getattr(group, "dm_warnings", True):
                    await _notify_violator(
                        bot,
                        group,
                        chat.title or "Guruh",
                        user.id,
                        dm_body=f"🗑 {REASON_TEXTS['flood']}",
                        group_body="",
                        allow_group_fallback=False,
                    )
                return

            spawn(User.upsert(user.id, user.username, user.full_name))
            await _apply_mute_or_ban_strike(
                bot=bot,
                group=group,
                chat_id=chat.id,
                chat_title=chat.title or "Guruh",
                user_id=user.id,
                full_name=user.full_name,
                username=user.username,
                cat="flood",
                deleted_count=max(1, deleted_cnt),
                reason_text=REASON_TEXTS["flood"],
                short_reason=SHORT_REASONS["flood"],
            )
            return

    # Silent cleanup of sibling items when a multi-video/photo album was already flagged as an ad
    if message.media_group_id and (not user_is_admin or group.check_admins):
        flagged = _violating_albums.get((chat.id, message.media_group_id))
        if flagged and flagged[1] > time.monotonic():
            try:
                await message.delete()
                spawn(Group.record_event(chat.id, deleted=1, category=flagged[0]))
            except Exception:
                pass
            return

    # Group admins may post paid ads/vacancies/sales/links freely,
    # unless test mode (`check_admins`) is on; profanity & 18+ are ALWAYS cleaned.
    cat, is_regex = await _detect_violation(
        message,
        group,
        admins_info.admin_usernames,
        admin_only_profanity=(user_is_admin and not group.check_admins),
        bot=bot,
    )
    if not cat:
        if not is_edit:
            spawn(GroupDailyStat.record(chat.id, messages=1))
        return

    # 1. Delete FIRST — everything else (stats, warnings, DMs) comes after.
    try:
        await message.delete()
    except Exception:
        return
    owner_log.report_deletion(
        message, group, cat, source="regex" if is_regex else "AI", is_edit=is_edit
    )

    if message.media_group_id:
        _violating_albums[(chat.id, message.media_group_id)] = (cat, time.monotonic() + 30.0)
        if len(_violating_albums) > 500:
            now_m = time.monotonic()
            for k in [k for k, v in _violating_albums.items() if v[1] <= now_m]:
                _violating_albums.pop(k, None)
    logger.info(
        "MOD_DELETE chat=%s user=%s cat=%s regex=%s edit=%s",
        chat.id,
        user.id,
        cat,
        is_regex,
        is_edit,
    )
    spawn(
        GroupDailyStat.record(
            chat.id, messages=0 if is_edit else 1, regex_caught=1 if is_regex else 0
        )
    )

    reason_text = REASON_TEXTS.get(cat, "⚠️ Qoidabuzarlik aniqlandi!")
    footer = format_user_footer(user.id, user.full_name, user.username)
    ad_note = _ad_contact_note(group, cat)

    if user_is_admin or is_owner(user.id):
        # Group admins (or the bot Owner testing as a member): delete and notify, never punish.
        spawn(Group.record_event(chat.id, deleted=1, category=cat))
        if is_owner(user.id) and not user_is_admin:
            await _notify_violator(
                bot,
                group,
                chat.title or "Guruh",
                user.id,
                dm_body=f"🧪 <b>[Test / Owner]</b> Xabaringiz darhol o'chirildi!\n{reason_text}",
                group_body="",
                allow_group_fallback=False,
            )
            return
        prefix = "🧪 <b>[Test rejimi]</b> " if group.check_admins else "⚠️ "
        await _notify_violator(
            bot,
            group,
            chat.title or "Guruh",
            user.id,
            dm_body=f"{prefix}{reason_text}{ad_note}\n\n{footer}",
            group_body=f"{prefix}{reason_text}{ad_note}\n\n{footer}",
            group_delete_delay=45.0,
        )
        return

    spawn(User.upsert(user.id, user.username, user.full_name))

    if getattr(group, "punish_mode", "mute_ban") == "delete_only":
        spawn(Group.record_event(chat.id, deleted=1, category=cat))
        if getattr(group, "dm_warnings", True):
            await _notify_violator(
                bot,
                group,
                chat.title or "Guruh",
                user.id,
                dm_body=f"🗑 Xabaringiz o'chirildi.\n{reason_text}{ad_note}\n\n{footer}",
                group_body="",
                allow_group_fallback=False,
            )
        return

    short_reason = SHORT_REASONS.get(cat, "Qoidabuzarlik")
    warns, _ = await GroupWarning.add_warning(
        chat.id,
        user.id,
        1,
        full_name=user.full_name,
        username=user.username,
        reason=short_reason,
    )

    if warns >= group.warn_limit:
        await _apply_mute_or_ban_strike(
            bot=bot,
            group=group,
            chat_id=chat.id,
            chat_title=chat.title or "Guruh",
            user_id=user.id,
            full_name=user.full_name,
            username=user.username,
            cat=cat,
            deleted_count=1,
            reason_text=reason_text,
            short_reason=short_reason,
            warns=warns,
        )
    else:
        spawn(Group.record_event(chat.id, deleted=1, category=cat))
        await _notify_violator(
            bot,
            group,
            chat.title or "Guruh",
            user.id,
            dm_body=f"⚠️ {reason_text}\nOgohlantirish: <b>{warns}/{group.warn_limit}</b>{ad_note}\n\n{footer}",
            group_body=f"⚠️ {reason_text}\nOgohlantirish: <b>{warns}/{group.warn_limit}</b>{ad_note}\n\n{footer}",
            group_delete_delay=45.0,
        )
