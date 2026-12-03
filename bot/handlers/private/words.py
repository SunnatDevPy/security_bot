"""Bad-words manager (global and per-group)."""
import html
import re

from aiogram import Bot, F
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.keyboards.inline import cancel_state_kb, words_manager_kb
from bot.utils.filters import (
    BASE_BAD_WORDS,
    can_manage_group,
    has_admin_perm,
    invalidate_word_cache,
    is_superadmin,
)
from db.models.model import BadWord, Group
from bot.handlers.private.common import PanelStates, router


async def _check_words_permission(bot: Bot, scope: str, user_id: int) -> tuple[bool, int | None]:
    if scope == "global":
        return (await has_admin_perm(user_id, "manage_global_words")), None
    if scope.lstrip("-").isdigit():
        cid = int(scope)
        return (await can_manage_group(bot, cid, user_id)), cid
    return False, None


async def _render_words_text(
    scope: str, chat_id: int | None, count: int, can_edit: bool = True
) -> str:
    if scope == "global":
        header = "🌐 <b>Umumiy (Global) qo'shimcha so'zlar</b>"
        sub = (
            f"Bu ro'yxatdagi so'zlar bot ulangan <b>BARCHA guruh va kanallarda</b> avtomatik ishlaydi.\n"
            f"• Asosiy yomon so'zlar bazasi: <b>{len(BASE_BAD_WORDS)}</b> ta\n"
            f"• Umumiy (Global) qo'shimcha so'zlar: <b>{count}</b> ta"
        )
        hint = (
            "💡 <i>O'chirish uchun «🗑 O'chirish» ni, barcha guruhlar uchun yangi so'z qo'shish uchun pastdagi tugmani bosing.</i>"
            if can_edit
            else "💡 <i>Bu umumiy (global) ro'yxat barcha guruhlarga avtomatik qo'llaniladi. O'z guruhingiz uchun alohida so'z qo'shish uchun «📋 Guruh va kanallarim» bo'limiga kiring.</i>"
        )
    else:
        grp = await Group.get(chat_id) if chat_id else None
        g_title = html.escape(grp.title if grp else str(chat_id))
        global_cnt = len(await BadWord.get_list(None))
        header = f"📝 <b>Guruh maxsus so'zlari:</b> {g_title}"
        sub = (
            f"Asosiy lug'at (<b>{len(BASE_BAD_WORDS)}</b> ta) va Umumiy Global so'zlar (<b>{global_cnt}</b> ta) avtomatik ishlaydi.\n"
            f"Faqat shu guruh uchun qo'shilgan so'zlar: <b>{count}</b> ta"
        )
        hint = "💡 <i>O'chirish uchun «🗑 O'chirish» ni, yangi qo'shish uchun pastdagi tugmani bosing.</i>"
    return f"{header}\n━━━━━━━━━━━━━━━━━━\n{sub}\n\n{hint}"


@router.callback_query(F.data.startswith("words:"))
async def cb_words_actions(call: CallbackQuery, bot: Bot, state: FSMContext):
    parts = call.data.split(":")
    action = parts[1]
    scope = parts[2]

    is_super = await is_superadmin(call.from_user.id)
    can_edit, chat_id = await _check_words_permission(bot, scope, call.from_user.id)

    # Anyone can VIEW the global list; only Super-Admin edits global, Group Admin edits their own group
    if action == "list":
        if scope != "global" and not can_edit:
            await call.answer("❌ Ruxsat yo'q!", show_alert=True)
            return
        await state.clear()
        await call.answer()
        page = int(parts[3]) if len(parts) > 3 else 0
        words = await BadWord.get_list(chat_id)
        text = await _render_words_text(scope, chat_id, len(words), can_edit=can_edit)
        await call.message.edit_text(
            text,
            reply_markup=words_manager_kb(
                words, scope, page=page, can_edit=can_edit, is_super=is_super
            ),
            parse_mode="HTML",
        )
        return

    if not can_edit:
        await call.answer("❌ Faqat Super-Admin (yoki guruh admini) o'zgartira oladi!", show_alert=True)
        return

    if action == "del":
        word_id = int(parts[3])
        page = int(parts[4]) if len(parts) > 4 else 0
        deleted = await BadWord.delete_by_id(word_id, chat_id)
        invalidate_word_cache(None if chat_id is None else chat_id)
        await call.answer("🗑 O'chirildi" if deleted else "Topilmadi")
        words = await BadWord.get_list(chat_id)
        text = await _render_words_text(scope, chat_id, len(words), can_edit=True)
        await call.message.edit_text(
            text,
            reply_markup=words_manager_kb(
                words, scope, page=page, can_edit=True, is_super=is_super
            ),
            parse_mode="HTML",
        )

    elif action == "add":
        await call.answer()
        await state.set_state(PanelStates.waiting_bad_words)
        await state.update_data(scope=scope)
        scope_note = (
            "🌐 <b>Barcha guruh va kanallarga (Global)</b> qo'shiladigan so'z(lar)ni yuboring:"
            if scope == "global"
            else "✍️ <b>Shu guruh uchun</b> qo'shimcha taqiqlangan so'z(lar)ni yuboring:"
        )
        await call.message.edit_text(
            f"{scope_note}\n\n"
            "Vergul yoki yangi qator orqali bir nechta so'zni bittada yuborishingiz mumkin.\n"
            "<i>Masalan:</i> <code>kazino, stavka, 1xbet</code>",
            reply_markup=cancel_state_kb(f"words:list:{scope}:0"),
            parse_mode="HTML",
        )


@router.message(PanelStates.waiting_bad_words)
async def msg_add_bad_words(message: Message, bot: Bot, state: FSMContext):
    data = await state.get_data()
    scope = data.get("scope", "global")
    await state.clear()

    is_super = await is_superadmin(message.from_user.id)
    allowed, chat_id = await _check_words_permission(bot, scope, message.from_user.id)
    if not allowed:
        await message.answer("❌ Sizda ruxsat yo'q.")
        return

    raw_items = re.split(r"[,\n;]+", message.text or "")
    added = await BadWord.add_many(raw_items, chat_id=chat_id)
    invalidate_word_cache(None if chat_id is None else chat_id)

    words = await BadWord.get_list(chat_id)
    text = (
        f"✅ <b>{added} ta</b> yangi so'z qo'shildi!\n\n"
        + await _render_words_text(scope, chat_id, len(words), can_edit=True)
    )
    await message.answer(
        text,
        reply_markup=words_manager_kb(
            words, scope, page=0, can_edit=True, is_super=is_super
        ),
        parse_mode="HTML",
    )


# ==================== SUPER-ADMIN PANEL ====================
