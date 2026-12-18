"""Reports to the bot Owner's private chat.

* Deletion log: per group (Group.log_deletions), deleted messages are batched and sent
  silently every DELETION_FLUSH_S seconds, so a busy group sends one message per batch
  instead of one per deletion.
* Error alerts: ERROR-level log records and Gemini failures are sent to the Owner,
  at most once per ALERT_WINDOW_S for the same kind of error, with a count of the
  repeats that were held back.
"""
import asyncio
from datetime import datetime
import html
import logging
import time

from aiogram import Bot
from aiogram.types import Message

from config import conf
from db.models.model import TASHKENT_TZ, BotSetting

logger = logging.getLogger(__name__)

DELETION_FLUSH_S = 120.0
ALERT_WINDOW_S = 15 * 60.0
_MAX_TEXT_CHARS = 280
_MAX_MESSAGE_CHARS = 3800  # Telegram limit is 4096

_bot: Bot | None = None
_pending: list[str] = []
_flush_task: asyncio.Task | None = None
_alert_last: dict[str, float] = {}
_alert_held: dict[str, int] = {}
_tasks: set[asyncio.Task] = set()

# Error alerts are opt-in: the Owner switches them on in the Super-Admin panel.
ALERTS_SETTING_KEY = "OWNER_ERROR_ALERTS"
_alerts_enabled = False


async def load_settings() -> None:
    """Reads the alert switch from the DB (called at startup)."""
    global _alerts_enabled
    try:
        _alerts_enabled = (await BotSetting.get_value(ALERTS_SETTING_KEY)) == "1"
    except Exception as exc:
        logger.warning("Could not read %s: %s", ALERTS_SETTING_KEY, exc)
        _alerts_enabled = False


def alerts_enabled() -> bool:
    return _alerts_enabled


async def set_alerts_enabled(enabled: bool) -> None:
    global _alerts_enabled
    await BotSetting.set_value(ALERTS_SETTING_KEY, "1" if enabled else "0")
    _alerts_enabled = enabled
    _alert_last.clear()
    _alert_held.clear()

CATEGORY_LABELS = {
    "18plus": "🔞 18+",
    "link": "🔗 Reklama/Link",
    "bad_words": "🤬 So'kinish",
    "custom_word": "🚫 Taqiqlangan so'z",
    "vacancy": "💼 Vakansiya",
    "sales": "🛒 Sotuv",
    "sticker": "🎭 Stiker",
    "flood": "🌊 Flood",
}


def setup(bot: Bot) -> None:
    """Called once at startup: remembers the bot and starts forwarding ERROR logs."""
    global _bot
    _bot = bot
    root = logging.getLogger()
    if not any(isinstance(h, _OwnerAlertHandler) for h in root.handlers):
        root.addHandler(_OwnerAlertHandler(level=logging.ERROR))


def _run(coro) -> None:
    try:
        task = asyncio.get_running_loop().create_task(coro)
    except RuntimeError:
        coro.close()
        return
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _send(text: str, *, silent: bool) -> None:
    owner_id = conf.bot.OWNER_ID
    if _bot is None or not owner_id:
        return
    try:
        await _bot.send_message(
            owner_id,
            text,
            parse_mode="HTML",
            disable_notification=silent,
            disable_web_page_preview=True,
        )
    except Exception as exc:  # never log at ERROR here: that would alert about the alert
        logger.warning("Owner report not delivered: %s", exc)


# ---------------------------------------------------------------- deletion log


def _media_label(message: Message) -> str:
    for attr, label in (
        ("video", "🎬 video"),
        ("photo", "🖼 rasm"),
        ("animation", "🎞 GIF"),
        ("video_note", "⭕ video-xabar"),
        ("document", "📎 fayl"),
        ("audio", "🎵 audio"),
        ("voice", "🎤 ovozli xabar"),
        ("sticker", "🎭 stiker"),
    ):
        if getattr(message, attr, None):
            return label
    return ""


def _shorten(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= _MAX_TEXT_CHARS else text[: _MAX_TEXT_CHARS - 1] + "…"


def report_deletion(
    message: Message,
    group,
    category: str,
    *,
    source: str,
    is_edit: bool = False,
    count: int = 1,
) -> None:
    """Queues one deleted message for the Owner. `source` is 'regex', 'AI' or 'flood'.
    Never raises: a reporting problem must not interrupt moderation."""
    if not getattr(group, "log_deletions", False) or _bot is None or not conf.bot.OWNER_ID:
        return
    try:
        _queue_deletion(message, group, category, source, is_edit, count)
    except Exception as exc:
        logger.warning("Deletion report skipped: %r", exc)


def _queue_deletion(message, group, category, source, is_edit, count) -> None:

    chat = message.chat
    title = html.escape(chat.title or getattr(group, "title", None) or str(chat.id))
    when = datetime.now(TASHKENT_TZ).strftime("%H:%M")

    who = ""
    user = message.from_user
    if message.sender_chat is not None and (user is None or user.is_bot):
        sc = message.sender_chat
        who = html.escape(sc.title or str(sc.id)) + (f" (@{sc.username})" if sc.username else "")
    elif user is not None:
        name = html.escape(user.full_name or str(user.id))
        uname = f" @{user.username}" if user.username else ""
        who = f'<a href="tg://user?id={user.id}">{name}</a>{uname} · <code>{user.id}</code>'

    tags = [CATEGORY_LABELS.get(category, category), source]
    if is_edit:
        tags.append("tahrirlangan")
    if count > 1:
        tags.append(f"{count} ta xabar")
    if message.media_group_id:
        tags.append("albom")

    body = message.text or message.caption or ""
    media = _media_label(message)
    content_parts = []
    if media:
        content_parts.append(f"[{media}]")
    if body:
        content_parts.append(f"<i>{html.escape(_shorten(body))}</i>")
    content = " ".join(content_parts) or "<i>(matnsiz)</i>"

    entry = f"🗑 <b>{title}</b> · {when} · {' · '.join(tags)}\n"
    if who:
        entry += f"👤 {who}\n"
    entry += f"💬 {content}"
    _pending.append(entry)

    global _flush_task
    if _flush_task is None or _flush_task.done():
        try:
            _flush_task = asyncio.get_running_loop().create_task(_flush_later())
        except RuntimeError:
            pass


async def _flush_later() -> None:
    await asyncio.sleep(DELETION_FLUSH_S)
    await flush_deletions()


async def flush_deletions() -> None:
    """Sends everything queued so far, split into Telegram-sized silent messages."""
    if not _pending:
        return
    entries = _pending[:]
    _pending.clear()
    header = f"🧾 <b>O'chirilgan xabarlar</b> ({len(entries)} ta)\n\n"
    chunk = header
    for entry in entries:
        if len(chunk) + len(entry) + 2 > _MAX_MESSAGE_CHARS and chunk != header:
            await _send(chunk.rstrip(), silent=True)
            chunk = ""
        chunk += entry + "\n\n"
    if chunk.strip():
        await _send(chunk.rstrip(), silent=True)


# ---------------------------------------------------------------- error alerts


def alert(key: str, title: str, details: str = "", *, critical: bool = False) -> None:
    """Sends an error alert to the Owner, at most once per ALERT_WINDOW_S for the same `key`.
    When `critical=True` (e.g. dead API key or all keys out of quota), delivers even if general alerts are off."""
    if (not _alerts_enabled and not critical) or _bot is None or not conf.bot.OWNER_ID:
        return
    now = time.monotonic()
    last = _alert_last.get(key)
    if last is not None and now - last < ALERT_WINDOW_S:
        _alert_held[key] = _alert_held.get(key, 0) + 1
        return
    held = _alert_held.pop(key, 0)
    _alert_last[key] = now

    text = f"⚠️ <b>{html.escape(title)}</b>"
    if details:
        text += f"\n<pre>{html.escape(details[:1500])}</pre>"
    if held:
        text += f"\n<i>Oldingi xabardan beri yana {held} marta takrorlandi.</i>"
    text += f"\n🕒 {datetime.now(TASHKENT_TZ).strftime('%d.%m %H:%M:%S')}"
    _run(_send(text, silent=False))


# aiogram logs every failed getUpdates at ERROR and retries a second later; a single
# "connection reset" is normal network noise. Alert only when it keeps failing.
POLLING_FAILS_TO_ALERT = 3
POLLING_FAIL_WINDOW_S = 300.0
_polling_fail_times: list[float] = []


def _is_polling_blip(record: logging.LogRecord) -> bool:
    """True for a transient getUpdates failure that should not alert (yet)."""
    if record.name != "aiogram.dispatcher" or not str(record.msg).startswith("Failed to fetch updates"):
        return False
    now = time.monotonic()
    _polling_fail_times[:] = [t for t in _polling_fail_times if now - t < POLLING_FAIL_WINDOW_S]
    _polling_fail_times.append(now)
    return len(_polling_fail_times) < POLLING_FAILS_TO_ALERT


class _OwnerAlertHandler(logging.Handler):
    """Forwards ERROR-level log records (unhandled handler errors, failed DB writes, ...)."""

    def emit(self, record: logging.LogRecord) -> None:
        if record.name == logger.name:
            return
        if _is_polling_blip(record):
            return
        try:
            details = record.getMessage()
            if record.exc_info and record.exc_info[1] is not None:
                exc = record.exc_info[1]
                details += f"\n{type(exc).__name__}: {exc}"
            # Group by logger + message template, so "same error, other user" is one alert.
            alert(
                key=f"log:{record.name}:{record.msg}",
                title=f"Botda xatolik ({record.name})",
                details=details,
            )
        except Exception:
            pass
