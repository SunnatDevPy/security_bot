import asyncio
from datetime import datetime, timedelta
import html
import re
import time

from aiogram import Bot, F, Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from bot.handlers.group_commands import FULL_PERMISSIONS
from bot.keyboards.inline import (
    admin_perms_kb,
    ai_report_kb,
    ai_request_decision_kb,
    ai_request_prompt_kb,
    ai_settings_kb,
    back_home_kb,
    cancel_state_kb,
    group_filters_kb,
    group_period_stats_kb,
    group_punish_kb,
    group_settings_kb,
    groups_list_kb,
    main_menu_kb,
    my_period_stats_kb,
    penalties_list_kb,
    sa_ai_package_kb,
    sa_leave_confirm_kb,
    sa_period_stats_kb,
    sa_stats_kb,
    superadmin_menu_kb,
    superadmins_list_kb,
    words_manager_kb,
)
from bot.utils.ai_moderator import (
    AI_MODEL,
    get_active_gemini_key,
    get_active_gemini_keys,
    invalidate_ai_key_cache,
    parse_api_keys,
)
from bot.utils.filters import (
    BASE_BAD_WORDS,
    can_manage_group,
    can_view_group,
    format_duration_uz,
    get_admin_perms_cached,
    get_bot_username,
    has_admin_perm,
    invalidate_admin_cache,
    invalidate_admin_perms_cache,
    invalidate_global_flood_cache,
    invalidate_group_cache,
    invalidate_superadmin_cache,
    invalidate_word_cache,
    is_global_anti_flood_enabled,
    is_owner,
    is_superadmin,
    notify_group_disconnected,
    sync_group_admins,
)
from config import conf
from db.models.model import (
    TASHKENT_TZ,
    BadWord,
    BotSetting,
    Group,
    GroupAdmin,
    GroupDailyStat,
    GroupWarning,
    User,
)

# Anti-spam cooldown for AI access requests: (chat_id, user_id) -> monotonic timestamp
_ai_req_cooldown: dict[tuple[int, int], float] = {}
_BOT_STARTED_AT: float = time.monotonic()
_member_count_cache: dict[int, tuple[int, float]] = {}
# Remembers whether the user opened a group from 'my' (My Groups) or 'sa' (Super-Admin All Groups)
_nav_origin: dict[int, str] = {}


def _format_uptime(seconds: float) -> str:
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    parts = []
    if days:
        parts.append(f"{days} kun")
    if hours:
        parts.append(f"{hours} soat")
    parts.append(f"{mins} daq")
    return " ".join(parts)


async def _get_chat_members_cached(bot: Bot, chat_id: int) -> int:
    now = time.monotonic()
    cached = _member_count_cache.get(chat_id)
    if cached and cached[1] > now:
        return cached[0]
    try:
        cnt = int(await bot.get_chat_member_count(chat_id))
    except Exception:
        cnt = cached[0] if cached else 0
    _member_count_cache[chat_id] = (cnt, now + 300.0)
    return cnt

router = Router(name="private")
router.message.filter(F.chat.type == "private")
router.callback_query.filter(F.message.chat.type == "private")

WARN_LIMIT_CYCLE = [1, 2, 3, 5, 10]
MUTE_MINUTES_CYCLE = [15, 60, 360, 1440, 10080]
PUNISH_MODE_CYCLE = ["mute_ban", "mute_only", "delete_only"]


class PanelStates(StatesGroup):
    waiting_bad_words = State()
    waiting_superadmin_id = State()
    waiting_gemini_key = State()
    waiting_forgive_id = State()
    waiting_ad_contact = State()
    waiting_ai_quota = State()


def _welcome_text(full_name: str) -> str:
    safe_name = html.escape(full_name or "Foydalanuvchi")
    return (
        f"🛡 <b>Xush kelibsiz, {safe_name}!</b>\n\n"
        "Men guruh va kanallaringizni tartibli saqlovchi aqlli xavfsizlik botiman:\n"
        "• 🔗 Reklama, havola va @kanal tarqatuvchilarni to'xtataman\n"
        "• 🤬 So'kinish va yomon so'zlarni avtomatik o'chiraman\n"
        "• 💼 Vakansiya / ish e'lonlarini filtrlayman\n"
        "• 🛒 Oldi-sotdi va buyurtma reklamalarini tozalayman\n"
        "• 🤖 <b>Gemini AI</b> yordamida yashirin e'lonlarni ham aniqlayman\n"
        "• ⚖️ 2 marta Mute qilib, 3-safar guruhdan chiqaraman (kanalda esa obunachilar chiqarilmaydi)\n\n"
        "👇 <i>Quyidagi menyudan kerakli bo'limni tanlang:</i>"
    )


def _format_stats_block(groups: list[Group]) -> str:
    del_total = sum(g.total_deleted for g in groups)
    mute_total = sum(g.total_muted for g in groups)
    ban_total = sum(g.total_banned for g in groups)
    d_links = sum(g.del_links for g in groups)
    d_words = sum(g.del_bad_words for g in groups)
    d_vac = sum(g.del_vacancy for g in groups)
    d_sales = sum(g.del_sales for g in groups)
    d_18 = sum(g.del_18plus for g in groups)
    d_stk = sum(g.del_stickers for g in groups)
    d_flood = sum(g.del_flood for g in groups)

    return (
        f"🗑 <b>Jami o'chirilgan xabarlar (Delete):</b> <b>{del_total}</b> ta\n"
        f"  ├ 🔗 Reklama / Link: <b>{d_links}</b> ta\n"
        f"  ├ 🤬 So'kinish / Yomon so'z: <b>{d_words}</b> ta\n"
        f"  ├ 💼 Vakansiya / Ish e'loni: <b>{d_vac}</b> ta\n"
        f"  ├ 🛒 Sotuv / Buyurtma: <b>{d_sales}</b> ta\n"
        f"  ├ 🌊 Anti-Flood (Spam): <b>{d_flood}</b> ta\n"
        f"  ├ 🔞 18+ Kontent: <b>{d_18}</b> ta\n"
        f"  └ 🎭 Stiker: <b>{d_stk}</b> ta\n\n"
        f"🔇 <b>Jami Mute qilinganlar:</b> <b>{mute_total}</b> ta\n"
        f"🚫 <b>Jami Ban (guruhdan chiqarilganlar):</b> <b>{ban_total}</b> ta"
    )


async def _group_settings_text(group: Group, custom_words_count: int) -> str:
    title = html.escape(group.title)
    is_channel = group.chat_type == "channel"
    type_label = "📢 Kanal" if is_channel else "👥 Guruh"
    ai_key = await get_active_gemini_key()

    if getattr(group, "is_ignored", False):
        status_line = "🚫 <b>Uzilgan / E'tiborsiz</b> (bot bu guruhga umuman e'tibor bermaydi)"
    elif not group.is_active:
        status_line = "⏸ <b>To'xtatilgan</b> (filtrlar ishlamayapti)"
    elif group.is_bot_admin:
        status_line = "✅ <b>Faol</b> (kerakli admin huquqlari mavjud)"
    else:
        req = (
            "«Xabarlarni o'chirish»"
            if is_channel
            else "«Xabarlarni o'chirish» va «Foydalanuvchilarni bloklash»"
        )
        status_line = (
            f"⚠️ <b>Admin huquqi yetarli emas!</b>\n"
            f"<i>Botga {req} huquqini bering, so'ng «🔄 Huquqni tekshirish» tugmasini bosing.</i>"
        )

    q_lim = getattr(group, "ai_quota_limit", None)
    q_used = getattr(group, "ai_quota_used", 0) or 0
    if not group.ai_allowed:
        if q_lim is not None and q_used >= q_lim:
            ai_status = f"📦 <b>Paket tugagan</b> (0 / {q_lim:,} ta so'rov — yangilash kerak)"
        else:
            ai_status = "🔒 <b>Yopiq</b> (AI xizmati yoqtirilmagan — oddiy filtr ishlayapti)"
    elif group.ai_enabled and ai_key:
        if q_lim is not None:
            rem = max(0, q_lim - q_used)
            ai_status = f"✅ <b>Faol</b> — qoldiq: <b>{rem:,} / {q_lim:,}</b> ta so'rov"
        else:
            ai_status = "✅ <b>Faol</b> (♾ Cheksiz)"
    elif group.ai_enabled and not ai_key:
        ai_status = "⚙️ Yoqiq (tizimda API kalit kiritilmagan)"
    else:
        ai_status = "❌ Guruh admini tomonidan vaqtincha o'chirilgan"

    if is_channel:
        punish_line = "🛡 <b>Kanal himoyasi:</b> Faqat taqiqlangan post/xabar o'chiriladi (kanaldan obunachi chiqarib yuborilmaydi)"
    else:
        mode = getattr(group, "punish_mode", "mute_ban")
        if mode == "delete_only":
            punish_line = (
                "⚖️ <b>Jazo tartibi:</b> 🗑 <b>Oddiy o'chirish</b> "
                "(faqat qoidabuzar xabar o'chiriladi — Mute va Ban qilinmaydi)"
            )
        elif mode == "mute_only" or not group.ban_after_mutes:
            punish_line = (
                f"⚖️ <b>Jazo tartibi:</b> {group.warn_limit} ogohlantirish ➡️ "
                f"<b>{format_duration_uz(group.mute_minutes)} Mute</b> (Ban qilinmaydi)"
            )
        else:
            punish_line = (
                f"⚖️ <b>Jazo tartibi:</b> {group.warn_limit} ogohlantirish ➡️ "
                f"<b>{format_duration_uz(group.mute_minutes)} Mute</b> "
                f"(2 marta Mute ➡️ 3-safar Ban)"
            )

    ad_c = getattr(group, "ad_contact", None)
    ad_line = (
        f"📢 <b>E'lon bo'yicha murojaat:</b> {html.escape(ad_c)}\n"
        if ad_c
        else ""
    )

    return (
        f"⚙️ <b>{type_label} sozlamalari</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"📌 <b>Nomi:</b> {title}\n"
        f"🆔 <b>ID:</b> <code>{group.chat_id}</code>\n"
        f"📡 <b>Holat:</b> {status_line}\n"
        f"🤖 <b>AI Tahlil:</b> {ai_status}\n"
        f"{punish_line}\n"
        f"{ad_line}"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"{_format_stats_block([group])}\n\n"
        f"👇 <i>Kerakli filtrni yoqish yoki o'chirish uchun tugmani bosing:</i>"
    )


async def _render_home(user_id: int, full_name: str, bot: Bot):
    bot_uname = await get_bot_username(bot)
    my_groups = await Group.get_for_admin(user_id)
    super_flag = await is_superadmin(user_id)
    owner_flag = is_owner(user_id)
    global_words = await BadWord.get_list(None)
    return (
        _welcome_text(full_name),
        main_menu_kb(
            bot_uname,
            len(my_groups),
            super_flag,
            len(global_words),
            is_owner_flag=owner_flag,
        ),
    )


@router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject, bot: Bot, state: FSMContext):
    await state.clear()
    u = message.from_user
    if u:
        await User.upsert(u.id, u.username, u.full_name)

    args = (command.args or "").strip()
    if args.startswith("cfg_") and u:
        raw_id = args[4:]
        if raw_id.lstrip("-").isdigit():
            chat_id = int(raw_id)
            if await can_manage_group(bot, chat_id, u.id):
                await sync_group_admins(bot, chat_id, force=True)
                group = await Group.get(chat_id)
                if group is None:
                    try:
                        chat = await bot.get_chat(chat_id)
                        group = await Group.upsert(
                            chat_id=chat_id,
                            title=chat.title or "Guruh",
                            chat_type=chat.type,
                            username=chat.username,
                            added_by=u.id,
                        )
                        await sync_group_admins(bot, chat_id, force=True)
                        group = await Group.get(chat_id) or group
                    except Exception:
                        group = None
                if group:
                    _nav_origin[u.id] = "my"
                    g_words = await BadWord.get_list(chat_id)
                    global_words = await BadWord.get_list(None)
                    pen_list = await GroupWarning.get_penalized(chat_id, "all")
                    viewer_super = await has_admin_perm(u.id, "manage_ai_access")
                    g_flood = await is_global_anti_flood_enabled()
                    await message.answer(
                        await _group_settings_text(group, len(g_words)),
                        reply_markup=group_settings_kb(
                            group,
                            len(g_words),
                            viewer_is_super=viewer_super,
                            penalties_count=len(pen_list),
                            global_words_count=len(global_words),
                            global_flood_enabled=g_flood,
                            viewer_is_owner=is_owner(u.id),
                            back_origin="my",
                        ),
                        parse_mode="HTML",
                    )
                    return
            else:
                await message.answer(
                    "❌ Siz ushbu guruh/kanalda administrator emassiz!"
                )

    text, kb = await _render_home(
        u.id if u else 0, u.full_name if u else "Foydalanuvchi", bot
    )
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data == "noop")
async def cb_noop(call: CallbackQuery):
    await call.answer()


@router.callback_query(F.data == "home")
async def cb_home(call: CallbackQuery, bot: Bot, state: FSMContext):
    await state.clear()
    await call.answer()
    u = call.from_user
    text, kb = await _render_home(u.id, u.full_name, bot)
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")


def _period_title_uz(period: str) -> str:
    now_uz = datetime.now(TASHKENT_TZ)
    today_fmt = now_uz.strftime("%d.%m.%Y")
    if period == "today":
        return f"Bugun ({today_fmt})"
    if period == "yesterday":
        y_fmt = (now_uz - timedelta(days=1)).strftime("%d.%m.%Y")
        return f"Kecha ({y_fmt})"
    if period == "7d":
        s_fmt = (now_uz - timedelta(days=6)).strftime("%d.%m")
        return f"Oxirgi 7 kun ({s_fmt} – {today_fmt})"
    if period == "30d":
        s_fmt = (now_uz - timedelta(days=29)).strftime("%d.%m")
        return f"Oxirgi 30 kun ({s_fmt} – {today_fmt})"
    return "Barcha vaqt (Jami)"


def _merge_group_stats(g: Group, st: dict[str, int], period: str) -> dict[str, int]:
    """Merges daily row stats; for 'all' period ensures lifetime Group counters are preserved."""
    base = {
        "messages_total": st.get("messages_total", 0),
        "regex_caught": st.get("regex_caught", 0),
        "ai_requests": st.get("ai_requests", 0),
        "ai_cached": st.get("ai_cached", 0),
        "ai_caught": st.get("ai_caught", 0),
        "ai_429": st.get("ai_429", 0),
        "ai_errors": st.get("ai_errors", 0),
        "deleted_total": max(
            st.get("deleted_total", 0),
            st.get("regex_caught", 0) + st.get("ai_caught", 0),
        ),
        "muted_total": st.get("muted_total", 0),
        "banned_total": st.get("banned_total", 0),
        "del_links": st.get("del_links", 0),
        "del_bad_words": st.get("del_bad_words", 0),
        "del_vacancy": st.get("del_vacancy", 0),
        "del_sales": st.get("del_sales", 0),
        "del_18plus": st.get("del_18plus", 0),
        "del_stickers": st.get("del_stickers", 0),
        "del_flood": st.get("del_flood", 0),
    }
    if period == "all":
        base["deleted_total"] = max(base["deleted_total"], g.total_deleted or 0)
        base["muted_total"] = max(base["muted_total"], g.total_muted or 0)
        base["banned_total"] = max(base["banned_total"], g.total_banned or 0)
        base["del_links"] = max(base["del_links"], g.del_links or 0)
        base["del_bad_words"] = max(base["del_bad_words"], g.del_bad_words or 0)
        base["del_vacancy"] = max(base["del_vacancy"], g.del_vacancy or 0)
        base["del_sales"] = max(base["del_sales"], g.del_sales or 0)
        base["del_18plus"] = max(base["del_18plus"], g.del_18plus or 0)
        base["del_stickers"] = max(base["del_stickers"], g.del_stickers or 0)
        base["del_flood"] = max(base["del_flood"], g.del_flood or 0)
        base["messages_total"] = max(base["messages_total"], base["deleted_total"])
    return base


async def _build_period_report_text(
    bot: Bot,
    groups: list[Group],
    period: str,
    single_group: Group | None = None,
    include_ai_details: bool = False,
) -> str:
    raw_map = await GroupDailyStat.get_summary(
        period=period, chat_id=(single_group.chat_id if single_group else None)
    )
    target_groups = [single_group] if single_group else groups
    merged_by_cid = {
        g.chat_id: _merge_group_stats(g, raw_map.get(g.chat_id, {}), period)
        for g in target_groups
    }

    tot = {
        k: sum(m[k] for m in merged_by_cid.values())
        for k in (
            "messages_total",
            "regex_caught",
            "ai_requests",
            "ai_cached",
            "ai_caught",
            "ai_429",
            "ai_errors",
            "deleted_total",
            "muted_total",
            "banned_total",
            "del_links",
            "del_bad_words",
            "del_vacancy",
            "del_sales",
            "del_18plus",
            "del_stickers",
            "del_flood",
        )
    }
    clean_msgs = max(0, tot["messages_total"] - tot["deleted_total"])
    p_title = _period_title_uz(period)

    if single_group is not None:
        members_cnt = await _get_chat_members_cached(bot, single_group.chat_id)
        pen_rows = await GroupWarning.get_penalized(single_group.chat_id, "all")
        cur_ban = sum(1 for r in pen_rows if r.is_banned)
        cur_mute = sum(1 for r in pen_rows if (not r.is_banned and r.is_currently_muted))
        cur_warn = sum(1 for r in pen_rows if (not r.is_banned and (r.count > 0 or r.mute_count > 0)))
        header = (
            f"📊 <b>Guruh Statistikasi:</b> {html.escape(single_group.title)}\n"
            f"📅 <b>Davr:</b> <b>{p_title}</b>\n"
            f"👥 <b>Guruh a'zolari:</b> <b>{members_cnt:,}</b> ta"
        )
    else:
        header = (
            f"📈 <b>Guruhlar bo'yicha Statistika ({len(target_groups)} ta)</b>\n"
            f"📅 <b>Davr:</b> <b>{p_title}</b>"
        )

    lines = [
        header,
        "━━━━━━━━━━━━━━━━━━",
        f"📨 <b>Guruhdagi jami xabarlar:</b> <b>{tot['messages_total']:,}</b> ta "
        f"<i>(toza: {clean_msgs:,} ta)</i>",
        f"🗑 <b>O'chirilgan qoidabuzarliklar:</b> <b>{tot['deleted_total']:,}</b> ta",
        f"  ├ 🔗 Reklama / Link / Video: <b>{tot['del_links']}</b> ta",
        f"  ├ 🤬 Yomon so'z / So'kinish: <b>{tot['del_bad_words']}</b> ta",
        f"  ├ 💼 Vakansiya / Xizmat: <b>{tot['del_vacancy']}</b> ta",
        f"  ├ 🛒 Sotuv / Buyurtma: <b>{tot['del_sales']}</b> ta",
        f"  ├ 🔞 18+ Kontent: <b>{tot['del_18plus']}</b> ta",
        f"  └ 🌊 Flood: <b>{tot['del_flood']}</b> | 🎭 Stiker: <b>{tot['del_stickers']}</b>",
        "",
        f"🔇 <b>Mute (yozishdan cheklangan):</b> <b>{tot['muted_total']}</b> ta",
        f"🚫 <b>Ban (chiqarib yuborilgan):</b> <b>{tot['banned_total']}</b> ta",
    ]

    if single_group is not None:
        lines.append(
            f"📌 <i>Hozirgi holat: 🚫 {cur_ban} Ban | 🔇 {cur_mute} faol Mute | ⚠️ {cur_warn} ogoh.</i>"
        )

    if include_ai_details:
        est_usd = tot["ai_requests"] * 0.000176
        lines.extend(
            [
                "━━━━━━━━━━━━━━━━━━",
                "🤖 <b>Filtr va AI ko'rsatkichlari:</b>",
                f"  ├ ⚡ Tezkor filtr: <b>{tot['regex_caught']}</b> | 🎯 AI ushladi: <b>{tot['ai_caught']}</b>",
                f"  └ 🤖 AI so'rov: <b>{tot['ai_requests']}</b> | 💾 Kesh: <b>{tot['ai_cached']}</b> | ⚠️ 429: <b>{tot['ai_429']}</b> (~${est_usd:.3f})",
            ]
        )
        if single_group is not None:
            q_lim = getattr(single_group, "ai_quota_limit", None)
            q_used = getattr(single_group, "ai_quota_used", 0) or 0
            if single_group.ai_allowed and q_lim is not None:
                lines.append(
                    f"  📦 Paket qoldig'i: <b>{max(0, q_lim - q_used):,} / {q_lim:,}</b>"
                )

    if single_group is None and target_groups:
        lines.append("━━━━━━━━━━━━━━━━━━")
        lines.append("<b>Guruhlar kesimida:</b>")
        ranked = sorted(
            target_groups,
            key=lambda g: (
                merged_by_cid[g.chat_id]["messages_total"],
                merged_by_cid[g.chat_id]["deleted_total"],
            ),
            reverse=True,
        )
        for g in ranked[:10]:
            st = merged_by_cid[g.chat_id]
            badge = "🤖" if g.ai_allowed else ("📢" if g.chat_type == "channel" else "👥")
            g_name = html.escape(g.title[:26])
            lines.append(
                f"{badge} <b>{g_name}</b>\n"
                f"   📨 {st['messages_total']} | 🗑 {st['deleted_total']} "
                f"(🤬{st['del_bad_words']} 💼{st['del_vacancy']} 🛒{st['del_sales']} 🔗{st['del_links']}) "
                f"| 🔇{st['muted_total']} | 🚫{st['banned_total']}"
            )
        if include_ai_details:
            lines.append("\n👇 <i>Batafsil ko'rish uchun pastdan kerakli guruhni tanlang:</i>")

    return "\n".join(lines)


@router.callback_query(F.data == "my_stats")
async def cb_my_stats(call: CallbackQuery, bot: Bot):
    await call.answer()
    my_chats = await Group.get_for_admin(call.from_user.id)
    text = await _build_period_report_text(
        bot, my_chats, period="today", single_group=None, include_ai_details=False
    )
    try:
        await call.message.edit_text(
            text, reply_markup=my_period_stats_kb("today"), parse_mode="HTML"
        )
    except Exception:
        pass


@router.callback_query(F.data.startswith("my_pstat:"))
async def cb_my_period_stats(call: CallbackQuery, bot: Bot):
    await call.answer()
    period = call.data.split(":")[1]
    my_chats = await Group.get_for_admin(call.from_user.id)
    text = await _build_period_report_text(
        bot, my_chats, period=period, single_group=None, include_ai_details=False
    )
    try:
        await call.message.edit_text(
            text, reply_markup=my_period_stats_kb(period), parse_mode="HTML"
        )
    except Exception:
        pass


@router.callback_query(F.data == "help_menu")
async def cb_help(call: CallbackQuery):
    await call.answer()
    help_text = (
        "📖 <b>Botdan foydalanish qo'llanmasi</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "<b>1️⃣ Guruh yoki Kanalga ulash:</b>\n"
        "• <b>«➕ Guruhga ulash»</b> yoki <b>«📢 Kanalga ulash»</b> tugmasini bosing va Admin huquqlarini tasdiqlang.\n"
        "• <b>«📋 Guruh va kanallarim»</b> bo'limidan har bir guruh uchun reklama, so'kinish, vakansiya, oldi-sotdi va AI tahlilni alohida yoqib-o'chiring.\n\n"
        "<b>2️⃣ Avtomatik Jazo Tartibi (Guruhlarda):</b>\n"
        "• Har bir qoidabuzar xabar darhol o'chiriladi va ogohlantirish beriladi.\n"
        "• Limitga yetganda <b>1-marta Mute</b>, keyin yana takrorlasa <b>2-marta Mute</b> qilinadi.\n"
        "• <b>3-safar</b> qoida buzganda esa guruhdan chiqarib yuboriladi (Ban).\n"
        "• <i>Kanallarda va oddiy foydalanuvchilar tomonidan hech kim chiqarib yuborilmaydi — faqat guruh adminlari boshqara oladi!</i>\n\n"
        "<b>3️⃣ Guruh ichidagi Admin komandalari (Reply qilib):</b>\n"
        "• <code>/mute</code> yoki <code>/mute 2h</code> — yozishni cheklash (<code>30m</code>, <code>2h</code>, <code>7d</code>)\n"
        "• <code>/unmute</code> — cheklov va ogohlantirishlarni tozalash\n"
        "• <code>/ban</code> / <code>/unban</code> — guruhdan bloklash yoki blokdan chiqarish\n"
        "• <code>/warn</code> / <code>/unwarn</code> — ogohlantirish berish yoki o'chirish\n"
        "• <code>/settings</code> — sozlamalarga tezkor o'tish"
    )
    await call.message.edit_text(
        help_text, reply_markup=back_home_kb(), parse_mode="HTML"
    )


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
        }
        if field_name not in allowed_fields:
            await call.answer()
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
    lines.append("\n👇 <i>Kerakli bo'limni tanlang:</i>")

    kb = superadmin_menu_kb(
        len(all_chats),
        len(g_words),
        bool(ai_keys),
        g_flood,
        perms=perms,
        is_owner_flag=owner_flag,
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
