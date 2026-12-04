from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.utils.filters import format_duration_uz
from db.models.model import BadWord, Group, GroupWarning, User

WORDS_PER_PAGE = 10


def add_group_url(bot_username: str) -> str:
    return (
        f"https://t.me/{bot_username}"
        f"?startgroup=setup&admin=delete_messages+restrict_members+invite_users+pin_messages"
    )


def add_channel_url(bot_username: str) -> str:
    return (
        f"https://t.me/{bot_username}"
        f"?startchannel=setup&admin=delete_messages+post_messages+edit_messages"
    )


def _on_off(val: bool) -> str:
    return "✅" if val else "❌"


# ==================== HOME & GROUPS LIST ====================


def main_menu_kb(
    bot_username: str,
    groups_count: int = 0,
    is_super: bool = False,
    global_words_count: int = 0,
    is_owner_flag: bool = False,
) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(
            text="➕ Guruhga ulash", url=add_group_url(bot_username)
        ),
        InlineKeyboardButton(
            text="📢 Kanalga ulash", url=add_channel_url(bot_username)
        ),
    )
    groups_label = (
        f"📋 Mening guruh va kanallarim ({groups_count})"
        if groups_count > 0
        else "📋 Mening guruh va kanallarim"
    )
    kb.row(InlineKeyboardButton(text=groups_label, callback_data="my_groups:0"))
    kb.row(
        InlineKeyboardButton(text="📊 Mening statistikam", callback_data="my_stats"),
        InlineKeyboardButton(text="📖 Qo'llanma", callback_data="help_menu"),
    )
    if is_super:
        panel_title = (
            "👑 Super-Admin Boshqaruv Paneli"
            if is_owner_flag
            else "🛡 Admin Boshqaruv Paneli"
        )
        kb.row(InlineKeyboardButton(text=panel_title, callback_data="sa:menu"))
    return kb.as_markup()


def back_home_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🏠 Bosh menyu", callback_data="home"))
    return kb.as_markup()


def groups_list_kb(
    groups: list[Group],
    bot_username: str,
    page: int = 0,
    prefix: str = "my_groups",
) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    per_page = 8
    total_pages = max(1, (len(groups) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    chunk = groups[page * per_page : (page + 1) * per_page]
    src_tag = "sa" if prefix.startswith("sa_") else "my"

    for g in chunk:
        type_badge = "📢" if g.chat_type == "channel" else "👥"
        ai_tag = " 🤖" if g.ai_allowed else ""
        if getattr(g, "is_ignored", False):
            status_icon = "🚫"
        elif not g.is_active:
            status_icon = "⏸"
        elif g.is_bot_admin:
            status_icon = "🛡"
        else:
            status_icon = "⚠️"
        title = g.title[:28] + ("…" if len(g.title) > 28 else "")
        kb.row(
            InlineKeyboardButton(
                text=f"{status_icon} {type_badge} {title}{ai_tag}",
                callback_data=f"grp:open:{g.chat_id}:{src_tag}",
            )
        )

    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(
                InlineKeyboardButton(text="⬅️ Oldingi", callback_data=f"{prefix}:{page - 1}")
            )
        nav.append(
            InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop")
        )
        if page < total_pages - 1:
            nav.append(
                InlineKeyboardButton(text="Keyingi ➡️", callback_data=f"{prefix}:{page + 1}")
            )
        kb.row(*nav)

    if prefix.startswith("sa_"):
        kb.row(
            InlineKeyboardButton(text="⬅️ Admin panel", callback_data="sa:menu"),
            InlineKeyboardButton(text="🏠 Bosh menyu", callback_data="home"),
        )
    else:
        kb.row(
            InlineKeyboardButton(text="➕ Guruh ulash", url=add_group_url(bot_username)),
            InlineKeyboardButton(text="📢 Kanal ulash", url=add_channel_url(bot_username)),
        )
        kb.row(InlineKeyboardButton(text="🏠 Bosh menyu", callback_data="home"))
    return kb.as_markup()


# ==================== GROUP OVERVIEW & CLEAN SUB-MENUS ====================


def group_settings_kb(
    group: Group,
    custom_words_count: int = 0,
    viewer_is_super: bool = False,
    penalties_count: int = 0,
    global_words_count: int = 0,
    global_flood_enabled: bool = False,
    viewer_is_owner: bool = False,
    back_origin: str = "my",
) -> InlineKeyboardMarkup:
    cid = group.chat_id
    is_channel = group.chat_type == "channel"
    kb = InlineKeyboardBuilder()

    # 1. Main Protection Power Toggle
    power_label = (
        "🛡 Himoya holati: ✅ Yoqilgan"
        if group.is_active
        else "⏸ Himoya holati: To'xtatilgan"
    )
    kb.row(
        InlineKeyboardButton(
            text=power_label, callback_data=f"grp:toggle:{cid}:is_active:main"
        )
    )

    # 2. Clean Sub-menus: Filters & Punishment
    if is_channel:
        kb.row(
            InlineKeyboardButton(
                text="🎛 Filtrlar sozlamasi", callback_data=f"grp:tab_flt:{cid}"
            )
        )
    else:
        kb.row(
            InlineKeyboardButton(
                text="🎛 Filtrlar sozlamasi", callback_data=f"grp:tab_flt:{cid}"
            ),
            InlineKeyboardButton(
                text="⚖️ Jazo va Ogohlantirish", callback_data=f"grp:tab_pun:{cid}"
            ),
        )

    # 3. ONE Single Unified AI Button (zero duplication!)
    q_lim = getattr(group, "ai_quota_limit", None)
    q_used = getattr(group, "ai_quota_used", 0) or 0
    if viewer_is_super:
        if group.ai_allowed:
            if q_lim is not None:
                rem = max(0, q_lim - q_used)
                ai_label = f"👑 AI Paket: ✅ {rem:,} / {q_lim:,} ta qoldi"
            else:
                ai_label = (
                    "👑 AI Ruxsati: ✅ Cheksiz (Faol)"
                    if group.ai_enabled
                    else "👑 AI Ruxsati: ⚠️ Cheksiz (Pauza)"
                )
        else:
            if q_lim is not None and q_used >= q_lim:
                ai_label = f"👑 AI Paket: 📦 Tugagan (0 / {q_lim:,}) — Yangilash"
            else:
                ai_label = "👑 AI Ruxsati / Paket: 🔒 Yopiq (Sozlash)"
        kb.row(
            InlineKeyboardButton(
                text=ai_label, callback_data=f"grp:sa_ai_menu:{cid}"
            )
        )
    else:
        if group.ai_allowed:
            rem_tag = f" ({max(0, q_lim - q_used):,} ta)" if q_lim is not None else ""
            kb.row(
                InlineKeyboardButton(
                    text=f"🤖 AI Tahlil: {_on_off(group.ai_enabled)}{rem_tag}",
                    callback_data=f"grp:toggle:{cid}:ai_enabled:main",
                )
            )
        else:
            kb.row(
                InlineKeyboardButton(
                    text="🤖 AI Tahlil: 🔒 Yopiq (Yoqtirish)",
                    callback_data=f"grp:ai_locked:{cid}",
                )
            )

    # Owner-only: copy of every deleted message to the Owner's DM (batched, silent)
    if viewer_is_owner:
        kb.row(
            InlineKeyboardButton(
                text=f"📨 O'chirilganlar menga (DM): {_on_off(getattr(group, 'log_deletions', False))}",
                callback_data=f"grp:toggle:{cid}:log_deletions:main",
            )
        )

    # 4. Stats, Penalties & Custom Words
    kb.row(
        InlineKeyboardButton(
            text="📊 Guruh statistikasi (Sana / Davr)",
            callback_data=f"grp:pstat:{cid}:today",
        )
    )
    if is_channel:
        kb.row(
            InlineKeyboardButton(
                text=f"📝 Kanal maxsus so'zlari ({custom_words_count})",
                callback_data=f"words:list:{cid}:0",
            )
        )
    else:
        kb.row(
            InlineKeyboardButton(
                text=f"🚷 Jazolar ({penalties_count})",
                callback_data=f"pen:list:{cid}:all:0",
            ),
            InlineKeyboardButton(
                text=f"📝 Guruh so'zlari ({custom_words_count})",
                callback_data=f"words:list:{cid}:0",
            ),
        )

    # 5. Ad Contact & Admin Check
    if not is_channel:
        ad_c = getattr(group, "ad_contact", None)
        ad_label = f"📢 E'lon: {ad_c[:16]}" if ad_c else "📢 E'lon kontakti: ❌"
        kb.row(
            InlineKeyboardButton(text=ad_label, callback_data=f"grp:ad_contact:{cid}"),
            InlineKeyboardButton(text="🔄 Huquqni tekshirish", callback_data=f"grp:check:{cid}"),
        )
    else:
        kb.row(
            InlineKeyboardButton(
                text="🔄 Admin huquqni tekshirish", callback_data=f"grp:check:{cid}"
            )
        )

    # 6. Owner-only Disconnect / Ignore Row
    if viewer_is_owner:
        ign = bool(getattr(group, "is_ignored", False))
        ign_label = "🚫 E'tiborsiz: ✅ Uzilgan" if ign else "🔕 E'tiborsiz: ❌ O'chiq"
        kb.row(
            InlineKeyboardButton(text=ign_label, callback_data=f"grp:sa_ignore:{cid}"),
            InlineKeyboardButton(text="🔌 Guruhdan uzish", callback_data=f"grp:sa_leave_ask:{cid}"),
        )

    # 7. Accurate Back Navigation
    if back_origin == "sa":
        kb.row(
            InlineKeyboardButton(text="⬅️ Barcha ulanishlar", callback_data="sa_groups:0"),
            InlineKeyboardButton(text="👑 Admin panel", callback_data="sa:menu"),
        )
    else:
        kb.row(
            InlineKeyboardButton(text="⬅️ Guruhlarim", callback_data="my_groups:0"),
            InlineKeyboardButton(text="🏠 Bosh menyu", callback_data="home"),
        )
    return kb.as_markup()


def group_filters_kb(
    group: Group, global_flood_enabled: bool = False
) -> InlineKeyboardMarkup:
    cid = group.chat_id
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(
            text=f"🔗 Reklama / Link: {_on_off(group.anti_link)}",
            callback_data=f"grp:toggle:{cid}:anti_link:flt",
        ),
        InlineKeyboardButton(
            text=f"🎬 Video/Media reklama: {_on_off(getattr(group, 'anti_video_ad', True))}",
            callback_data=f"grp:toggle:{cid}:anti_video_ad:flt",
        ),
    )
    kb.row(
        InlineKeyboardButton(
            text=f"💼 Vakansiya / Xizmat: {_on_off(group.anti_vacancy)}",
            callback_data=f"grp:toggle:{cid}:anti_vacancy:flt",
        ),
        InlineKeyboardButton(
            text=f"🛒 Sotuv / Buyurtma: {_on_off(group.anti_sales)}",
            callback_data=f"grp:toggle:{cid}:anti_sales:flt",
        ),
    )
    kb.row(
        InlineKeyboardButton(
            text=f"🔞 18+ Kontent: {_on_off(group.anti_18plus)}",
            callback_data=f"grp:toggle:{cid}:anti_18plus:flt",
        ),
        InlineKeyboardButton(
            text=f"📝 Maxsus so'zlar: {_on_off(group.anti_custom_words)}",
            callback_data=f"grp:toggle:{cid}:anti_custom_words:flt",
        ),
    )
    kb.row(
        InlineKeyboardButton(
            text=f"🤬 Og'ir so'kinish: {_on_off(group.anti_bad_words)}",
            callback_data=f"grp:toggle:{cid}:anti_bad_words:flt",
        ),
        InlineKeyboardButton(
            text=f"🧩 Bo'g'im / Buzilgan: {_on_off(getattr(group, 'anti_obfuscated', True))}",
            callback_data=f"grp:toggle:{cid}:anti_obfuscated:flt",
        ),
    )
    kb.row(
        InlineKeyboardButton(
            text=f"😠 Yengil haqorat: {_on_off(getattr(group, 'anti_mild_words', False))}",
            callback_data=f"grp:toggle:{cid}:anti_mild_words:flt",
        ),
        InlineKeyboardButton(
            text=f"🎭 Stiker taqiqi: {_on_off(group.anti_sticker)}",
            callback_data=f"grp:toggle:{cid}:anti_sticker:flt",
        ),
    )
    if global_flood_enabled:
        kb.row(
            InlineKeyboardButton(
                text=f"🚪 Kirdi-chiqdi: {_on_off(group.clean_service_msg)}",
                callback_data=f"grp:toggle:{cid}:clean_service_msg:flt",
            ),
            InlineKeyboardButton(
                text=f"🌊 Anti-Flood: {_on_off(group.anti_flood)}",
                callback_data=f"grp:toggle:{cid}:anti_flood:flt",
            ),
        )
    else:
        kb.row(
            InlineKeyboardButton(
                text=f"🚪 Kirdi-chiqdi tozalash: {_on_off(group.clean_service_msg)}",
                callback_data=f"grp:toggle:{cid}:clean_service_msg:flt",
            )
        )
    kb.row(
        InlineKeyboardButton(
            text="⬅️ Guruh sozlamalariga qaytish", callback_data=f"grp:open:{cid}"
        )
    )
    return kb.as_markup()


def group_punish_kb(group: Group) -> InlineKeyboardMarkup:
    cid = group.chat_id
    mode = getattr(group, "punish_mode", "mute_ban")
    if mode == "delete_only":
        punish_btn_text = "⚖️ Jazo turi: 🗑 Oddiy o'chirish"
    elif mode == "mute_only" or not group.ban_after_mutes:
        punish_btn_text = "⚖️ Jazo turi: 🔇 Faqat Mute (Ban yo'q)"
    else:
        punish_btn_text = "⚖️ Jazo turi: 🔇 Mute ➡️ 🚫 Ban"

    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(
            text=punish_btn_text, callback_data=f"grp:cycle_punish:{cid}"
        )
    )
    if mode != "delete_only":
        kb.row(
            InlineKeyboardButton(
                text=f"⚠️ Ogohlantirish limiti: {group.warn_limit} ta",
                callback_data=f"grp:cycle_warn:{cid}",
            ),
            InlineKeyboardButton(
                text=f"⏳ Mute vaqti: {format_duration_uz(group.mute_minutes)}",
                callback_data=f"grp:cycle_mute:{cid}",
            ),
        )
    kb.row(
        InlineKeyboardButton(
            text=f"📩 Ogohlantirishni shaxsiyga (DM): {_on_off(group.dm_warnings)}",
            callback_data=f"grp:toggle:{cid}:dm_warnings:pun",
        )
    )
    kb.row(
        InlineKeyboardButton(
            text=f"🧪 Adminni ham tekshirish (Test): {_on_off(group.check_admins)}",
            callback_data=f"grp:toggle:{cid}:check_admins:pun",
        )
    )
    kb.row(
        InlineKeyboardButton(
            text="⬅️ Guruh sozlamalariga qaytish", callback_data=f"grp:open:{cid}"
        )
    )
    return kb.as_markup()


def group_joined_kb(bot_username: str, chat_id: int, needs_admin: bool) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if needs_admin:
        kb.row(
            InlineKeyboardButton(
                text="🔄 Admin huquqini tekshirish",
                callback_data=f"grp_inline_check:{chat_id}",
            )
        )
    kb.row(
        InlineKeyboardButton(
            text="⚙️ Guruhni sozlash (Shaxsiy chatda)",
            url=f"https://t.me/{bot_username}?start=cfg_{chat_id}",
        )
    )
    return kb.as_markup()


# ==================== WORDS, REQUESTS & SUB-SCREENS ====================


def words_manager_kb(
    words: list[BadWord],
    scope: str,
    page: int = 0,
    can_edit: bool = True,
    is_super: bool = False,
) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    total_pages = max(1, (len(words) + WORDS_PER_PAGE - 1) // WORDS_PER_PAGE)
    page = max(0, min(page, total_pages - 1))
    chunk = words[page * WORDS_PER_PAGE : (page + 1) * WORDS_PER_PAGE]

    for item in chunk:
        if can_edit:
            kb.row(
                InlineKeyboardButton(text=f"🔸 {item.word}", callback_data="noop"),
                InlineKeyboardButton(
                    text="🗑 O'chirish",
                    callback_data=f"words:del:{scope}:{item.id}:{page}",
                ),
            )
        else:
            kb.row(
                InlineKeyboardButton(text=f"🔸 {item.word}", callback_data="noop")
            )

    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(
                InlineKeyboardButton(
                    text="⬅️", callback_data=f"words:list:{scope}:{page - 1}"
                )
            )
        nav.append(
            InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop")
        )
        if page < total_pages - 1:
            nav.append(
                InlineKeyboardButton(
                    text="➡️", callback_data=f"words:list:{scope}:{page + 1}"
                )
            )
        kb.row(*nav)

    if can_edit:
        kb.row(
            InlineKeyboardButton(
                text="➕ Yangi so'z(lar) qo'shish",
                callback_data=f"words:add:{scope}",
            )
        )

    if scope == "global":
        if is_super:
            kb.row(
                InlineKeyboardButton(text="⬅️ Admin panel", callback_data="sa:menu"),
                InlineKeyboardButton(text="🏠 Bosh menyu", callback_data="home"),
            )
        else:
            kb.row(InlineKeyboardButton(text="🏠 Bosh menyu", callback_data="home"))
    else:
        kb.row(
            InlineKeyboardButton(
                text="⬅️ Guruh sozlamalariga qaytish",
                callback_data=f"grp:open:{scope}",
            )
        )
    return kb.as_markup()


def cancel_state_kb(back_callback: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="⬅️ Orqaga / Bekor qilish", callback_data=back_callback))
    return kb.as_markup()


def ai_request_prompt_kb(chat_id: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(
            text="📩 AI yoqish uchun so'rov yuborish",
            callback_data=f"grp:ai_req_send:{chat_id}",
        )
    )
    kb.row(
        InlineKeyboardButton(
            text="⬅️ Guruh sozlamalariga qaytish",
            callback_data=f"grp:open:{chat_id}",
        )
    )
    return kb.as_markup()


def sa_leave_confirm_kb(chat_id: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(
            text="🔌 Guruhdan chiqish + E'tiborsiz (Ignore) qilish",
            callback_data=f"grp:sa_leave_do:{chat_id}:ignore",
        )
    )
    kb.row(
        InlineKeyboardButton(
            text="🗑 Guruhdan chiqish + Bazadan butunlay o'chirish",
            callback_data=f"grp:sa_leave_do:{chat_id}:delete",
        )
    )
    kb.row(
        InlineKeyboardButton(
            text="⬅️ Bekor qilish",
            callback_data=f"grp:open:{chat_id}",
        )
    )
    return kb.as_markup()


def owner_new_group_alert_kb(chat_id: int, adder_id: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(
            text="✅ Tasdiqlash",
            callback_data=f"sa:join_dec:ok:{chat_id}:{adder_id}",
        ),
        InlineKeyboardButton(
            text="🔌 Uzish (Chiqarish)",
            callback_data=f"sa:join_dec:cut:{chat_id}:{adder_id}",
        ),
    )
    kb.row(
        InlineKeyboardButton(
            text="⚙️ Guruh sozlamalarini ochish",
            callback_data=f"grp:open:{chat_id}:sa",
        )
    )
    return kb.as_markup()


def ai_request_decision_kb(chat_id: int, requester_id: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(
            text="✅ +10,000 Paket yoqish",
            callback_data=f"sa:ai_req:pkg10k:{chat_id}:{requester_id}",
        ),
        InlineKeyboardButton(
            text="♾ Cheksiz yoqish",
            callback_data=f"sa:ai_req:ok:{chat_id}:{requester_id}",
        ),
    )
    kb.row(
        InlineKeyboardButton(
            text="❌ Rad etish",
            callback_data=f"sa:ai_req:no:{chat_id}:{requester_id}",
        )
    )
    return kb.as_markup()


def sa_ai_package_kb(group: Group) -> InlineKeyboardMarkup:
    cid = group.chat_id
    kb = InlineKeyboardBuilder()
    if group.ai_allowed:
        kb.row(
            InlineKeyboardButton(
                text=f"🤖 AI Tahlil holati: {_on_off(group.ai_enabled)} (Yoqish/Pauza)",
                callback_data=f"grp:toggle:{cid}:ai_enabled:ai",
            )
        )
    kb.row(
        InlineKeyboardButton(
            text="📦 +10,000 so'rov paket yoqish / qo'shish",
            callback_data=f"grp:sa_pkg_add:{cid}:10000",
        )
    )
    kb.row(
        InlineKeyboardButton(
            text="➕ +5,000 so'rov",
            callback_data=f"grp:sa_pkg_add:{cid}:5000",
        ),
        InlineKeyboardButton(
            text="➕ +25,000 so'rov",
            callback_data=f"grp:sa_pkg_add:{cid}:25000",
        ),
    )
    kb.row(
        InlineKeyboardButton(
            text="✍️ Boshqa miqdor kiritish",
            callback_data=f"grp:sa_pkg_custom:{cid}",
        ),
        InlineKeyboardButton(
            text="♾ Cheksiz AI yoqish",
            callback_data=f"grp:sa_pkg_inf:{cid}",
        ),
    )
    if group.ai_allowed:
        kb.row(
            InlineKeyboardButton(
                text="🔒 AI Ruxsatini yopish (O'chirish)",
                callback_data=f"grp:sa_pkg_off:{cid}",
            )
        )
    kb.row(
        InlineKeyboardButton(
            text="⬅️ Guruh sozlamalariga qaytish",
            callback_data=f"grp:open:{cid}",
        )
    )
    return kb.as_markup()


# ==================== SUPER-ADMIN & ANALYTICS MENUS ====================


def superadmin_menu_kb(
    total_chats: int,
    global_words_count: int,
    ai_active: bool,
    global_flood_enabled: bool = False,
    perms: dict[str, bool] | None = None,
    is_owner_flag: bool = True,
    alerts_enabled: bool = False,
) -> InlineKeyboardMarkup:
    p = perms or {}
    can_stats = is_owner_flag or p.get("view_stats", False)
    can_groups = is_owner_flag or p.get("view_all_groups", False)
    can_words = is_owner_flag or p.get("manage_global_words", False)
    can_flood = is_owner_flag or p.get("manage_global_flood", False)
    can_keys = is_owner_flag or p.get("manage_ai_keys", False)

    kb = InlineKeyboardBuilder()
    if can_groups:
        kb.row(
            InlineKeyboardButton(
                text=f"🌐 Barcha guruh va kanallar ({total_chats})",
                callback_data="sa_groups:0",
            )
        )
    if can_stats:
        kb.row(
            InlineKeyboardButton(
                text="📈 Guruhlar & Davr Hisoboti", callback_data="sa:gstat:0:today"
            ),
            InlineKeyboardButton(
                text="📊 Umumiy Statistika", callback_data="sa:stats"
            ),
        )
    mid_row = []
    if can_words:
        mid_row.append(
            InlineKeyboardButton(
                text=f"🚫 Global so'zlar ({global_words_count})",
                callback_data="words:list:global:0",
            )
        )
    if can_flood:
        flood_badge = (
            "🌊 Anti-Flood: ✅ Yoqiq"
            if global_flood_enabled
            else "🌊 Anti-Flood: ❌ O'chiq"
        )
        mid_row.append(InlineKeyboardButton(text=flood_badge, callback_data="sa:toggle_flood"))
    if mid_row:
        kb.row(*mid_row)

    if is_owner_flag:
        kb.row(
            InlineKeyboardButton(
                text=f"⚠️ Xatolik xabarlari menga: {'✅ Yoqiq' if alerts_enabled else '❌ O`chiq'}",
                callback_data="sa:toggle_alerts",
            )
        )

    row_bottom = []
    if can_keys:
        ai_badge = "🔑 AI Kalitlar: ✅" if ai_active else "🔑 AI Kalit kiritish"
        row_bottom.append(InlineKeyboardButton(text=ai_badge, callback_data="sa:ai"))
    if is_owner_flag:
        row_bottom.append(
            InlineKeyboardButton(text="👮‍♂️ Adminlar va Huquqlar", callback_data="sa:admins")
        )
    if row_bottom:
        kb.row(*row_bottom)
    kb.row(InlineKeyboardButton(text="🏠 Bosh menyu", callback_data="home"))
    return kb.as_markup()


PERIOD_ROW_1: tuple[tuple[str, str], ...] = (
    ("today", "📅 Bugun"),
    ("yesterday", "⏪ Kecha"),
    ("7d", "📆 7 kun"),
)
PERIOD_ROW_2: tuple[tuple[str, str], ...] = (
    ("30d", "🗓 30 kun"),
    ("all", "♾ Jami"),
)


def _add_period_rows(
    kb: InlineKeyboardBuilder, active_period: str, cb_prefix: str
) -> None:
    kb.row(
        *[
            InlineKeyboardButton(
                text=(f"• {lbl} •" if key == active_period else lbl),
                callback_data=f"{cb_prefix}:{key}",
            )
            for key, lbl in PERIOD_ROW_1
        ]
    )
    kb.row(
        *[
            InlineKeyboardButton(
                text=(f"• {lbl} •" if key == active_period else lbl),
                callback_data=f"{cb_prefix}:{key}",
            )
            for key, lbl in PERIOD_ROW_2
        ]
    )


def group_period_stats_kb(chat_id: int, active_period: str = "today") -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    _add_period_rows(kb, active_period, f"grp:pstat:{chat_id}")
    kb.row(
        InlineKeyboardButton(
            text="🔄 Yangilash", callback_data=f"grp:pstat:{chat_id}:{active_period}"
        )
    )
    kb.row(
        InlineKeyboardButton(
            text="⬅️ Guruh sozlamalariga qaytish", callback_data=f"grp:open:{chat_id}"
        )
    )
    return kb.as_markup()


def my_period_stats_kb(active_period: str = "today") -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    _add_period_rows(kb, active_period, "my_pstat")
    kb.row(
        InlineKeyboardButton(text="🔄 Yangilash", callback_data=f"my_pstat:{active_period}"),
        InlineKeyboardButton(text="🏠 Bosh menyu", callback_data="home"),
    )
    return kb.as_markup()


def sa_period_stats_kb(
    groups: list[Group], selected_cid: int = 0, active_period: str = "today"
) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    _add_period_rows(kb, active_period, f"sa:gstat:{selected_cid}")

    if selected_cid == 0:
        # Show clickable buttons for each group (2 per row) to drill down
        btns: list[InlineKeyboardButton] = []
        for g in groups[:10]:
            icon = "📢" if g.chat_type == "channel" else "👥"
            short = g.title[:16] + ("…" if len(g.title) > 16 else "")
            btns.append(
                InlineKeyboardButton(
                    text=f"{icon} {short}",
                    callback_data=f"sa:gstat:{g.chat_id}:{active_period}",
                )
            )
        for i in range(0, len(btns), 2):
            kb.row(*btns[i : i + 2])
    else:
        kb.row(
            InlineKeyboardButton(
                text="🌐 Barcha guruhlar yig'indisi",
                callback_data=f"sa:gstat:0:{active_period}",
            ),
            InlineKeyboardButton(
                text="⚙️ Guruh sozlamasi",
                callback_data=f"grp:open:{selected_cid}:sa",
            ),
        )

    kb.row(
        InlineKeyboardButton(
            text="🔄 Yangilash", callback_data=f"sa:gstat:{selected_cid}:{active_period}"
        ),
        InlineKeyboardButton(text="📊 Umumiy Statistika", callback_data="sa:stats"),
    )
    kb.row(
        InlineKeyboardButton(text="⬅️ Admin panel", callback_data="sa:menu"),
        InlineKeyboardButton(text="🏠 Bosh menyu", callback_data="home"),
    )
    return kb.as_markup()


def ai_report_kb(active_days: int = 1) -> InlineKeyboardMarkup:
    period = {1: "today", 7: "7d", 0: "all"}.get(active_days, "today")
    return sa_period_stats_kb([], selected_cid=0, active_period=period)


def sa_stats_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(text="🔄 Yangilash", callback_data="sa:stats"),
        InlineKeyboardButton(text="📈 Guruhlar & Davr Hisoboti", callback_data="sa:gstat:0:today"),
    )
    kb.row(
        InlineKeyboardButton(text="⬅️ Admin panel", callback_data="sa:menu"),
        InlineKeyboardButton(text="🏠 Bosh menyu", callback_data="home"),
    )
    return kb.as_markup()


def ai_settings_kb(has_key: bool) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(
            text="🔑 Gemini API kalitni yangilash" if has_key else "🔑 Gemini API kalit kiritish",
            callback_data="sa:set_ai_key",
        )
    )
    if has_key:
        kb.row(
            InlineKeyboardButton(
                text="🗑 API kalitni o'chirish", callback_data="sa:clear_ai_key"
            )
        )
    kb.row(
        InlineKeyboardButton(text="⬅️ Admin panel", callback_data="sa:menu"),
        InlineKeyboardButton(text="🏠 Bosh menyu", callback_data="home"),
    )
    return kb.as_markup()


ADMIN_PERM_LABELS: tuple[tuple[str, str], ...] = (
    ("view_all_groups", "🌐 Barcha guruhlarni ko'rish"),
    ("manage_all_groups", "🛠 Barcha guruhlarni sozlash / jazolash"),
    ("view_stats", "📊 Statistika va AI hisoboti"),
    ("manage_ai_access", "👑 Guruhlarga AI ruxsati berish"),
    ("manage_global_words", "🚫 Global so'zlarni tahrirlash"),
    ("manage_global_flood", "🌊 Global Anti-Flood boshqaruvi"),
    ("manage_ai_keys", "🔑 AI API kalitlarini boshqarish"),
)


def superadmins_list_kb(
    owner_id: int,
    env_admins: set[int],
    db_admins: list[User],
    user_map: dict[int, User] | None = None,
) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    umap = user_map or {}

    if owner_id:
        ou = umap.get(owner_id)
        oname = ou.full_name if (ou and ou.full_name) else str(owner_id)
        kb.row(
            InlineKeyboardButton(
                text=f"👑 {oname[:22]} ({owner_id}) • Asosiy",
                callback_data="noop",
            )
        )

    for uid in sorted(env_admins):
        if uid == owner_id:
            continue
        eu = umap.get(uid)
        ename = eu.full_name if (eu and eu.full_name) else str(uid)
        kb.row(
            InlineKeyboardButton(
                text=f"🛡 {ename[:20]} ({uid}) • .env",
                callback_data=f"sa:adm_perm:{uid}",
            ),
            InlineKeyboardButton(
                text="⚙️ Huquqlar",
                callback_data=f"sa:adm_perm:{uid}",
            ),
        )

    for u in db_admins:
        if u.id in env_admins or u.id == owner_id:
            continue
        label = f"👤 {(u.full_name or str(u.id))[:18]} ({u.id})"
        kb.row(
            InlineKeyboardButton(text=label, callback_data=f"sa:adm_perm:{u.id}"),
            InlineKeyboardButton(text="⚙️", callback_data=f"sa:adm_perm:{u.id}"),
            InlineKeyboardButton(text="🗑", callback_data=f"sa:del_admin:{u.id}"),
        )

    kb.row(
        InlineKeyboardButton(
            text="➕ Yordamchi Admin qo'shish (ID)", callback_data="sa:add_admin"
        )
    )
    kb.row(
        InlineKeyboardButton(text="⬅️ Admin panel", callback_data="sa:menu"),
        InlineKeyboardButton(text="🏠 Bosh menyu", callback_data="home"),
    )
    return kb.as_markup()


def admin_perms_kb(target_uid: int, perms: dict[str, bool]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for key, label in ADMIN_PERM_LABELS:
        val = perms.get(key, False)
        kb.row(
            InlineKeyboardButton(
                text=f"{label}: {'✅' if val else '❌'}",
                callback_data=f"sa:adm_toggle:{target_uid}:{key}",
            )
        )
    kb.row(
        InlineKeyboardButton(text="⬅️ Adminlar ro'yxati", callback_data="sa:admins"),
        InlineKeyboardButton(text="🏠 Bosh menyu", callback_data="home"),
    )
    return kb.as_markup()


def penalties_list_kb(
    records: list[GroupWarning],
    chat_id: int,
    tab: str = "all",
    page: int = 0,
) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()

    tabs = [
        ("all", "📋 Barchasi"),
        ("ban", "🚫 Ban"),
        ("mute", "🔇 Mute"),
        ("warn", "⚠️ Ogoh."),
    ]
    kb.row(
        *[
            InlineKeyboardButton(
                text=(f"• {label} •" if key == tab else label),
                callback_data=f"pen:list:{chat_id}:{key}:0",
            )
            for key, label in tabs
        ]
    )

    per_page = 8
    total_pages = max(1, (len(records) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    chunk = records[page * per_page : (page + 1) * per_page]

    for row in chunk:
        name = (row.full_name or str(row.user_id))[:18]
        if row.is_banned:
            badge = f"🚫 {name} (Ban)"
        elif row.is_currently_muted:
            badge = f"🔇 {name} (Mute {max(1, row.mute_count)}/2)"
        else:
            badge = f"⚠️ {name} ({row.count} ogoh.)"

        kb.row(
            InlineKeyboardButton(
                text=badge,
                callback_data=f"pen:info:{chat_id}:{row.user_id}",
            ),
            InlineKeyboardButton(
                text="🔓 Chiqarish",
                callback_data=f"pen:clear:{chat_id}:{row.user_id}:{tab}:{page}",
            ),
        )

    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(
                InlineKeyboardButton(
                    text="⬅️", callback_data=f"pen:list:{chat_id}:{tab}:{page - 1}"
                )
            )
        nav.append(
            InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop")
        )
        if page < total_pages - 1:
            nav.append(
                InlineKeyboardButton(
                    text="➡️", callback_data=f"pen:list:{chat_id}:{tab}:{page + 1}"
                )
            )
        kb.row(*nav)

    kb.row(
        InlineKeyboardButton(
            text="🆔 ID orqali jazoni yechish",
            callback_data=f"pen:by_id:{chat_id}",
        )
    )
    kb.row(
        InlineKeyboardButton(
            text="⬅️ Guruh sozlamalariga qaytish",
            callback_data=f"grp:open:{chat_id}",
        )
    )
    return kb.as_markup()
