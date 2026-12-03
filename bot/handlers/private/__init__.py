"""Private-chat control panel.

All submodules register handlers on the single `router` defined in `common`.
They are imported in the original order, because aiogram matches handlers in registration order."""
from bot.handlers.private.common import router
from bot.handlers.private import menu  # noqa: F401
from bot.handlers.private import stats  # noqa: F401
from bot.handlers.private import groups  # noqa: F401
from bot.handlers.private import words  # noqa: F401
from bot.handlers.private import superadmin  # noqa: F401
from bot.handlers.private import ai_key  # noqa: F401
from bot.handlers.private import admins  # noqa: F401
from bot.handlers.private import penalties  # noqa: F401

__all__ = ["router"]
