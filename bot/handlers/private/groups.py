"""'My groups' list and the per-group settings panel."""
import html
import time

from aiogram import Bot, F
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.keyboards.inline import (
    ai_request_decision_kb,
    ai_request_prompt_kb,
    cancel_state_kb,
    group_filters_kb,
    group_period_stats_kb,
    group_punish_kb,
    group_settings_kb,
    groups_list_kb,
    sa_ai_package_kb,
    sa_leave_confirm_kb,
)
from bot.utils.filters import (
    can_manage_group,
    can_view_group,
    format_duration_uz,
    get_bot_username,
    has_admin_perm,
    invalidate_admin_cache,
    invalidate_group_cache,
    is_global_anti_flood_enabled,
    is_owner,
    is_superadmin,
    notify_group_disconnected,
    sync_group_admins,
)
from config import conf
from db.models.model import BadWord, Group, GroupAdmin, GroupWarning, User
from bot.handlers.private.common import (
    MUTE_MINUTES_CYCLE,
    PanelStates,
    PUNISH_MODE_CYCLE,
    WARN_LIMIT_CYCLE,
    _ai_req_cooldown,
    _group_settings_text,
    _nav_origin,
    router,
)
from bot.handlers.private.stats import _build_period_report_text


@router.callback_query(F.data.startswith("my_groups:"))
async def cb_my_groups(call: CallbackQuery, bot: Bot, state: FSMContext):
    await state.clear()
    await call.answer()
    _nav_origin[call.from_user.id] = "my"
    page = int(call.data.split(":")[1])
    groups = await Group.get_for_admin(call.from_user.id)
    bot_uname = await get_bot_username(bot)

    if not groups:
        text = (
            "📋 <b>Guruh va kanallarim</b>\n\n"
            "Hozircha siz boshqaradigan ulangan guruh yoki kanallar topilmadi.\n\n"
            "💡 <i>Quyidagi tugmalar orqali botni guruh yoki kanalingizga Admin qilib qo'shing!</i>"
        )
    else:
        text = (
            "📋 <b>Guruh va kanallarim</b>\n\n"
            "🛡 Faol  |  ⚠️ Admin huquqi kerak  |  ⏸ To'xtatilgan\n"
            "👥 Guruh  |  📢 Kanal\n\n"
            "👇 <i>Sozlamalar va statistikani ko'rish uchun tanlang:</i>"
        )
    await call.message.edit_text(
        text,
        reply_markup=groups_list_kb(groups, bot_uname, page=page, prefix="my_groups"),
        parse_mode="HTML",
    )


async def _refresh_group_panel(call: CallbackQuery, chat_id: int):
    group = await Group.get(chat_id)
    if group is None:
        await call.answer("Topilmadi", show_alert=True)
        return
    g_words = await BadWord.get_list(chat_id)
    global_words = await BadWord.get_list(None)
    pen_list = await GroupWarning.get_penalized(chat_id, "all")
    viewer_super = await has_admin_perm(call.from_user.id, "manage_ai_access")
    g_flood = await is_global_anti_flood_enabled()
    origin = _nav_origin.get(call.from_user.id, "my")
    try:
        await call.message.edit_text(
            await _group_settings_text(group, len(g_words)),
            reply_markup=group_settings_kb(
                group,
                len(g_words),
                viewer_is_super=viewer_super,
                penalties_count=len(pen_list),
                global_words_count=len(global_words),
                global_flood_enabled=g_flood,
                viewer_is_owner=is_owner(call.from_user.id),
                back_origin=origin,
            ),
            parse_mode="HTML",
        )
    except Exception:
        pass


async def _render_filters_panel(call: CallbackQuery, chat_id: int):
    group = await Group.get(chat_id)
    if group is None:
        return
    g_flood = await is_global_anti_flood_enabled()
    title = html.escape(group.title)
    text = (
        f"🎛 <b>Filtrlar sozlamasi — {title}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "• <b>Reklama / Link</b> — ssilka va boshqa kanal forwardlarini o'chiradi (@username chaqirishga tegmaydi)\n"
        "• <b>Vakansiya / Xizmat</b> — ish e'lonlari, portfolio va xizmat takliflarini o'chiradi\n"
        "• <b>Sotuv / Buyurtma</b> — narsa/akkaunt sotish, telefonli e'lon va zakazlarni o'chiradi\n"
        "• <b>Og'ir / Bo'g'im / Yengil</b> — so'kinish darajalarini alohida boshqaradi\n\n"
        "👇 <i>Kerakli filtrni bosing (✅ Yoqiq / ❌ O'chiq):</i>"
    )
    try:
        await call.message.edit_text(
            text,
            reply_markup=group_filters_kb(group, global_flood_enabled=g_flood),
            parse_mode="HTML",
        )
    except Exception:
        pass


async def _render_punish_panel(call: CallbackQuery, chat_id: int):
    group = await Group.get(chat_id)
    if group is None:
        return
    title = html.escape(group.title)
    mode = getattr(group, "punish_mode", "mute_ban")
    if mode == "delete_only":
        desc = "🗑 <b>Oddiy o'chirish:</b> Faqat xabar o'chiriladi, Mute yoki Ban qilinmaydi."
    elif mode == "mute_only" or not group.ban_after_mutes:
        desc = (
            f"🔇 <b>Faqat Mute:</b> {group.warn_limit} ta ogohlantirishdan so'ng "
            f"<b>{format_duration_uz(group.mute_minutes)}</b> yozishdan cheklanadi (guruhdan chiqarilmaydi)."
        )
    else:
        desc = (
            f"⚖️ <b>Mute ➡️ Ban:</b> {group.warn_limit} ta ogohlantirishdan so'ng "
            f"<b>{format_duration_uz(group.mute_minutes)} Mute</b> qilinadi (2 marta Mute ➡️ 3-safar Ban)."
        )
    text = (
        f"⚖️ <b>Jazo va Ogohlantirish — {title}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"{desc}\n\n"
        "• <b>Shaxsiyga (DM)</b> — ogohlantirishni guruhni to'ldirmasdan qoidabuzarning lichkasiga yuboradi.\n"
        "• <b>Adminni tekshirish (Test)</b> — yoqilsa, guruh adminlari yozgan e'lonlarni ham sinov uchun o'chiradi.\n\n"
        "👇 <i>O'zgartirish uchun kerakli tugmani bosing:</i>"
    )
    try:
        await call.message.edit_text(
            text, reply_markup=group_punish_kb(group), parse_mode="HTML"
        )
    except Exception:
        pass


async def _render_ai_package_panel(call: CallbackQuery, chat_id: int):
    group = await Group.get(chat_id)
    if group is None:
        return
    g_title = html.escape(group.title)
    q_lim = getattr(group, "ai_quota_limit", None)
    q_used = getattr(group, "ai_quota_used", 0) or 0
    if group.ai_allowed:
        if q_lim is not None:
            rem = max(0, q_lim - q_used)
            st_str = f"✅ <b>Faol (Paket)</b> — qoldiq: <b>{rem:,}</b> / {q_lim:,} (sarflandi: {q_used:,})"
        else:
            st_str = "✅ <b>Faol (♾ Cheksiz)</b>"
        if not group.ai_enabled:
            st_str += " <i>(vaqtincha pauzada)</i>"
    else:
        if q_lim is not None and q_used >= q_lim:
            st_str = f"📦 <b>Paket yakunlangan</b> ({q_used:,} / {q_lim:,})"
        else:
            st_str = "🔒 <b>Yopiq</b>"
    try:
        await call.message.edit_text(
            f"👑 <b>AI Paket va Ruxsat Boshqaruvi</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📌 <b>Guruh:</b> {g_title} (<code>{chat_id}</code>)\n"
            f"🤖 <b>Holat:</b> {st_str}\n\n"
            "💡 <i>Paket limitiga yetganda AI o'zi avtomatik to'xtaydi va sizga hamda guruh egasiga xabar yuboradi:</i>",
            reply_markup=sa_ai_package_kb(group),
            parse_mode="HTML",
        )
    except Exception:
        pass


_GROUP_READ_ACTIONS = frozenset({"open", "tab_flt", "tab_pun", "pstat"})


@router.callback_query(F.data.startswith("grp:"))
async def cb_group_actions(call: CallbackQuery, bot: Bot, state: FSMContext):
    await state.clear()
    parts = call.data.split(":")
    action = parts[1]
    chat_id = int(parts[2])

    # Read-only views: sub-admins with `view_all_groups` may look but not change.
    # `sa_*` actions carry their own Owner / manage_ai_access checks below.
    if action in _GROUP_READ_ACTIONS:
        allowed = await can_view_group(bot, chat_id, call.from_user.id)
    elif action.startswith("sa_"):
        allowed = await is_superadmin(call.from_user.id)
    else:
        allowed = await can_manage_group(bot, chat_id, call.from_user.id)
    if not allowed:
        await call.answer("❌ Siz bu guruh/kanalda admin emassiz!", show_alert=True)
        return

    group = await Group.get(chat_id)
    if group is None:
        await call.answer("Ma'lumot topilmadi.", show_alert=True)
        return

    if getattr(group, "is_ignored", False) and not is_owner(call.from_user.id):
        await call.answer(
            "🚫 Ushbu guruh bot ma'muriyati tomonidan uzilgan!",
            show_alert=True,
        )
        return

    if action == "open":
        if len(parts) > 3 and parts[3] in ("sa", "my"):
            _nav_origin[call.from_user.id] = parts[3]
        await call.answer()
        await _refresh_group_panel(call, chat_id)

    elif action == "tab_flt":
        await call.answer()
        await _render_filters_panel(call, chat_id)

    elif action == "tab_pun":
        await call.answer()
        await _render_punish_panel(call, chat_id)

    elif action == "pstat":
        period = parts[3] if len(parts) > 3 else "today"
        await call.answer()
        viewer_super = await has_admin_perm(call.from_user.id, "view_stats")
        text = await _build_period_report_text(
            bot,
            [group],
            period=period,
            single_group=group,
            include_ai_details=viewer_super,
        )
        try:
            await call.message.edit_text(
                text,
                reply_markup=group_period_stats_kb(chat_id, period),
                parse_mode="HTML",
            )
        except Exception:
            pass

    elif action == "sa_ignore":
        if not is_owner(call.from_user.id):
            await call.answer("❌ Bu funksiya faqat Asosiy Super-Admin uchun!", show_alert=True)
            return
        new_ign = not bool(getattr(group, "is_ignored", False))
        updates = {"is_ignored": new_ign}
        if new_ign:
            updates["is_active"] = False
        else:
            updates["is_active"] = True
        await Group.update_fields(chat_id, **updates)
        invalidate_group_cache(chat_id)
        if new_ign:
            await notify_group_disconnected(
                bot,
                chat_id=chat_id,
                group_title=group.title,
                post_in_group_before_leave=False,
                is_channel=(group.chat_type == "channel"),
            )
        await call.answer(
            "🚫 Guruh uzildi — guruh egasiga xabar yuborildi!"
            if new_ign
            else "✅ Guruh qayta faollashtirildi!"
        )
        await _refresh_group_panel(call, chat_id)

    elif action == "sa_leave_ask":
        if not is_owner(call.from_user.id):
            await call.answer("❌ Bu funksiya faqat Asosiy Super-Admin uchun!", show_alert=True)
            return
        await call.answer()
        g_title = html.escape(group.title)
        await call.message.edit_text(
            f"🔌 <b>Botni guruhdan chiqarish / uzish</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📌 <b>Guruh:</b> {g_title} (<code>{chat_id}</code>)\n\n"
            "• <b>E'tiborsiz (Ignore) qilish</b> — bot guruhdan chiqib ketadi va qayta qo'shishsa ham u guruhga umuman javob bermaydi.\n"
            "• <b>Bazadan o'chirish</b> — bot guruhdan chiqadi va bu guruh barcha ro'yxatlardan tozalanadi.",
            reply_markup=sa_leave_confirm_kb(chat_id),
            parse_mode="HTML",
        )

    elif action == "sa_leave_do":
        if not is_owner(call.from_user.id):
            await call.answer("❌ Bu funksiya faqat Asosiy Super-Admin uchun!", show_alert=True)
            return
        mode = parts[3] if len(parts) > 3 else "ignore"
        g_title = html.escape(group.title)
        await notify_group_disconnected(
            bot,
            chat_id=chat_id,
            group_title=group.title,
            post_in_group_before_leave=True,
            is_channel=(group.chat_type == "channel"),
        )
        try:
            await bot.leave_chat(chat_id)
        except Exception:
            pass
        invalidate_group_cache(chat_id)
        invalidate_admin_cache(chat_id)

        if mode == "delete":
            await Group.delete_cascade(chat_id)
            await call.answer("🗑 Bot guruhdan chiqdi va bazadan o'chirildi!")
            groups = await Group.get_all()
            bot_uname = await get_bot_username(bot)
            await call.message.edit_text(
                f"✅ «<b>{g_title}</b>» guruhidan chiqildi va bazadan o'chirildi.\n\n"
                f"🌐 <b>Barcha ulangan guruh va kanallar ({len(groups)} ta)</b>",
                reply_markup=groups_list_kb(groups, bot_uname, page=0, prefix="sa_groups"),
                parse_mode="HTML",
            )
        else:
            await Group.update_fields(
                chat_id, is_ignored=True, is_active=False, is_bot_admin=False
            )
            invalidate_group_cache(chat_id)
            await call.answer("🔌 Bot guruhdan chiqdi va Ignore rejimi yoqildi!")
            await _refresh_group_panel(call, chat_id)

    elif action == "ai_locked":
        await call.answer()
        g_title = html.escape(group.title)
        await call.message.edit_text(
            f"🤖 <b>AI Aqlli Tahlil — {g_title}</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "🔒 Ushbu guruh uchun <b>Gemini AI</b> hali faollashtirilmagan.\n\n"
            "AI yoqilganda bot oddiy kalit-so'zlardan tashqari gapning <b>ma'nosini</b> ham tushunadi:\n"
            "• Yashirin vakansiya, rezyume va xizmat/portfolio e'lonlari\n"
            "• Sotuv, narx va buyurtma yig'ish postlari\n"
            "• Oddiy suhbat va savollarga tegmaydi!\n\n"
            "👇 <i>AI tahlilni yoqtirish uchun bot rahbariga so'rov yuboring:</i>",
            reply_markup=ai_request_prompt_kb(chat_id),
            parse_mode="HTML",
        )

    elif action == "ai_req_send":
        if group.ai_allowed:
            await call.answer("✅ Bu guruhda AI allaqachon yoqilgan!", show_alert=True)
            await _refresh_group_panel(call, chat_id)
            return
        now_m = time.monotonic()
        req_key = (chat_id, call.from_user.id)
        if now_m - _ai_req_cooldown.get(req_key, 0.0) < 60.0:
            await call.answer(
                "⏳ So'rovingiz allaqachon yuborilgan, javobni kuting!",
                show_alert=True,
            )
            return
        _ai_req_cooldown[req_key] = now_m

        u = call.from_user
        uname = f"@{html.escape(u.username)}" if u.username else "username yo'q"
        g_title = html.escape(group.title)
        req_text = (
            "📩 <b>Yangi AI Tahlil yoqish so'rovi!</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"👥 <b>Guruh:</b> {g_title}\n"
            f"🆔 <b>Chat ID:</b> <code>{chat_id}</code>\n"
            f"👤 <b>Guruh rahbari/admini:</b> {html.escape(u.full_name or str(u.id))} ({uname})\n"
            f"🆔 <b>User ID:</b> <code>{u.id}</code>\n\n"
            "👇 <i>Ushbu guruhga AI Tahlil ruxsatini berasizmi?</i>"
        )
        recipients: set[int] = set()
        if conf.bot.OWNER_ID:
            recipients.add(conf.bot.OWNER_ID)
        for admin_id in conf.bot.ADMINS:
            if await has_admin_perm(admin_id, "manage_ai_access"):
                recipients.add(admin_id)
        for db_adm in await User.get_superadmins():
            if await has_admin_perm(db_adm.id, "manage_ai_access"):
                recipients.add(db_adm.id)

        sent_any = False
        for rid in recipients:
            try:
                await bot.send_message(
                    chat_id=rid,
                    text=req_text,
                    reply_markup=ai_request_decision_kb(chat_id, u.id),
                    parse_mode="HTML",
                )
                sent_any = True
            except Exception:
                pass

        if sent_any:
            await call.answer("✅ So'rovingiz bot rahbariga yuborildi!", show_alert=True)
            await call.message.edit_text(
                f"✅ <b>So'rov yuborildi!</b>\n\n"
                f"«<b>{g_title}</b>» guruhi uchun 🤖 AI Tahlil yoqish so'rovingiz bot rahbariga yetkazildi.\n"
                "Tasdiqlangach sizga shu bot orqali xabar keladi.",
                reply_markup=cancel_state_kb(f"grp:open:{chat_id}"),
                parse_mode="HTML",
            )
        else:
            await call.answer(
                "⚠️ Bot rahbariga xabar yuborib bo'lmadi, keyinroq urinib ko'ring.",
                show_alert=True,
            )

    elif action in ("sa_ai_menu", "sa_ai_allow"):
        if not await has_admin_perm(call.from_user.id, "manage_ai_access"):
            await call.answer("❌ AI ruxsatini faqat Asosiy Super-Admin boshqara oladi!", show_alert=True)
            return
        await call.answer()
        await _render_ai_package_panel(call, chat_id)

    elif action == "sa_pkg_add":
        if not await has_admin_perm(call.from_user.id, "manage_ai_access"):
            await call.answer("❌ Ruxsat yo'q!", show_alert=True)
            return
        amount = int(parts[3])
        updated = await Group.add_ai_quota(chat_id, amount)
        invalidate_group_cache(chat_id)
        total_lim = updated.ai_quota_limit if updated else amount
        await call.answer(f"✅ +{amount:,} ta AI so'rov ulandi!")
        await _notify_client_ai_package(bot, chat_id, group.title, total_lim)
        await _render_ai_package_panel(call, chat_id)

    elif action == "sa_pkg_inf":
        if not await has_admin_perm(call.from_user.id, "manage_ai_access"):
            await call.answer("❌ Ruxsat yo'q!", show_alert=True)
            return
        await Group.set_unlimited_ai(chat_id)
        invalidate_group_cache(chat_id)
        await call.answer("♾ Cheksiz AI yoqildi!")
        await _notify_client_ai_package(bot, chat_id, group.title, None)
        await _render_ai_package_panel(call, chat_id)

    elif action == "sa_pkg_off":
        if not await has_admin_perm(call.from_user.id, "manage_ai_access"):
            await call.answer("❌ Ruxsat yo'q!", show_alert=True)
            return
        await Group.update_fields(chat_id, ai_allowed=False)
        invalidate_group_cache(chat_id)
        await call.answer("🔒 Ushbu guruhdan AI ruxsati yopildi!")
        await _render_ai_package_panel(call, chat_id)

    elif action == "sa_pkg_custom":
        if not await has_admin_perm(call.from_user.id, "manage_ai_access"):
            await call.answer("❌ Ruxsat yo'q!", show_alert=True)
            return
        await call.answer()
        await state.set_state(PanelStates.waiting_ai_quota)
        await state.update_data(quota_chat_id=chat_id)
        await call.message.edit_text(
            f"✍️ <b>«{html.escape(group.title)}» uchun AI so'rovlar sonini kiriting:</b>\n\n"
            "<i>Masalan:</i> <code>10000</code>",
            reply_markup=cancel_state_kb(f"grp:sa_ai_menu:{chat_id}"),
            parse_mode="HTML",
        )

    elif action == "toggle":
        field_name = parts[3]
        view = parts[4] if len(parts) > 4 else "main"
        allowed_fields = {
            "is_active",
            "anti_link",
            "anti_bad_words",
            "anti_obfuscated",
            "anti_mild_words",
            "anti_custom_words",
            "anti_flood",
            "anti_vacancy",
            "anti_sales",
            "anti_video_ad",
            "anti_18plus",
            "ai_enabled",
            "clean_service_msg",
            "anti_sticker",
            "ban_after_mutes",
            "dm_warnings",
            "check_admins",
            "log_deletions",
        }
        if field_name not in allowed_fields:
            await call.answer()
            return
        if field_name == "log_deletions" and not is_owner(call.from_user.id):
            await call.answer("🔒 Faqat bot egasi uchun", show_alert=True)
            return
        if field_name == "ai_enabled" and not group.ai_allowed:
            await call.answer("🔒 AI ruxsati yoqtirilmagan!", show_alert=True)
            return
        new_val = not bool(getattr(group, field_name))
        await Group.update_fields(chat_id, **{field_name: new_val})
        invalidate_group_cache(chat_id)
        await call.answer("✅ Saqlandi")
        if view == "flt":
            await _render_filters_panel(call, chat_id)
        elif view == "pun":
            await _render_punish_panel(call, chat_id)
        elif view == "ai":
            await _render_ai_package_panel(call, chat_id)
        else:
            await _refresh_group_panel(call, chat_id)

    elif action == "cycle_punish":
        cur = getattr(group, "punish_mode", "mute_ban")
        if cur not in PUNISH_MODE_CYCLE:
            cur = "mute_ban" if group.ban_after_mutes else "mute_only"
        next_mode = PUNISH_MODE_CYCLE[(PUNISH_MODE_CYCLE.index(cur) + 1) % len(PUNISH_MODE_CYCLE)]
        await Group.update_fields(
            chat_id,
            punish_mode=next_mode,
            ban_after_mutes=(next_mode == "mute_ban"),
        )
        invalidate_group_cache(chat_id)
        labels = {
            "mute_ban": "🔇 Mute ➡️ 🚫 Ban yoqildi",
            "mute_only": "🔇 Faqat Mute (Ban o'chirildi)",
            "delete_only": "🗑 Oddiy o'chirish (Mute/Ban yo'q)",
        }
        await call.answer(labels[next_mode])
        await _render_punish_panel(call, chat_id)

    elif action == "cycle_warn":
        cur = group.warn_limit
        idx = (WARN_LIMIT_CYCLE.index(cur) + 1) % len(WARN_LIMIT_CYCLE) if cur in WARN_LIMIT_CYCLE else 2
        new_limit = WARN_LIMIT_CYCLE[idx]
        await Group.update_fields(chat_id, warn_limit=new_limit)
        invalidate_group_cache(chat_id)
        await call.answer(f"⚠️ Ogohlantirish limiti: {new_limit} ta")
        await _render_punish_panel(call, chat_id)

    elif action == "cycle_mute":
        cur = group.mute_minutes
        idx = (MUTE_MINUTES_CYCLE.index(cur) + 1) % len(MUTE_MINUTES_CYCLE) if cur in MUTE_MINUTES_CYCLE else 3
        new_mute = MUTE_MINUTES_CYCLE[idx]
        await Group.update_fields(chat_id, mute_minutes=new_mute)
        invalidate_group_cache(chat_id)
        await call.answer(f"⏳ Mute vaqti: {format_duration_uz(new_mute)}")
        await _render_punish_panel(call, chat_id)

    elif action == "ad_contact":
        await call.answer()
        await state.set_state(PanelStates.waiting_ad_contact)
        await state.update_data(ad_chat_id=chat_id)
        cur_ad = getattr(group, "ad_contact", None)
        cur_hint = f"\nHozirgi: <code>{html.escape(cur_ad)}</code>" if cur_ad else ""
        kb_rows = cancel_state_kb(f"grp:open:{chat_id}")
        if cur_ad:
            from aiogram.types import InlineKeyboardButton
            from aiogram.utils.keyboard import InlineKeyboardBuilder

            b = InlineKeyboardBuilder()
            b.row(
                InlineKeyboardButton(
                    text="🗑 Olib tashlash",
                    callback_data=f"grp:clear_ad_contact:{chat_id}",
                )
            )
            b.row(
                InlineKeyboardButton(
                    text="❌ Bekor qilish",
                    callback_data=f"grp:open:{chat_id}",
                )
            )
            kb_rows = b.as_markup()
        await call.message.edit_text(
            "📢 <b>E'lon (vakansiya / sotuv / reklama) bo'yicha murojaat qilinadigan admin username ini yuboring:</b>"
            f"{cur_hint}\n\n"
            "<i>Masalan:</i> <code>@Mobilografiya_production</code>",
            reply_markup=kb_rows,
            parse_mode="HTML",
        )

    elif action == "clear_ad_contact":
        await Group.update_fields(chat_id, ad_contact=None)
        invalidate_group_cache(chat_id)
        await call.answer("🗑 E'lon kontakti olib tashlandi")
        await _refresh_group_panel(call, chat_id)

    elif action == "check":
        info = await sync_group_admins(bot, chat_id, force=True)
        if info.is_bot_admin:
            await call.answer("✅ Admin huquqlari tasdiqlandi!", show_alert=True)
        else:
            await call.answer(
                "⚠️ Kerakli Admin huquqlari hali berilmagan!",
                show_alert=True,
            )
        await _refresh_group_panel(call, chat_id)


@router.message(PanelStates.waiting_ad_contact)
async def msg_set_ad_contact(message: Message, bot: Bot, state: FSMContext):
    data = await state.get_data()
    chat_id = int(data.get("ad_chat_id", 0))
    if not chat_id or not await can_manage_group(bot, chat_id, message.from_user.id):
        await state.clear()
        return

    tokens = (message.text or "").strip().split()
    if not tokens:
        await message.answer(
            "❌ Username matn ko'rinishida yuboring! Masalan: <code>@Mobilografiya_production</code>",
            reply_markup=cancel_state_kb(f"grp:open:{chat_id}"),
            parse_mode="HTML",
        )
        return
    raw = tokens[0]
    if raw.startswith("https://t.me/"):
        raw = "@" + raw[len("https://t.me/"):].strip("/")
    if not raw.startswith("@"):
        raw = "@" + raw.lstrip("@")
    if len(raw) < 4 or len(raw) > 100:
        await message.answer(
            "❌ Noto'g'ri username! Masalan: <code>@Mobilografiya_production</code>",
            reply_markup=cancel_state_kb(f"grp:open:{chat_id}"),
            parse_mode="HTML",
        )
        return

    await state.clear()
    await Group.update_fields(chat_id, ad_contact=raw)
    invalidate_group_cache(chat_id)
    group = await Group.get(chat_id)
    if group:
        g_words = await BadWord.get_list(chat_id)
        global_words = await BadWord.get_list(None)
        pen_list = await GroupWarning.get_penalized(chat_id, "all")
        viewer_super = await has_admin_perm(message.from_user.id, "manage_ai_access")
        g_flood = await is_global_anti_flood_enabled()
        await message.answer(
            f"✅ E'lon bo'yicha murojaat kontakti saqlandi: <b>{html.escape(raw)}</b>\n\n"
            + await _group_settings_text(group, len(g_words)),
            reply_markup=group_settings_kb(
                group,
                len(g_words),
                viewer_is_super=viewer_super,
                penalties_count=len(pen_list),
                global_words_count=len(global_words),
                global_flood_enabled=g_flood,
                viewer_is_owner=is_owner(message.from_user.id),
                back_origin=_nav_origin.get(message.from_user.id, "my"),
            ),
            parse_mode="HTML",
        )


async def _notify_client_ai_package(
    bot: Bot, chat_id: int, group_title: str, total_limit: int | None
) -> None:
    safe_title = html.escape(group_title or "Guruh")
    pkg_desc = (
        f"📦 Paket hajmi: <b>{total_limit:,} ta AI so'rov</b>"
        if total_limit is not None
        else "♾ Paket: <b>Cheksiz AI tahlil</b>"
    )
    msg = (
        f"🎉 <b>«{safe_title}» guruhingiz uchun 🤖 Gemini AI Tahlil yoqildi!</b>\n\n"
        f"{pkg_desc}\n"
        "Bot endi yashirin vakansiya, xizmat va savdo e'lonlarini kontekstdan tushunib avtomatik tozalaydi."
    )
    targets: set[int] = set()
    grp = await Group.get(chat_id)
    if grp and grp.added_by:
        targets.add(grp.added_by)
    targets |= await GroupAdmin.get_ids(chat_id)
    skip_ids = set(conf.bot.ADMINS)
    if conf.bot.OWNER_ID:
        skip_ids.add(conf.bot.OWNER_ID)
    targets -= skip_ids

    for uid in targets:
        if uid <= 0 or uid == 1087968824:
            continue
        try:
            await bot.send_message(chat_id=uid, text=msg, parse_mode="HTML")
        except Exception:
            pass


@router.message(PanelStates.waiting_ai_quota)
async def msg_set_custom_ai_quota(message: Message, bot: Bot, state: FSMContext):
    data = await state.get_data()
    chat_id = int(data.get("quota_chat_id", 0))
    if not chat_id or not await has_admin_perm(message.from_user.id, "manage_ai_access"):
        await state.clear()
        return

    raw = (message.text or "").replace(" ", "").replace(",", "").replace("_", "").strip()
    if not raw.isdigit() or int(raw) <= 0:
        await message.answer(
            "❌ Musbat butun son kiriting! Masalan: <code>10000</code>",
            reply_markup=cancel_state_kb(f"grp:sa_ai_menu:{chat_id}"),
            parse_mode="HTML",
        )
        return

    amount = int(raw)
    await state.clear()
    group = await Group.add_ai_quota(chat_id, amount)
    invalidate_group_cache(chat_id)
    if group:
        await _notify_client_ai_package(bot, chat_id, group.title, group.ai_quota_limit)
        g_words = await BadWord.get_list(chat_id)
        global_words = await BadWord.get_list(None)
        pen_list = await GroupWarning.get_penalized(chat_id, "all")
        g_flood = await is_global_anti_flood_enabled()
        await message.answer(
            f"✅ <b>+{amount:,} ta AI so'rov</b> ulandi! (Jami qoldiq: <b>{group.ai_quota_limit:,}</b>)\n\n"
            + await _group_settings_text(group, len(g_words)),
            reply_markup=group_settings_kb(
                group,
                len(g_words),
                viewer_is_super=True,
                penalties_count=len(pen_list),
                global_words_count=len(global_words),
                global_flood_enabled=g_flood,
                viewer_is_owner=is_owner(message.from_user.id),
                back_origin=_nav_origin.get(message.from_user.id, "my"),
            ),
            parse_mode="HTML",
        )


# ==================== BAD WORDS MANAGEMENT ====================
