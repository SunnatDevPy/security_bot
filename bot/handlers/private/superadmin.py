"""Super-admin panel: groups, stats, join and AI-access decisions."""
import asyncio
import html
import time

from aiogram import Bot, F
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from bot.keyboards.inline import (
    groups_list_kb,
    sa_period_stats_kb,
    sa_stats_kb,
    superadmin_menu_kb,
)
from bot.utils import owner_log
from bot.utils.ai_moderator import AI_MODEL, get_active_gemini_keys
from bot.utils.filters import (
    BASE_BAD_WORDS,
    get_admin_perms_cached,
    get_bot_username,
    has_admin_perm,
    invalidate_admin_cache,
    invalidate_global_flood_cache,
    invalidate_group_cache,
    is_global_anti_flood_enabled,
    is_owner,
    is_superadmin,
    notify_group_disconnected,
)
from config import conf
from db.models.model import (
    BadWord,
    BotSetting,
    Group,
    GroupAdmin,
    GroupDailyStat,
    GroupWarning,
    User,
)
from bot.handlers.private.common import (
    _BOT_STARTED_AT,
    _format_stats_block,
    _format_uptime,
    _get_chat_members_cached,
    _nav_origin,
    router,
)
from bot.handlers.private.stats import _build_period_report_text


async def _sa_menu_payload(viewer_id: int):
    owner_flag = is_owner(viewer_id)
    perms = (
        {
            "view_all_groups": True,
            "manage_all_groups": True,
            "view_stats": True,
            "manage_ai_access": True,
            "manage_global_words": True,
            "manage_global_flood": True,
            "manage_ai_keys": True,
        }
        if owner_flag
        else await get_admin_perms_cached(viewer_id)
    )

    all_chats = await Group.get_all()
    g_words = await BadWord.get_list(None)
    ai_keys = await get_active_gemini_keys()
    g_flood = await is_global_anti_flood_enabled()
    groups_cnt = sum(1 for c in all_chats if c.chat_type != "channel")
    channels_cnt = sum(1 for c in all_chats if c.chat_type == "channel")
    clients_cnt = await GroupAdmin.count_unique_clients()

    header = (
        "👑 <b>Asosiy Super-Admin Boshqaruv Paneli</b>"
        if owner_flag
        else "🛡 <b>Admin Boshqaruv Paneli</b>"
    )
    lines = [
        header,
        "━━━━━━━━━━━━━━━━━━",
        f"👤 Faol mijozlar (adminlar): <b>{clients_cnt}</b> ta",
        f"👥 Ulangan guruhlar: <b>{groups_cnt}</b> ta",
        f"📢 Ulangan kanallar: <b>{channels_cnt}</b> ta",
    ]
    if owner_flag or perms.get("manage_global_flood"):
        lines.append(f"🌊 Global Anti-Flood: <b>{'✅ Yoqiq' if g_flood else '❌ O`chiq'}</b>")
    if owner_flag or perms.get("manage_ai_keys"):
        ai_lbl = f"✅ {len(ai_keys)} ta kalit faol" if ai_keys else "⚙️ Kalit kiritilmagan"
        lines.append(f"🤖 Gemini AI ({AI_MODEL}): <b>{ai_lbl}</b>")
    if owner_flag:
        lines.append(
            f"⚠️ Xatolik xabarlari: <b>{'✅ Yoqiq' if owner_log.alerts_enabled() else '❌ O`chiq'}</b>"
        )
    lines.append("\n👇 <i>Kerakli bo'limni tanlang:</i>")

    kb = superadmin_menu_kb(
        len(all_chats),
        len(g_words),
        bool(ai_keys),
        g_flood,
        perms=perms,
        is_owner_flag=owner_flag,
        alerts_enabled=owner_log.alerts_enabled(),
    )
    return "\n".join(lines), kb


@router.callback_query(F.data == "sa:menu")
async def cb_sa_menu(call: CallbackQuery, state: FSMContext):
    await state.clear()
    if not await is_superadmin(call.from_user.id):
        await call.answer("❌ Faqat Adminlar uchun!", show_alert=True)
        return
    await call.answer()
    text, kb = await _sa_menu_payload(call.from_user.id)
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data == "sa:toggle_flood")
async def cb_sa_toggle_flood(call: CallbackQuery):
    if not await has_admin_perm(call.from_user.id, "manage_global_flood"):
        await call.answer("❌ Bu bo'limga ruxsatingiz yo'q!", show_alert=True)
        return
    current = await is_global_anti_flood_enabled()
    new_state = not current
    await BotSetting.set_value("GLOBAL_ANTI_FLOOD", "1" if new_state else "0")
    # Only the global switch changes; each group's own Anti-Flood choice is kept.
    invalidate_global_flood_cache()
    await call.answer(
        "✅ Global Anti-Flood yoqildi (guruhlar o'z sozlamasi bo'yicha ishlaydi)"
        if new_state
        else "❌ Global Anti-Flood barcha guruhlar uchun o'chirildi!"
    )
    text, kb = await _sa_menu_payload(call.from_user.id)
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data == "sa:toggle_alerts")
async def cb_sa_toggle_alerts(call: CallbackQuery):
    """Owner-only: switch bot / AI error alerts to the Owner's DM on or off."""
    if not is_owner(call.from_user.id):
        await call.answer("🔒 Faqat bot egasi uchun", show_alert=True)
        return
    new_state = not owner_log.alerts_enabled()
    await owner_log.set_alerts_enabled(new_state)
    await call.answer(
        "✅ Bot va AI xatoliklari endi sizga yuboriladi"
        if new_state
        else "❌ Xatolik xabarlari o'chirildi"
    )
    text, kb = await _sa_menu_payload(call.from_user.id)
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.startswith("sa_groups:"))
async def cb_sa_groups(call: CallbackQuery, bot: Bot):
    if not await has_admin_perm(call.from_user.id, "view_all_groups"):
        await call.answer("❌ Barcha guruhlarni ko'rishga ruxsatingiz yo'q!", show_alert=True)
        return
    await call.answer()
    _nav_origin[call.from_user.id] = "sa"
    page = int(call.data.split(":")[1])
    groups = await Group.get_all()
    bot_uname = await get_bot_username(bot)
    text = (
        f"🌐 <b>Barcha ulangan guruh va kanallar ({len(groups)} ta)</b>\n\n"
        "🛡 Faol  |  ⚠️ Huquq kerak  |  ⏸ Pauza  |  🚫 Uzilgan\n"
        "👥 Guruh  |  📢 Kanal"
    )
    await call.message.edit_text(
        text,
        reply_markup=groups_list_kb(groups, bot_uname, page=page, prefix="sa_groups"),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "sa:stats")
async def cb_sa_stats(call: CallbackQuery, bot: Bot):
    if not await has_admin_perm(call.from_user.id, "view_stats"):
        await call.answer("❌ Statistikani ko'rishga ruxsatingiz yo'q!", show_alert=True)
        return
    await call.answer()
    all_chats = await Group.get_all()
    users_count = await User.count_all()
    users_today = await User.count_since(1)
    users_7d = await User.count_since(7)
    clients_count = await GroupAdmin.count_unique_clients()
    db_admins = await User.get_superadmins()
    total_sys_admins = len(set(conf.bot.ADMINS) | {u.id for u in db_admins})

    global_words_cnt, custom_words_cnt = await BadWord.count_by_scope()
    pen_counts = await GroupWarning.get_global_penalty_counts()
    ai_keys = await get_active_gemini_keys()
    g_flood = await is_global_anti_flood_enabled()

    today_stats = await GroupDailyStat.get_summary(days=1)
    all_stats = await GroupDailyStat.get_summary(days=None)
    t_msg = sum(v["messages_total"] for v in today_stats.values())
    t_req = sum(v["ai_requests"] for v in today_stats.values())
    t_ai_c = sum(v["ai_caught"] for v in today_stats.values())
    t_429 = sum(v["ai_429"] for v in today_stats.values())
    a_msg = sum(v["messages_total"] for v in all_stats.values())
    a_req = sum(v["ai_requests"] for v in all_stats.values())
    a_cache = sum(v["ai_cached"] for v in all_stats.values())
    a_ai_c = sum(v["ai_caught"] for v in all_stats.values())

    sem = asyncio.Semaphore(10)

    async def _count(cid: int) -> int:
        async with sem:
            return await _get_chat_members_cached(bot, cid)

    total_reach = sum(await asyncio.gather(*(_count(c.chat_id) for c in all_chats)))

    groups_only = [c for c in all_chats if c.chat_type != "channel"]
    channels_only = [c for c in all_chats if c.chat_type == "channel"]
    active_chats = sum(1 for c in all_chats if c.is_active and c.is_bot_admin)
    paused_chats = sum(1 for c in all_chats if not c.is_active)
    no_admin_chats = sum(1 for c in all_chats if c.is_active and not c.is_bot_admin)
    ai_allowed_chats = sum(1 for c in all_chats if c.ai_allowed)

    uptime_str = _format_uptime(time.monotonic() - _BOT_STARTED_AT)

    text = (
        "📊 <b>To'liq Tizim Statistikasi</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "👥 <b>Foydalanuvchilar va Auditoriya:</b>\n"
        f"  ├ 👤 Bot bazasidagi userlar: <b>{users_count:,}</b> ta\n"
        f"  ├ 🆕 Yangi userlar: Bugun <b>+{users_today}</b> | 7 kun <b>+{users_7d}</b>\n"
        f"  ├ 🧑‍💼 Faol mijozlar (guruh adminlari): <b>{clients_count}</b> ta\n"
        f"  ├ 👮‍♂️ Tizim adminlari: <b>{total_sys_admins}</b> ta\n"
        f"  └ 🌍 Guruh/kanallardagi jami a'zolar: <b>{total_reach:,}</b> ta\n\n"
        "🏘 <b>Ulangan Guruh va Kanallar:</b>\n"
        f"  ├ 👥 Guruhlar: <b>{len(groups_only)}</b> | 📢 Kanallar: <b>{len(channels_only)}</b>\n"
        f"  ├ ✅ Faol: <b>{active_chats}</b> | ⏸ Pauza: <b>{paused_chats}</b> | ⚠️ Huquq kerak: <b>{no_admin_chats}</b>\n"
        f"  └ 🤖 AI (VIP): <b>{ai_allowed_chats}</b> | 🔒 Oddiy filtr: <b>{len(all_chats) - ai_allowed_chats}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"{_format_stats_block(all_chats)}\n"
        f"  ├ 🚫 Hozir blokda (Ban): <b>{pen_counts['banned']}</b> ta\n"
        f"  ├ 🔇 Hozir faol Mute da: <b>{pen_counts['active_muted']}</b> ta\n"
        f"  └ ⚠️ Ogohlantirish olganlar: <b>{pen_counts['warned']}</b> ta\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "🤖 <b>AI va Xabar Telemetriyasi:</b>\n"
        f"  ├ 📅 Bugun: 📨 <b>{t_msg}</b> | 🤖 So'rov: <b>{t_req}</b> | 🎯 Ushladi: <b>{t_ai_c}</b> | ⚠️ 429: <b>{t_429}</b>\n"
        f"  ├ ♾ Jami: 📨 <b>{a_msg}</b> | 🤖 So'rov: <b>{a_req}</b> | 🎯 Ushladi: <b>{a_ai_c}</b> | 💾 Kesh: <b>{a_cache}</b>\n"
        f"  └ 🔑 AI kalitlar: <b>{len(ai_keys)}</b> ta ({AI_MODEL})\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"📚 <b>Lug'at:</b> <b>{len(BASE_BAD_WORDS)}</b> bazaviy + <b>{global_words_cnt}</b> global + <b>{custom_words_cnt}</b> guruh so'zi\n"
        f"🌊 <b>Global Anti-Flood:</b> {'✅ Yoqiq' if g_flood else '❌ O`chiq'}  |  ⏱ <b>Ish vaqti:</b> {uptime_str}"
    )
    try:
        await call.message.edit_text(
            text,
            reply_markup=sa_stats_kb(),
            parse_mode="HTML",
        )
    except Exception:
        pass


@router.callback_query(F.data.startswith("sa:gstat:"))
async def cb_sa_group_period_stats(call: CallbackQuery, bot: Bot):
    if not await has_admin_perm(call.from_user.id, "view_stats"):
        await call.answer("❌ Hisobotni ko'rishga ruxsatingiz yo'q!", show_alert=True)
        return
    await call.answer()
    parts = call.data.split(":")
    selected_cid = int(parts[2])
    period = parts[3] if len(parts) > 3 else "today"

    all_groups = await Group.get_all()
    single = None
    if selected_cid != 0:
        single = await Group.get(selected_cid)
        if single is None:
            selected_cid = 0

    text = await _build_period_report_text(
        bot,
        all_groups,
        period=period,
        single_group=single,
        include_ai_details=True,
    )
    try:
        await call.message.edit_text(
            text,
            reply_markup=sa_period_stats_kb(all_groups, selected_cid, period),
            parse_mode="HTML",
        )
    except Exception:
        pass


@router.callback_query(F.data.startswith("sa:ai_report:"))
async def cb_sa_ai_report(call: CallbackQuery, bot: Bot):
    days_arg = int(call.data.split(":")[2])
    period = {1: "today", 7: "7d", 0: "all"}.get(days_arg, "today")
    if not await has_admin_perm(call.from_user.id, "view_stats"):
        await call.answer("❌ Hisobotni ko'rishga ruxsatingiz yo'q!", show_alert=True)
        return
    await call.answer()
    all_groups = await Group.get_all()
    text = await _build_period_report_text(
        bot, all_groups, period=period, single_group=None, include_ai_details=True
    )
    try:
        await call.message.edit_text(
            text,
            reply_markup=sa_period_stats_kb(all_groups, 0, period),
            parse_mode="HTML",
        )
    except Exception:
        pass


@router.callback_query(F.data.startswith("sa:join_dec:"))
async def cb_sa_join_decision(call: CallbackQuery, bot: Bot):
    if not is_owner(call.from_user.id):
        await call.answer("❌ Faqat Asosiy Super-Admin uchun!", show_alert=True)
        return
    parts = call.data.split(":")
    decision = parts[2]
    chat_id = int(parts[3])
    adder_id = int(parts[4]) if len(parts) > 4 else 0

    group = await Group.get(chat_id)
    raw_title = group.title if group else str(chat_id)
    g_title = html.escape(raw_title)

    if decision == "ok":
        if group:
            await Group.update_fields(chat_id, is_ignored=False, is_active=True)
            invalidate_group_cache(chat_id)
        await call.answer("✅ Guruh tasdiqlandi!")
        from aiogram.types import InlineKeyboardButton
        from aiogram.utils.keyboard import InlineKeyboardBuilder

        b = InlineKeyboardBuilder()
        b.row(
            InlineKeyboardButton(
                text="⚙️ Guruh sozlamalarini ochish",
                callback_data=f"grp:open:{chat_id}:sa",
            )
        )
        try:
            await call.message.edit_text(
                f"✅ <b>Tasdiqlandi!</b>\n\n"
                f"📌 <b>{g_title}</b> (<code>{chat_id}</code>) faol holatda qoldirildi.",
                reply_markup=b.as_markup(),
                parse_mode="HTML",
            )
        except Exception:
            pass
        if adder_id and adder_id != conf.bot.OWNER_ID:
            try:
                await bot.send_message(
                    chat_id=adder_id,
                    text=(
                        f"✅ <b>«{g_title}»</b> guruhingiz bot ma'muriyati tomonidan "
                        "tasdiqlandi va himoya faol ishlamoqda!"
                    ),
                    parse_mode="HTML",
                )
            except Exception:
                pass
    else:
        extra = {adder_id} if adder_id else set()
        dm_sent = await notify_group_disconnected(
            bot,
            chat_id=chat_id,
            group_title=raw_title,
            extra_user_ids=extra,
            post_in_group_before_leave=True,
            is_channel=bool(group and group.chat_type == "channel"),
        )
        try:
            await bot.leave_chat(chat_id)
        except Exception:
            pass
        if group:
            await Group.update_fields(
                chat_id, is_ignored=True, is_active=False, is_bot_admin=False
            )
        invalidate_group_cache(chat_id)
        invalidate_admin_cache(chat_id)
        await call.answer("🔌 Guruh uzildi va egasiga xabar yuborildi!")
        dm_note = (
            f"📩 Guruh admini lichkasiga xabar yuborildi ({dm_sent} ta)."
            if dm_sent > 0
            else "📩 Guruh admini botga /start bosmagani uchun guruh ichida ogohlantirilib chiqib ketildi."
        )
        try:
            await call.message.edit_text(
                f"🔌 <b>Uzildi!</b>\n\n"
                f"📌 <b>{g_title}</b> (<code>{chat_id}</code>) botdan uzildi va Ignore yoqildi.\n"
                f"{dm_note}",
                parse_mode="HTML",
            )
        except Exception:
            pass


@router.callback_query(F.data.startswith("sa:ai_req:"))
async def cb_sa_ai_req_decision(call: CallbackQuery, bot: Bot):
    if not await has_admin_perm(call.from_user.id, "manage_ai_access"):
        await call.answer("❌ AI ruxsatini faqat Asosiy Super-Admin tasdiqlay oladi!", show_alert=True)
        return
    parts = call.data.split(":")
    decision = parts[2]
    chat_id = int(parts[3])
    requester_id = int(parts[4])

    group = await Group.get(chat_id)
    g_title = html.escape(group.title if group else str(chat_id))

    if decision in ("ok", "pkg10k"):
        if decision == "pkg10k":
            updated = await Group.add_ai_quota(chat_id, 10000)
            total_lim = updated.ai_quota_limit if updated else 10000
            pkg_label = f"📦 <b>{total_lim:,} ta so'rov</b> paketi bilan"
        else:
            await Group.set_unlimited_ai(chat_id)
            total_lim = None
            pkg_label = "♾ <b>Cheksiz</b> rejimda"
        invalidate_group_cache(chat_id)
        await call.answer("✅ AI ruxsati tasdiqlandi!")
        try:
            await call.message.edit_text(
                f"✅ <b>Tasdiqlandi!</b>\n\n"
                f"👥 <b>{g_title}</b> (<code>{chat_id}</code>) uchun 🤖 Gemini AI Tahlil {pkg_label} yoqildi.",
                parse_mode="HTML",
            )
        except Exception:
            pass
        pkg_dm = (
            f"\n📦 Ajratilgan paket: <b>{total_lim:,} ta AI so'rov</b>"
            if total_lim is not None
            else "\n♾ Rejim: <b>Cheksiz</b>"
        )
        try:
            await bot.send_message(
                chat_id=requester_id,
                text=(
                    f"🎉 <b>Tabriklaymiz!</b>\n\n"
                    f"«<b>{g_title}</b>» guruhingiz uchun 🤖 <b>Gemini AI Tahlil</b> ruxsati "
                    f"bot rahbari tomonidan tasdiqlandi va avtomatik yoqildi!{pkg_dm}"
                ),
                parse_mode="HTML",
            )
        except Exception:
            pass
    else:
        await call.answer("❌ So'rov rad etildi")
        try:
            await call.message.edit_text(
                f"❌ <b>Rad etildi</b>\n\n"
                f"👥 <b>{g_title}</b> (<code>{chat_id}</code>) uchun AI so'rovi rad etildi.",
                parse_mode="HTML",
            )
        except Exception:
            pass
        try:
            await bot.send_message(
                chat_id=requester_id,
                text=(
                    f"❌ «<b>{g_title}</b>» guruhi uchun AI Tahlil so'rovingiz hozircha rad etildi.\n"
                    "Batafsil ma'lumot uchun bot rahbari bilan bog'lanishingiz mumkin."
                ),
                parse_mode="HTML",
            )
        except Exception:
            pass


# ==================== GEMINI AI KEY SETTINGS ====================
