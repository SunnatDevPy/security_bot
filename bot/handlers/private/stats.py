"""Personal statistics and help screens."""
import html

from datetime import datetime, timedelta

from aiogram import Bot, F
from aiogram.types import CallbackQuery

from bot.keyboards.inline import back_home_kb, my_period_stats_kb
from db.models.model import Group, GroupDailyStat, GroupWarning, TASHKENT_TZ
from bot.handlers.private.common import _get_chat_members_cached, router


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
