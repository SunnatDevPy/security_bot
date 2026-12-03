"""Ban / mute / warning manager."""
import html

from aiogram import Bot, F
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.handlers.group_commands import FULL_PERMISSIONS
from bot.keyboards.inline import cancel_state_kb, penalties_list_kb
from bot.utils.filters import can_manage_group, can_view_group
from db.models.model import Group, GroupWarning
from bot.handlers.private.common import PanelStates, router


async def _render_penalties_text(chat_id: int, tab: str) -> tuple[str, list[GroupWarning]]:
    grp = await Group.get(chat_id)
    g_title = html.escape(grp.title if grp else str(chat_id))
    all_rows = await GroupWarning.get_penalized(chat_id, "all")
    ban_cnt = sum(1 for r in all_rows if r.is_banned)
    mute_cnt = sum(1 for r in all_rows if (not r.is_banned and r.is_currently_muted))
    warn_cnt = sum(1 for r in all_rows if (not r.is_banned and (r.count > 0 or r.mute_count > 0)))

    filtered = all_rows if tab == "all" else await GroupWarning.get_penalized(chat_id, tab)

    text = (
        f"🚷 <b>Jazolar va Ogohlantirishlar:</b> {g_title}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🚫 Bloklangan (Ban): <b>{ban_cnt}</b> ta\n"
        f"🔇 Yozishdan cheklangan (Mute): <b>{mute_cnt}</b> ta\n"
        f"⚠️ Ogohlantirish / Mute olganlar: <b>{warn_cnt}</b> ta\n"
        f"━━━━━━━━━━━━━━━━━━\n"
    )
    if not filtered:
        text += "✅ <i>Ushbu bo'limda jazolangan foydalanuvchilar yo'q.</i>"
    else:
        text += (
            "💡 <i>Foydalanuvchi ustiga bossangiz aybi ko'rinadi, "
            "<b>«🔓 Chiqarish»</b> tugmasini bossangiz Ban, Mute va barcha ayblari darhol olib tashlanadi!</i>"
        )
    return text, filtered


async def _forgive_user_everywhere(bot: Bot, chat_id: int, target_uid: int) -> None:
    row = await GroupWarning.get_single(chat_id, target_uid)
    if row is None or row.is_banned:
        try:
            await bot.unban_chat_member(
                chat_id=chat_id, user_id=target_uid, only_if_banned=True
            )
        except Exception:
            pass
    try:
        await bot.restrict_chat_member(
            chat_id=chat_id, user_id=target_uid, permissions=FULL_PERMISSIONS
        )
    except Exception:
        pass
    await GroupWarning.reset_all(chat_id, target_uid)


@router.callback_query(F.data.startswith("pen:"))
async def cb_penalties_actions(call: CallbackQuery, bot: Bot, state: FSMContext):
    parts = call.data.split(":")
    action = parts[1]
    chat_id = int(parts[2])

    if action in ("list", "info"):
        allowed = await can_view_group(bot, chat_id, call.from_user.id)
    else:
        allowed = await can_manage_group(bot, chat_id, call.from_user.id)
    if not allowed:
        await call.answer("❌ Siz bu guruhda admin emassiz!", show_alert=True)
        return

    if action == "list":
        await state.clear()
        await call.answer()
        tab = parts[3] if len(parts) > 3 else "all"
        page = int(parts[4]) if len(parts) > 4 else 0
        text, records = await _render_penalties_text(chat_id, tab)
        await call.message.edit_text(
            text,
            reply_markup=penalties_list_kb(records, chat_id, tab=tab, page=page),
            parse_mode="HTML",
        )

    elif action == "info":
        target_uid = int(parts[3])
        row = await GroupWarning.get_single(chat_id, target_uid)
        if row is None:
            await call.answer("Ma'lumot topilmadi", show_alert=True)
            return
        uname = f" (@{row.username})" if row.username else ""
        if row.is_banned:
            st = "🚫 Guruhdan bloklangan (Ban)"
        elif row.is_currently_muted:
            st = f"🔇 Mute qilingan ({row.mute_count}/2 bosqich)"
        else:
            st = f"⚠️ Ogohlantirilgan ({row.count} ogoh., {row.mute_count}/2 mute)"
        info = (
            f"👤 {row.full_name or target_uid}{uname}\n"
            f"🆔 ID: {target_uid}\n"
            f"📌 Holat: {st}\n"
            f"📋 Oxirgi sabab: {row.last_reason or 'Noma`lum'}\n\n"
            f"Kechirish uchun «🔓 Chiqarish» tugmasini bosing."
        )
        await call.answer(info[:200], show_alert=True)

    elif action == "clear":
        target_uid = int(parts[3])
        tab = parts[4] if len(parts) > 4 else "all"
        page = int(parts[5]) if len(parts) > 5 else 0
        await _forgive_user_everywhere(bot, chat_id, target_uid)
        await call.answer("🔓 Barcha jazo va ayblar olib tashlandi!")
        text, records = await _render_penalties_text(chat_id, tab)
        await call.message.edit_text(
            text,
            reply_markup=penalties_list_kb(records, chat_id, tab=tab, page=page),
            parse_mode="HTML",
        )

    elif action == "by_id":
        await call.answer()
        await state.set_state(PanelStates.waiting_forgive_id)
        await state.update_data(forgive_chat_id=chat_id)
        await call.message.edit_text(
            "🆔 <b>Blokdan / Mutedan chiqarmoqchi bo'lgan foydalanuvchining Telegram ID raqamini yuboring:</b>\n\n"
            "<i>Masalan:</i> <code>123456789</code>",
            reply_markup=cancel_state_kb(f"pen:list:{chat_id}:all:0"),
            parse_mode="HTML",
        )


@router.message(PanelStates.waiting_forgive_id)
async def msg_forgive_by_id(message: Message, bot: Bot, state: FSMContext):
    data = await state.get_data()
    chat_id = int(data.get("forgive_chat_id", 0))
    if not chat_id or not await can_manage_group(bot, chat_id, message.from_user.id):
        await state.clear()
        return

    raw = (message.text or "").strip()
    if not raw.isdigit():
        await message.answer(
            "❌ Faqat raqamdan iborat Telegram ID yuboring!",
            reply_markup=cancel_state_kb(f"pen:list:{chat_id}:all:0"),
        )
        return

    await state.clear()
    target_uid = int(raw)
    await _forgive_user_everywhere(bot, chat_id, target_uid)
    text, records = await _render_penalties_text(chat_id, "all")
    await message.answer(
        f"✅ <code>{target_uid}</code> foydalanuvchisidan Ban, Mute va barcha ogohlantirishlar olib tashlandi!\n\n"
        + text,
        reply_markup=penalties_list_kb(records, chat_id, tab="all", page=0),
        parse_mode="HTML",
    )
