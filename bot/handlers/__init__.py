from aiogram import Router

from bot.handlers.group_commands import router as group_commands_router
from bot.handlers.group_events import router as group_events_router
from bot.handlers.moderation import router as moderation_router
from bot.handlers.private import router as private_router


def setup_routers() -> Router:
    root = Router()
    root.include_router(private_router)
    root.include_router(group_events_router)
    root.include_router(group_commands_router)
    root.include_router(moderation_router)
    return root
