import html

from aiogram import Bot, F, Router
from aiogram.enums import ChatMemberStatus
from aiogram.types import CallbackQuery, ChatMemberUpdated

from bot.keyboards.inline import group_joined_kb, owner_new_group_alert_kb
from bot.utils.filters import (
    can_manage_group,
    get_bot_username,
    invalidate_admin_cache,
    invalidate_group_cache,
    sync_group_admins,
)
from config import conf
from db.models.model import Group, User

router = Router(name="group_events")


def _build_group_status_card(title: str, is_bot_admin: bool, is_channel: bool = False) -> str:
    safe_title = html.escape(title)
    kind = "Kanal" if is_channel else "Guruh"
    if is_bot_admin:
        return (
            f"🛡 <b>Xavfsizlik tizimi faollashtirildi!</b>\n"
            f"📌 {kind}: <b>{safe_title}</b>\n\n"
            "✅ Reklama va havolalar filtri — <b>Yoqiq</b>\n"
            "✅ So'kinish va yomon so'zlar filtri — <b>Yoqiq</b>\n"
            "✅ Vakansiya va oldi-sotdi filtri — <b>Yoqiq</b>\n"
            "✅ 18+ kontent va Kirdi-chiqdi tozalagich — <b>Yoqiq</b>\n\n"
            "👇 <i>Filtrlarni yoqib-o'chirish uchun quyidagi tugmani bosing:</i>"
        )
    return (
        f"👋 <b>Bot «{safe_title}» ga qo'shildi!</b>\n\n"
        "⚠️ <b>Diqqat:</b> Bot qoidabuzarlarni tozalay olishi uchun unga "
        "<b>Admin huquqini</b> bering:\n"
        "• 🗑 <i>Xabarlarni o'chirish (Delete messages)</i>\n"
        + ("" if is_channel else "• 🔇 <i>Foydalanuvchilarni bloklash (Ban/Restrict users)</i>\n")
        + "\nHuquq bergach, pastdagi <b>«🔄 Admin huquqini tekshirish»</b> tugmasini bosing:"
    )


@router.my_chat_member(F.chat.type.in_({"group", "supergroup", "channel"}))
async def on_bot_member_updated(update: ChatMemberUpdated, bot: Bot):
    chat = update.chat
    is_channel = chat.type == "channel"
    new_status = update.new_chat_member.status
    old_status = update.old_chat_member.status

    if new_status in (ChatMemberStatus.LEFT, ChatMemberStatus.KICKED):
        await Group.upsert(
            chat_id=chat.id,
            title=chat.title or "Guruh",
            chat_type=chat.type,
            username=chat.username,
            is_bot_admin=False,
            is_active=False,
        )
        invalidate_group_cache(chat.id)
        invalidate_admin_cache(chat.id)
        return

    if new_status in (ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR):
        existing = await Group.get(chat.id)
        if existing and getattr(existing, "is_ignored", False):
            # Group is explicitly ignored/blocked by Super-Admin: stay 100% silent
            await Group.upsert(
                chat_id=chat.id,
                title=chat.title or "Guruh",
                chat_type=chat.type,
                username=chat.username,
                is_bot_admin=False,
                is_active=False,
            )
            invalidate_group_cache(chat.id)
            return

        can_del = getattr(update.new_chat_member, "can_delete_messages", False)
        can_res = getattr(update.new_chat_member, "can_restrict_members", False)
        is_bot_admin = bool(
            new_status == ChatMemberStatus.ADMINISTRATOR
            and (can_del if is_channel else (can_del and can_res))
        )

        added_by = update.from_user.id if update.from_user else None
        if update.from_user and not update.from_user.is_bot:
            await User.upsert(
                update.from_user.id,
                update.from_user.username,
                update.from_user.full_name,
            )
        await Group.upsert(
            chat_id=chat.id,
            title=chat.title or "Guruh",
            chat_type=chat.type,
            username=chat.username,
            added_by=added_by,
            is_bot_admin=is_bot_admin,
            is_active=True,
        )
        await sync_group_admins(bot, chat.id, force=True)
        invalidate_group_cache(chat.id)

        was_outside = old_status in (ChatMemberStatus.LEFT, ChatMemberStatus.KICKED)
        was_non_admin = old_status == ChatMemberStatus.MEMBER and is_bot_admin

        # Notify Owner (Asosiy Super-Admin) whenever the bot is newly added to a group/channel
        if was_outside and conf.bot.OWNER_ID:
            try:
                members_cnt = await bot.get_chat_member_count(chat.id)
            except Exception:
                members_cnt = 0
            u = update.from_user
            adder_id = u.id if u else 0
            adder_name = html.escape(u.full_name) if (u and u.full_name) else "Noma'lum"
            adder_uname = f" (@{html.escape(u.username)})" if (u and u.username) else ""
            chat_uname = f" (@{html.escape(chat.username)})" if chat.username else ""
            type_lbl = "📢 Kanal" if is_channel else "👥 Guruh"
            adm_lbl = "✅ Admin huquqi berildi" if is_bot_admin else "⚠️ Hali oddiy a'zo"
            alert_text = (
                "🔔 <b>Yangi Guruh / Kanal ulandi!</b>\n"
                "━━━━━━━━━━━━━━━━━━\n"
                f"📌 <b>Nomi:</b> {html.escape(chat.title or 'Guruh')}{chat_uname}\n"
                f"🆔 <b>Chat ID:</b> <code>{chat.id}</code>\n"
                f"📂 <b>Turi:</b> {type_lbl}  |  👥 <b>A'zolar:</b> <b>{members_cnt:,}</b> ta\n"
                f"🛡 <b>Bot holati:</b> {adm_lbl}\n"
                f"👤 <b>Qo'shgan odam:</b> {adder_name}{adder_uname}\n"
                f"🆔 <b>User ID:</b> <code>{adder_id}</code>\n\n"
                "👇 <i>Ulanishni tasdiqlaysizmi yoki botdan uzasizmi?</i>"
            )
            try:
                await bot.send_message(
                    chat_id=conf.bot.OWNER_ID,
                    text=alert_text,
                    reply_markup=owner_new_group_alert_kb(chat.id, adder_id),
                    parse_mode="HTML",
                )
            except Exception:
                pass
        if (was_outside or was_non_admin) and not is_channel:
            bot_uname = await get_bot_username(bot)
            try:
                await bot.send_message(
                    chat.id,
                    _build_group_status_card(chat.title or "Guruh", is_bot_admin, is_channel),
                    reply_markup=group_joined_kb(
                        bot_uname, chat.id, needs_admin=not is_bot_admin
                    ),
                    parse_mode="HTML",
                )
            except Exception:
                pass
        elif was_outside and is_channel and added_by:
            # Notify the channel owner privately instead of posting into their public channel!
            bot_uname = await get_bot_username(bot)
            try:
                await bot.send_message(
                    added_by,
                    _build_group_status_card(chat.title or "Kanal", is_bot_admin, True),
                    reply_markup=group_joined_kb(bot_uname, chat.id, needs_admin=False),
                    parse_mode="HTML",
                )
            except Exception:
                pass


@router.callback_query(F.data.startswith("grp_inline_check:"))
async def cb_group_inline_check(call: CallbackQuery, bot: Bot):
    chat_id = int(call.data.split(":")[1])
    existing = await Group.get(chat_id)
    if existing and getattr(existing, "is_ignored", False):
        await call.answer()
        return
    if not await can_manage_group(bot, chat_id, call.from_user.id):
        await call.answer("❌ Faqat guruh adminlari tekshira oladi!", show_alert=True)
        return

    info = await sync_group_admins(bot, chat_id, force=True)
    bot_uname = await get_bot_username(bot)
    title = call.message.chat.title or "Guruh"

    if info.is_bot_admin:
        await call.answer("✅ Admin huquqlari tasdiqlandi! Himoya yoqildi.", show_alert=True)
        await call.message.edit_text(
            _build_group_status_card(title, True),
            reply_markup=group_joined_kb(bot_uname, chat_id, needs_admin=False),
            parse_mode="HTML",
        )
    else:
        await call.answer(
            "⚠️ Hali «Xabarlarni o'chirish» va «Foydalanuvchilarni bloklash» huquqlari yoqilmagan!",
            show_alert=True,
        )


@router.chat_member(F.chat.type.in_({"group", "supergroup", "channel"}))
async def on_any_member_updated(update: ChatMemberUpdated):
    admin_statuses = {ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR}
    if (update.old_chat_member.status in admin_statuses) != (
        update.new_chat_member.status in admin_statuses
    ):
        invalidate_admin_cache(update.chat.id)
