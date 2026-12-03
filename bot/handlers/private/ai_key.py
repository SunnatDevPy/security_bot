"""Gemini API key settings (super-admin)."""
from aiogram import F
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.keyboards.inline import ai_settings_kb, cancel_state_kb
from bot.utils.ai_moderator import (
    AI_MODEL,
    get_active_gemini_keys,
    invalidate_ai_key_cache,
    parse_api_keys,
)
from bot.utils.filters import has_admin_perm
from db.models.model import BotSetting
from bot.handlers.private.common import PanelStates, router


@router.callback_query(F.data == "sa:ai")
async def cb_sa_ai(call: CallbackQuery, state: FSMContext):
    await state.clear()
    if not await has_admin_perm(call.from_user.id, "manage_ai_keys"):
        await call.answer("❌ AI kalitlarini boshqarishga ruxsatingiz yo'q!", show_alert=True)
        return
    await call.answer()
    keys = await get_active_gemini_keys()
    if keys:
        masked_lines = "\n".join(
            f"   {idx}. <code>{k[:6]}...{k[-4:]}</code>" for idx, k in enumerate(keys, 1)
        )
        key_status = f"<b>{len(keys)} ta faol kalit (avto-almashinuv):</b>\n{masked_lines}"
    else:
        key_status = "<b>Kiritilmagan</b>"
    text = (
        f"🤖 <b>Gemini AI Aqlli Moderatsiya ({AI_MODEL})</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🔑 API Kalit holati: {key_status}\n\n"
        "AI yoqilganda bot oddiy kalit-so'zlardan tashqari gapning <b>kontekstini</b> ham tushunadi:\n"
        "• Yashirin vakansiya va ish so'rash e'lonlari\n"
        "• Narsa sotish, narx aytish va buyurtma (zakaz) yig'ish\n"
        "• Harflarni buzib yozilgan haqoratlar\n\n"
        "<i>Bepul kalit olish: aistudio.google.com/apikey</i>"
    )
    await call.message.edit_text(
        text, reply_markup=ai_settings_kb(bool(keys)), parse_mode="HTML"
    )


@router.callback_query(F.data == "sa:set_ai_key")
async def cb_sa_set_ai_key(call: CallbackQuery, state: FSMContext):
    if not await has_admin_perm(call.from_user.id, "manage_ai_keys"):
        await call.answer("❌ Ruxsat yo'q!", show_alert=True)
        return
    await call.answer()
    await state.set_state(PanelStates.waiting_gemini_key)
    await call.message.edit_text(
        "🔑 <b>Gemini API kalit(lar)ini yuboring:</b>\n\n"
        "Bir nechta kalitni vergul yoki yangi qator bilan yuborsangiz, bot ularni avtomatik navbatma-navbat almashtirib ishlatadi.\n"
        "<i>Masalan:</i> <code>AQ.Ab8..., AQ.Ab8...</code>",
        reply_markup=cancel_state_kb("sa:ai"),
        parse_mode="HTML",
    )


@router.message(PanelStates.waiting_gemini_key)
async def msg_sa_set_ai_key(message: Message, state: FSMContext):
    if not await has_admin_perm(message.from_user.id, "manage_ai_keys"):
        await state.clear()
        return
    keys = parse_api_keys(message.text or "")
    try:
        await message.delete()
    except Exception:
        pass
    if not keys:
        await message.answer(
            "❌ API kalit noto'g'ri ko'rinmoqda, qaytadan yuboring.",
            reply_markup=cancel_state_kb("sa:ai"),
        )
        return
    await state.clear()
    await BotSetting.set_value("GEMINI_API_KEY", ",".join(keys))
    invalidate_ai_key_cache()
    await message.answer(
        f"✅ <b>{len(keys)} ta Gemini API kaliti saqlandi va AI moderatsiya ishga tushdi!</b>",
        reply_markup=ai_settings_kb(True),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "sa:clear_ai_key")
async def cb_sa_clear_ai_key(call: CallbackQuery):
    if not await has_admin_perm(call.from_user.id, "manage_ai_keys"):
        await call.answer("❌ Ruxsat yo'q!", show_alert=True)
        return
    await BotSetting.set_value("GEMINI_API_KEY", "")
    invalidate_ai_key_cache()
    await call.answer("🗑 API kalit o'chirildi")
    await call.message.edit_text(
        "🤖 <b>Gemini AI o'chirildi (faqat tezkor kalit-so'z filtri ishlaydi).</b>",
        reply_markup=ai_settings_kb(False),
        parse_mode="HTML",
    )


# ==================== OWNER-ONLY ADMINS & PERMISSIONS MANAGEMENT ====================
