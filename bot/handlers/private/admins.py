"""Owner-only management of super-admins and their permissions."""
import html

from aiogram import F
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.keyboards.inline import admin_perms_kb, cancel_state_kb, superadmins_list_kb
from bot.utils.filters import invalidate_admin_perms_cache, invalidate_superadmin_cache, is_owner
from config import conf
from db.models.model import User
from bot.handlers.private.common import PanelStates, router


async def _render_admins_list():
    db_admins = await User.get_superadmins()
    all_ids = set(conf.bot.ADMINS) | {u.id for u in db_admins}
    if conf.bot.OWNER_ID:
        all_ids.add(conf.bot.OWNER_ID)
    user_map: dict[int, User] = {}
    for uid in all_ids:
        u = await User.get(uid)
        if u is not None:
            user_map[uid] = u
    text = (
        "👮‍♂️ <b>Adminlar va ularning huquqlari</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "👑 <b>Asosiy Super-Admin</b> — to'liq huquq (o'zgartirib bo'lmaydi).\n"
        "🛡 <b>Yordamchi Adminlar</b> — ustiga yoki <b>«⚙️ Huquqlar»</b> tugmasiga bosib, "
        "ular nima qila olishini alohida yoqib-o'chirishingiz mumkin."
    )
    kb = superadmins_list_kb(conf.bot.OWNER_ID, conf.bot.ADMINS, db_admins, user_map)
    return text, kb


@router.callback_query(F.data == "sa:admins")
async def cb_sa_admins(call: CallbackQuery, state: FSMContext):
    await state.clear()
    if not is_owner(call.from_user.id):
        await call.answer("❌ Bu bo'lim faqat Asosiy Super-Admin uchun!", show_alert=True)
        return
    await call.answer()
    text, kb = await _render_admins_list()
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.startswith("sa:adm_perm:"))
async def cb_sa_adm_perm(call: CallbackQuery):
    if not is_owner(call.from_user.id):
        await call.answer("❌ Faqat Asosiy Super-Admin o'zgartira oladi!", show_alert=True)
        return
    target_id = int(call.data.split(":")[2])
    if is_owner(target_id):
        await call.answer("👑 Asosiy Super-Admin to'liq huquqqa ega!", show_alert=True)
        return
    await call.answer()
    target_u = await User.get(target_id)
    perms = await User.get_admin_perms(target_id)
    name = html.escape(target_u.full_name) if (target_u and target_u.full_name) else str(target_id)
    uname = f" (@{html.escape(target_u.username)})" if (target_u and target_u.username) else ""
    text = (
        f"⚙️ <b>Admin huquqlarini sozlash</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"👤 <b>Admin:</b> {name}{uname}\n"
        f"🆔 <b>ID:</b> <code>{target_id}</code>\n\n"
        "👇 <i>Ushbu admin nimalarga ruxsat olishini tugmalar orqali tanlang:</i>"
    )
    await call.message.edit_text(
        text, reply_markup=admin_perms_kb(target_id, perms), parse_mode="HTML"
    )


@router.callback_query(F.data.startswith("sa:adm_toggle:"))
async def cb_sa_adm_toggle(call: CallbackQuery):
    if not is_owner(call.from_user.id):
        await call.answer("❌ Faqat Asosiy Super-Admin o'zgartira oladi!", show_alert=True)
        return
    parts = call.data.split(":")
    target_id = int(parts[2])
    perm_key = parts[3]
    if is_owner(target_id):
        await call.answer("👑 Asosiy Super-Admin huquqini o'zgartirib bo'lmaydi!", show_alert=True)
        return
    perms = await User.toggle_admin_perm(target_id, perm_key)
    invalidate_admin_perms_cache(target_id)
    await call.answer("✅ Huquq yangilandi")
    target_u = await User.get(target_id)
    name = html.escape(target_u.full_name) if (target_u and target_u.full_name) else str(target_id)
    uname = f" (@{html.escape(target_u.username)})" if (target_u and target_u.username) else ""
    text = (
        f"⚙️ <b>Admin huquqlarini sozlash</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"👤 <b>Admin:</b> {name}{uname}\n"
        f"🆔 <b>ID:</b> <code>{target_id}</code>\n\n"
        "👇 <i>Ushbu admin nimalarga ruxsat olishini tugmalar orqali tanlang:</i>"
    )
    await call.message.edit_text(
        text, reply_markup=admin_perms_kb(target_id, perms), parse_mode="HTML"
    )


@router.callback_query(F.data.startswith("sa:del_admin:"))
async def cb_sa_del_admin(call: CallbackQuery):
    if not is_owner(call.from_user.id):
        await call.answer("❌ Faqat Asosiy Super-Admin o'chira oladi!", show_alert=True)
        return
    target_id = int(call.data.split(":")[2])
    if target_id in conf.bot.ADMINS or is_owner(target_id):
        await call.answer(".env dagi adminni o'chirib bo'lmaydi (faqat huquqlarini o'chirishingiz mumkin)!", show_alert=True)
        return
    await User.set_superadmin(target_id, False)
    invalidate_superadmin_cache()
    await call.answer("🗑 Yordamchi Admin olib tashlandi")
    text, kb = await _render_admins_list()
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data == "sa:add_admin")
async def cb_sa_add_admin(call: CallbackQuery, state: FSMContext):
    if not is_owner(call.from_user.id):
        await call.answer("❌ Faqat Asosiy Super-Admin qo'sha oladi!", show_alert=True)
        return
    await call.answer()
    await state.set_state(PanelStates.waiting_superadmin_id)
    await call.message.edit_text(
        "✍️ <b>Yangi Yordamchi Adminning Telegram ID raqamini yuboring:</b>\n\n"
        "<i>Masalan:</i> <code>1353080275</code>\n"
        "<i>Qo'shilgandan so'ng uning huquqlarini istalgancha sozlashingiz mumkin.</i>",
        reply_markup=cancel_state_kb("sa:admins"),
        parse_mode="HTML",
    )


@router.message(PanelStates.waiting_superadmin_id)
async def msg_sa_add_admin(message: Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        await state.clear()
        return
    raw = (message.text or "").strip()
    if not raw.isdigit():
        await message.answer(
            "❌ Faqat raqamdan iborat Telegram ID yuboring!",
            reply_markup=cancel_state_kb("sa:admins"),
        )
        return
    await state.clear()
    new_id = int(raw)
    await User.set_superadmin(new_id, True)
    invalidate_superadmin_cache()
    text, kb = await _render_admins_list()
    await message.answer(
        f"✅ <code>{new_id}</code> Yordamchi Admin sifatida qo'shildi!\n\n" + text,
        reply_markup=kb,
        parse_mode="HTML",
    )



# ==================== PENALTIES (BAN / MUTE / WARNINGS) MANAGER ====================
