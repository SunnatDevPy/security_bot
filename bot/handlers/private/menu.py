"""/start, home and no-op callbacks."""
from aiogram import Bot, F
from aiogram.filters import CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.keyboards.inline import group_settings_kb
from bot.utils.filters import (
    can_manage_group,
    has_admin_perm,
    is_global_anti_flood_enabled,
    is_owner,
    sync_group_admins,
)
from db.models.model import BadWord, Group, GroupWarning, User
from bot.handlers.private.common import _group_settings_text, _nav_origin, _render_home, router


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
