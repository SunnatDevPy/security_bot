from datetime import datetime, timedelta, timezone
import html
import re

from aiogram import Bot, F, Router
from aiogram.filters import BaseFilter, Command, CommandObject
from aiogram.types import ChatPermissions, Message

from bot.keyboards.inline import group_joined_kb
from bot.utils.filters import (
    can_manage_group,
    format_duration_uz,
    format_user_footer,
    get_bot_username,
    get_cached_group,
    is_chat_admin,
    is_owner,
    schedule_delete,
    sync_group_admins,
)
from db.models.model import Group, GroupWarning

class _NotIgnoredChatFilter(BaseFilter):
    async def __call__(self, message: Message) -> bool:
        group = await get_cached_group(
            message.chat.id,
            message.chat.title or "Guruh",
            message.chat.type,
            message.chat.username,
        )
        return not bool(getattr(group, "is_ignored", False))


router = Router(name="group_commands")
router.message.filter(F.chat.type.in_({"group", "supergroup"}), _NotIgnoredChatFilter())

FULL_PERMISSIONS = ChatPermissions(
    can_send_messages=True,
    can_send_audios=True,
    can_send_documents=True,
    can_send_photos=True,
    can_send_videos=True,
    can_send_video_notes=True,
    can_send_voice_notes=True,
    can_send_polls=True,
    can_send_other_messages=True,
    can_add_web_page_previews=True,
    can_change_info=True,
    can_invite_users=True,
    can_pin_messages=True,
    can_manage_topics=True,
)
# Telegram lifts a restriction only when EVERY permission is True; the chat's own
# default permissions then apply again, so this never grants more than other members have.


def _parse_duration_minutes(arg: str | None, default_minutes: int) -> int:
    if not arg:
        return default_minutes
    token = arg.strip().lower().split()[0]
    m = re.fullmatch(r"(\d+)([mhd]?)", token)
    if not m:
        return default_minutes
    val = int(m.group(1))
    unit = m.group(2)
    if unit == "m":
        return max(1, val)
    if unit == "h":
        return max(1, val * 60)
    if unit == "d":
        return max(1, val * 1440)
    # No unit -> minutes (`/mute 30` = 30 daqiqa)
    return max(1, val)


async def _try_delete(message: Message) -> None:
    try:
        await message.delete()
    except Exception:
        pass


async def _ensure_caller_admin(message: Message, bot: Bot) -> bool:
    if message.sender_chat and message.sender_chat.id == message.chat.id:
        return True
    if not message.from_user:
        return False
    if await can_manage_group(bot, message.chat.id, message.from_user.id):
        return True
    await _try_delete(message)
    sent = await message.answer("❌ Bu komanda faqat guruh administratorlari uchun!")
    schedule_delete(bot, message.chat.id, sent.message_id, delay=8.0)
    return False


async def _get_reply_target(message: Message, bot: Bot):
    if not message.reply_to_message or not message.reply_to_message.from_user:
        sent = await message.answer(
            "ℹ️ Komandani ishlatish uchun foydalanuvchi xabariga <b>Reply (javob)</b> qilib yozing.",
            parse_mode="HTML",
        )
        schedule_delete(bot, message.chat.id, sent.message_id, delay=10.0)
        return None

    target = message.reply_to_message.from_user
    if target.id == bot.id:
        return None

    if is_owner(target.id) or await is_chat_admin(bot, message.chat.id, target.id):
        sent = await message.answer("⚠️ Guruh administratoriga nisbatan jazo qo'llab bo'lmaydi!")
        schedule_delete(bot, message.chat.id, sent.message_id, delay=10.0)
        return None

    return target


@router.message(Command("start"))
async def cmd_group_start(message: Message, bot: Bot):
    await _try_delete(message)
    await sync_group_admins(bot, message.chat.id, force=True)


@router.message(Command("kick"))
async def cmd_kick_disabled(message: Message, bot: Bot):
    # Kick is intentionally disabled; only group admins can /ban or /mute
    await _try_delete(message)
    if message.from_user and await can_manage_group(bot, message.chat.id, message.from_user.id):
        sent = await message.answer(
            "ℹ️ Chiqarib tashlash (<code>/kick</code>) o'chirilgan. "
            "Cheklash uchun <code>/mute</code> yoki bloklash uchun <code>/ban</code> ishlating.",
            parse_mode="HTML",
        )
        schedule_delete(bot, message.chat.id, sent.message_id, delay=10.0)


@router.message(Command("settings", "panel", "words"))
async def cmd_group_settings(message: Message, bot: Bot):
    if not await _ensure_caller_admin(message, bot):
        return
    await _try_delete(message)
    info = await sync_group_admins(bot, message.chat.id, force=True)
    await Group.upsert(
        chat_id=message.chat.id,
        title=message.chat.title or "Guruh",
        chat_type=message.chat.type,
        username=message.chat.username,
        is_bot_admin=info.is_bot_admin,
    )
    bot_uname = await get_bot_username(bot)
    sent = await message.answer(
        "⚙️ <b>Guruh sozlamalari, filtrlar va statistika</b> shaxsiy chat orqali boshqariladi:",
        reply_markup=group_joined_kb(
            bot_uname, message.chat.id, needs_admin=not info.is_bot_admin
        ),
        parse_mode="HTML",
    )
    schedule_delete(bot, message.chat.id, sent.message_id, delay=60.0)


@router.message(Command("mute"))
async def cmd_mute(message: Message, command: CommandObject, bot: Bot):
    if not await _ensure_caller_admin(message, bot):
        return
    target = await _get_reply_target(message, bot)
    await _try_delete(message)
    if not target:
        return

    group = await get_cached_group(message.chat.id, message.chat.title or "Guruh", message.chat.type)
    minutes = _parse_duration_minutes(command.args, group.mute_minutes)
    until = datetime.now(timezone.utc) + timedelta(minutes=minutes)

    try:
        await bot.restrict_chat_member(
            chat_id=message.chat.id,
            user_id=target.id,
            permissions=ChatPermissions(can_send_messages=False),
            until_date=until,
        )
        await GroupWarning.mark_muted(
            message.chat.id,
            target.id,
            muted_until=until,
            full_name=target.full_name,
            username=target.username,
            reason="Admin /mute",
        )
        await Group.record_event(message.chat.id, muted=1)
        footer = format_user_footer(target.id, target.full_name, target.username)
        sent = await message.answer(
            f"🔇 <b>{format_duration_uz(minutes)}</b> muddatga yozishdan cheklandi.\n\n{footer}",
            parse_mode="HTML",
        )
        schedule_delete(bot, message.chat.id, sent.message_id, delay=45.0)
    except Exception:
        sent = await message.answer("⚠️ Cheklash uchun botda Admin huquqi yetarli emas!")
        schedule_delete(bot, message.chat.id, sent.message_id, delay=10.0)


@router.message(Command("unmute"))
async def cmd_unmute(message: Message, command: CommandObject, bot: Bot):
    if not await _ensure_caller_admin(message, bot):
        return
    target_id: int | None = None
    target_name = "Foydalanuvchi"
    if message.reply_to_message and message.reply_to_message.from_user:
        target_id = message.reply_to_message.from_user.id
        target_name = message.reply_to_message.from_user.full_name
    elif command.args and command.args.strip().isdigit():
        target_id = int(command.args.strip())
        target_name = str(target_id)

    await _try_delete(message)
    if not target_id:
        sent = await message.answer(
            "ℹ️ Xabarga Reply qiling yoki <code>/unmute ID</code> yozing.",
            parse_mode="HTML",
        )
        schedule_delete(bot, message.chat.id, sent.message_id, delay=10.0)
        return

    try:
        await bot.restrict_chat_member(
            chat_id=message.chat.id,
            user_id=target_id,
            permissions=FULL_PERMISSIONS,
        )
    except Exception:
        pass
    await GroupWarning.reset_all(message.chat.id, target_id)
    mention = f"<a href='tg://user?id={target_id}'>{html.escape(target_name)}</a>"
    sent = await message.answer(
        f"🔊 {mention} dan yozish cheklovi va barcha ogohlantirishlar olib tashlandi.",
        parse_mode="HTML",
    )
    schedule_delete(bot, message.chat.id, sent.message_id, delay=45.0)


@router.message(Command("ban"))
async def cmd_ban(message: Message, command: CommandObject, bot: Bot):
    if not await _ensure_caller_admin(message, bot):
        return
    target = await _get_reply_target(message, bot)
    await _try_delete(message)
    if not target:
        return

    until = None
    dur_label = "umrbodga"
    if command.args:
        mins = _parse_duration_minutes(command.args, 1440)
        until = datetime.now(timezone.utc) + timedelta(minutes=mins)
        dur_label = f"{format_duration_uz(mins)} muddatga"

    try:
        await bot.ban_chat_member(
            chat_id=message.chat.id, user_id=target.id, until_date=until
        )
        await GroupWarning.mark_banned(
            message.chat.id,
            target.id,
            full_name=target.full_name,
            username=target.username,
            reason="Admin /ban",
        )
        await Group.record_event(message.chat.id, banned=1)
        footer = format_user_footer(target.id, target.full_name, target.username)
        sent = await message.answer(
            f"🚫 Guruhdan <b>{dur_label}</b> bloklandi (chiqarildi).\n\n{footer}",
            parse_mode="HTML",
        )
        schedule_delete(bot, message.chat.id, sent.message_id, delay=45.0)
    except Exception:
        sent = await message.answer("⚠️ Bloklash uchun botda Admin huquqi yetarli emas!")
        schedule_delete(bot, message.chat.id, sent.message_id, delay=10.0)


@router.message(Command("unban"))
async def cmd_unban(message: Message, command: CommandObject, bot: Bot):
    if not await _ensure_caller_admin(message, bot):
        return
    target_id: int | None = None
    target_name = "Foydalanuvchi"

    if message.reply_to_message and message.reply_to_message.from_user:
        target_id = message.reply_to_message.from_user.id
        target_name = message.reply_to_message.from_user.full_name
    elif command.args and command.args.strip().isdigit():
        target_id = int(command.args.strip())
        target_name = str(target_id)

    await _try_delete(message)
    if not target_id:
        sent = await message.answer(
            "ℹ️ Xabarga Reply qiling yoki <code>/unban ID</code> yozing.",
            parse_mode="HTML",
        )
        schedule_delete(bot, message.chat.id, sent.message_id, delay=10.0)
        return

    try:
        await bot.unban_chat_member(
            chat_id=message.chat.id, user_id=target_id, only_if_banned=True
        )
        await GroupWarning.reset_all(message.chat.id, target_id)
        sent = await message.answer(
            f"✅ <b>{html.escape(target_name)}</b> blokdan chiqarildi.",
            parse_mode="HTML",
        )
        schedule_delete(bot, message.chat.id, sent.message_id, delay=45.0)
    except Exception:
        pass


@router.message(Command("warn"))
async def cmd_warn(message: Message, bot: Bot):
    if not await _ensure_caller_admin(message, bot):
        return
    target = await _get_reply_target(message, bot)
    await _try_delete(message)
    if not target:
        return

    group = await get_cached_group(message.chat.id, message.chat.title or "Guruh", message.chat.type)
    warns, _ = await GroupWarning.add_warning(
        message.chat.id,
        target.id,
        1,
        full_name=target.full_name,
        username=target.username,
        reason="Admin /warn",
    )
    footer = format_user_footer(target.id, target.full_name, target.username)

    mode = getattr(group, "punish_mode", "mute_ban")
    can_ban = mode == "mute_ban" and group.ban_after_mutes

    if warns >= group.warn_limit and mode != "delete_only":
        until = datetime.now(timezone.utc) + timedelta(minutes=group.mute_minutes)
        strike = await GroupWarning.register_mute_strike(
            message.chat.id,
            target.id,
            muted_until=until,
            full_name=target.full_name,
            username=target.username,
            reason="Admin /warn",
        )
        banned_ok = False
        if strike >= 3 and can_ban:
            try:
                await bot.ban_chat_member(chat_id=message.chat.id, user_id=target.id)
                banned_ok = True
            except Exception:
                pass
        if banned_ok:
            await GroupWarning.mark_banned(
                message.chat.id,
                target.id,
                full_name=target.full_name,
                username=target.username,
                reason="3-marta limit (/warn)",
            )
            await Group.record_event(message.chat.id, banned=1)
            sent = await message.answer(
                f"🚫 2 marta Mute dan so'ng 3-marta limitga yetgani uchun guruhdan chiqarildi!\n\n{footer}",
                parse_mode="HTML",
            )
        else:
            try:
                await bot.restrict_chat_member(
                    chat_id=message.chat.id,
                    user_id=target.id,
                    permissions=ChatPermissions(can_send_messages=False),
                    until_date=until,
                )
                await Group.record_event(message.chat.id, muted=1)
            except Exception:
                pass
            sent = await message.answer(
                f"🔇 Limitga ({warns}/{group.warn_limit}) yetgani uchun "
                f"<b>{format_duration_uz(group.mute_minutes)}</b> yozishdan cheklandi "
                f"(Mute: <b>{min(strike, 2)}/2</b>).\n\n{footer}",
                parse_mode="HTML",
            )
    else:
        sent = await message.answer(
            f"⚠️ Qoidalarga rioya qiling! Ogohlantirish: <b>{warns}/{group.warn_limit}</b>\n\n{footer}",
            parse_mode="HTML",
        )
    schedule_delete(bot, message.chat.id, sent.message_id, delay=45.0)


@router.message(Command("unwarn"))
async def cmd_unwarn(message: Message, command: CommandObject, bot: Bot):
    if not await _ensure_caller_admin(message, bot):
        return
    target_id: int | None = None
    target_name = "Foydalanuvchi"
    if message.reply_to_message and message.reply_to_message.from_user:
        target_id = message.reply_to_message.from_user.id
        target_name = message.reply_to_message.from_user.full_name
    elif command.args and command.args.strip().isdigit():
        target_id = int(command.args.strip())
        target_name = str(target_id)

    await _try_delete(message)
    if not target_id:
        sent = await message.answer(
            "ℹ️ Xabarga Reply qiling yoki <code>/unwarn ID</code> yozing.",
            parse_mode="HTML",
        )
        schedule_delete(bot, message.chat.id, sent.message_id, delay=10.0)
        return

    await GroupWarning.reset_all(message.chat.id, target_id)
    mention = f"<a href='tg://user?id={target_id}'>{html.escape(target_name)}</a>"
    sent = await message.answer(
        f"✅ {mention} ning barcha ogohlantirishlari va Mute hisoblagichi tozalandi.",
        parse_mode="HTML",
    )
    schedule_delete(bot, message.chat.id, sent.message_id, delay=12.0)
