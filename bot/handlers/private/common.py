"""Shared state, FSM states, router and text helpers for the private-chat panel."""
import html
import time

from aiogram import Bot, F, Router
from aiogram.fsm.state import State, StatesGroup

from bot.keyboards.inline import main_menu_kb
from bot.utils.ai_moderator import get_active_gemini_key
from bot.utils.filters import format_duration_uz, get_bot_username, is_owner, is_superadmin
from db.models.model import BadWord, Group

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
