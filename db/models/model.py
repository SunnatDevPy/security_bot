from datetime import datetime, timedelta, timezone
import json
import logging

from sqlalchemy import (
    BIGINT,
    Boolean,
    DateTime,
    Integer,
    String,
    UniqueConstraint,
    case,
    delete,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.orm import Mapped, mapped_column

from db.base import Base, TimestampMixin, db

logger = logging.getLogger(__name__)

TASHKENT_TZ = timezone(timedelta(hours=5))

# Violation category -> per-category delete counter column
CATEGORY_COLUMNS: dict[str, str] = {
    "link": "del_links",
    "bad_words": "del_bad_words",
    "custom_word": "del_bad_words",
    "vacancy": "del_vacancy",
    "sales": "del_sales",
    "18plus": "del_18plus",
    "sticker": "del_stickers",
    "flood": "del_flood",
}


def _dialect_insert(model):
    """INSERT that supports ON CONFLICT for the active dialect (PostgreSQL / SQLite)."""
    name = db.engine.dialect.name
    if name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as _insert
    elif name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as _insert
    else:  # pragma: no cover
        raise RuntimeError(f"Unsupported dialect for upsert: {name}")
    return _insert(model)

DEFAULT_SUBADMIN_PERMS: dict[str, bool] = {
    "view_all_groups": True,
    "manage_all_groups": False,
    "view_stats": True,
    "manage_ai_access": False,
    "manage_global_words": False,
    "manage_global_flood": False,
    "manage_ai_keys": False,
}


def tashkent_today_str() -> str:
    return datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d")


class User(Base, TimestampMixin):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BIGINT, primary_key=True)
    username: Mapped[str | None] = mapped_column(String(128), nullable=True)
    full_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_superadmin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    admin_perms: Mapped[str | None] = mapped_column(String(512), nullable=True)

    def get_perms_dict(self) -> dict[str, bool]:
        perms = dict(DEFAULT_SUBADMIN_PERMS)
        if self.admin_perms:
            try:
                raw = json.loads(self.admin_perms)
                if isinstance(raw, dict):
                    for k in DEFAULT_SUBADMIN_PERMS:
                        if k in raw:
                            perms[k] = bool(raw[k])
            except Exception:
                pass
        return perms

    @classmethod
    async def get_admin_perms(cls, user_id: int) -> dict[str, bool]:
        async with db.session() as session:
            user = await session.get(cls, user_id)
            if user is None:
                return dict(DEFAULT_SUBADMIN_PERMS)
            return user.get_perms_dict()

    @classmethod
    async def toggle_admin_perm(cls, user_id: int, perm: str) -> dict[str, bool]:
        if perm not in DEFAULT_SUBADMIN_PERMS:
            return await cls.get_admin_perms(user_id)
        async with db.session() as session:
            user = await session.get(cls, user_id)
            if user is None:
                user = cls(id=user_id, is_superadmin=False)
                session.add(user)
            perms = user.get_perms_dict()
            perms[perm] = not perms.get(perm, False)
            user.admin_perms = json.dumps(perms)
            await session.commit()
            return perms

    @classmethod
    async def upsert(
        cls, user_id: int, username: str | None, full_name: str | None
    ) -> "User":
        async with db.session() as session:
            user = await session.get(cls, user_id)
            if user is None:
                user = cls(id=user_id, username=username, full_name=full_name)
                session.add(user)
            else:
                user.username = username
                user.full_name = full_name
            await session.commit()
            return user

    @classmethod
    async def get(cls, user_id: int) -> "User | None":
        async with db.session() as session:
            return await session.get(cls, user_id)

    @classmethod
    async def set_superadmin(cls, user_id: int, value: bool) -> "User":
        async with db.session() as session:
            user = await session.get(cls, user_id)
            if user is None:
                user = cls(id=user_id, is_superadmin=value)
                session.add(user)
            else:
                user.is_superadmin = value
            await session.commit()
            return user

    @classmethod
    async def get_superadmins(cls) -> list["User"]:
        async with db.session() as session:
            res = await session.execute(select(cls).where(cls.is_superadmin.is_(True)))
            return list(res.scalars().all())

    @classmethod
    async def count_all(cls) -> int:
        async with db.session() as session:
            res = await session.execute(select(func.count()).select_from(cls))
            return int(res.scalar() or 0)

    @classmethod
    async def count_since(cls, days: int) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).replace(tzinfo=None)
        async with db.session() as session:
            res = await session.execute(
                select(func.count())
                .select_from(cls)
                .where(cls.created_at.is_not(None), cls.created_at >= cutoff)
            )
            return int(res.scalar() or 0)


class Group(Base, TimestampMixin):
    __tablename__ = "groups"

    chat_id: Mapped[int] = mapped_column(BIGINT, primary_key=True)
    chat_type: Mapped[str] = mapped_column(String(32), default="supergroup", nullable=False)
    title: Mapped[str] = mapped_column(String(255), default="Guruh")
    username: Mapped[str | None] = mapped_column(String(128), nullable=True)
    added_by: Mapped[int | None] = mapped_column(BIGINT, nullable=True)

    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_ignored: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_bot_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # Filter toggles
    anti_link: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    anti_bad_words: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    anti_obfuscated: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    anti_mild_words: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    anti_custom_words: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    anti_flood: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    flood_limit: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    anti_vacancy: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    anti_sales: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    anti_video_ad: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    anti_18plus: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    clean_service_msg: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    anti_sticker: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    ai_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    ai_allowed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    ai_quota_limit: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    ai_quota_used: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    @property
    def ai_quota_remaining(self) -> int | None:
        if self.ai_quota_limit is None:
            return None
        return max(0, self.ai_quota_limit - (self.ai_quota_used or 0))

    # Punishment settings
    warn_limit: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    mute_minutes: Mapped[int] = mapped_column(Integer, default=1440, nullable=False)
    ban_after_mutes: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    punish_mode: Mapped[str] = mapped_column(String(24), default="mute_ban", nullable=False)
    dm_warnings: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    ad_contact: Mapped[str | None] = mapped_column(String(128), nullable=True)
    check_admins: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Owner-only: send every deleted message of this group to the Owner's DM (batched)
    log_deletions: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # Aggregate counters
    total_deleted: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_muted: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_banned: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # Per-category delete counters
    del_links: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    del_bad_words: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    del_vacancy: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    del_sales: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    del_18plus: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    del_stickers: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    del_flood: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    @classmethod
    async def upsert(
        cls,
        chat_id: int,
        title: str,
        chat_type: str | None = None,
        username: str | None = None,
        added_by: int | None = None,
        is_bot_admin: bool | None = None,
        is_active: bool | None = None,
    ) -> "Group":
        async with db.session() as session:
            group = await session.get(cls, chat_id)
            if group is None:
                group = cls(
                    chat_id=chat_id,
                    chat_type=chat_type or "supergroup",
                    title=title or "Guruh",
                    username=username,
                    added_by=added_by,
                    is_bot_admin=bool(is_bot_admin),
                    is_active=True if is_active is None else is_active,
                )
                session.add(group)
            else:
                if title:
                    group.title = title
                if chat_type:
                    group.chat_type = chat_type
                group.username = username
                if added_by is not None and group.added_by is None:
                    group.added_by = added_by
                if is_bot_admin is not None:
                    group.is_bot_admin = is_bot_admin
                if is_active is not None:
                    group.is_active = is_active
            await session.commit()
            return group

    @classmethod
    async def get(cls, chat_id: int) -> "Group | None":
        async with db.session() as session:
            return await session.get(cls, chat_id)

    @classmethod
    async def update_fields(cls, chat_id: int, **kwargs) -> "Group | None":
        async with db.session() as session:
            group = await session.get(cls, chat_id)
            if group is None:
                return None
            for k, v in kwargs.items():
                setattr(group, k, v)
            await session.commit()
            return group

    @classmethod
    async def record_event(
        cls,
        chat_id: int,
        deleted: int = 0,
        muted: int = 0,
        banned: int = 0,
        category: str | None = None,
    ) -> None:
        incs: dict[str, int] = {
            "total_deleted": deleted,
            "total_muted": muted,
            "total_banned": banned,
        }
        col = CATEGORY_COLUMNS.get(category or "")
        if col and deleted > 0:
            incs[col] = deleted
        incs = {k: v for k, v in incs.items() if v}
        if incs:
            # Atomic "x = x + n" so concurrent events never overwrite each other.
            try:
                async with db.session() as session:
                    await session.execute(
                        update(cls)
                        .where(cls.chat_id == chat_id)
                        .values({k: getattr(cls, k) + v for k, v in incs.items()})
                    )
                    await session.commit()
            except Exception:
                logger.exception("Group.record_event failed chat=%s", chat_id)
        await GroupDailyStat.record_moderation(
            chat_id, deleted=deleted, muted=muted, banned=banned, category=category
        )

    @classmethod
    async def get_all(cls) -> list["Group"]:
        async with db.session() as session:
            res = await session.execute(select(cls).order_by(cls.updated_at.desc()))
            return list(res.scalars().all())

    @classmethod
    async def get_for_admin(cls, user_id: int) -> list["Group"]:
        async with db.session() as session:
            stmt = (
                select(cls)
                .join(GroupAdmin, GroupAdmin.chat_id == cls.chat_id)
                .where(GroupAdmin.user_id == user_id, cls.is_ignored.is_(False))
                .order_by(cls.updated_at.desc())
            )
            res = await session.execute(stmt)
            return list(res.scalars().all())

    @classmethod
    async def add_ai_quota(cls, chat_id: int, amount: int) -> "Group | None":
        async with db.session() as session:
            group = await session.get(cls, chat_id)
            if group is None:
                return None
            prev_rem = 0
            if group.ai_allowed and group.ai_quota_limit is not None:
                prev_rem = max(0, group.ai_quota_limit - (group.ai_quota_used or 0))
            group.ai_quota_limit = prev_rem + max(1, amount)
            group.ai_quota_used = 0
            group.ai_allowed = True
            group.ai_enabled = True
            await session.commit()
            return group

    @classmethod
    async def set_unlimited_ai(cls, chat_id: int) -> "Group | None":
        async with db.session() as session:
            group = await session.get(cls, chat_id)
            if group is None:
                return None
            group.ai_quota_limit = None
            group.ai_quota_used = 0
            group.ai_allowed = True
            group.ai_enabled = True
            await session.commit()
            return group

    @classmethod
    async def consume_ai_quota(cls, chat_id: int, used_inc: int = 1) -> tuple[bool, "Group | None"]:
        """Atomically increments `ai_quota_used`. Returns (just_exhausted, group).
        Exactly one concurrent caller sees just_exhausted=True."""
        async with db.session() as session:
            await session.execute(
                update(cls)
                .where(cls.chat_id == chat_id)
                .values(ai_quota_used=cls.ai_quota_used + max(0, used_inc))
            )
            res = await session.execute(
                update(cls)
                .where(
                    cls.chat_id == chat_id,
                    cls.ai_allowed.is_(True),
                    cls.ai_quota_limit.is_not(None),
                    cls.ai_quota_used >= cls.ai_quota_limit,
                )
                .values(ai_allowed=False)
            )
            just_exhausted = (res.rowcount or 0) > 0
            await session.commit()
            group = await session.get(cls, chat_id, populate_existing=True)
            return just_exhausted, group

    @classmethod
    async def delete_cascade(cls, chat_id: int) -> None:
        async with db.session() as session:
            await session.execute(delete(GroupAdmin).where(GroupAdmin.chat_id == chat_id))
            await session.execute(delete(GroupWarning).where(GroupWarning.chat_id == chat_id))
            await session.execute(delete(BadWord).where(BadWord.chat_id == chat_id))
            await session.execute(delete(GroupDailyStat).where(GroupDailyStat.chat_id == chat_id))
            await session.execute(delete(cls).where(cls.chat_id == chat_id))
            await session.commit()


class GroupAdmin(Base):
    __tablename__ = "group_admins"
    __table_args__ = (UniqueConstraint("chat_id", "user_id", name="uq_group_admin"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BIGINT, index=True, nullable=False)
    user_id: Mapped[int] = mapped_column(BIGINT, index=True, nullable=False)

    @classmethod
    async def sync_admins(cls, chat_id: int, admin_ids: list[int]) -> None:
        async with db.session() as session:
            await session.execute(delete(cls).where(cls.chat_id == chat_id))
            for uid in set(admin_ids):
                session.add(cls(chat_id=chat_id, user_id=uid))
            await session.commit()

    @classmethod
    async def get_ids(cls, chat_id: int) -> set[int]:
        async with db.session() as session:
            res = await session.execute(
                select(cls.user_id).where(cls.chat_id == chat_id)
            )
            return set(res.scalars().all())

    @classmethod
    async def count_unique_clients(cls) -> int:
        async with db.session() as session:
            res = await session.execute(
                select(func.count(func.distinct(cls.user_id)))
            )
            return int(res.scalar() or 0)


class GroupWarning(Base, TimestampMixin):
    __tablename__ = "group_warnings"
    __table_args__ = (UniqueConstraint("chat_id", "user_id", name="uq_group_warn"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BIGINT, index=True, nullable=False)
    user_id: Mapped[int] = mapped_column(BIGINT, index=True, nullable=False)
    full_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    username: Mapped[str | None] = mapped_column(String(128), nullable=True)
    count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    mute_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_banned: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    muted_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_reason: Mapped[str | None] = mapped_column(String(128), nullable=True)

    @property
    def is_currently_muted(self) -> bool:
        if not self.muted_until:
            return False
        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
        target = (
            self.muted_until.astimezone(timezone.utc).replace(tzinfo=None)
            if self.muted_until.tzinfo
            else self.muted_until
        )
        return target > now_naive

    @classmethod
    async def add_warning(
        cls,
        chat_id: int,
        user_id: int,
        delta: int = 1,
        full_name: str | None = None,
        username: str | None = None,
        reason: str | None = None,
    ) -> tuple[int, int]:
        """Returns (current_warn_count, current_mute_count).

        One atomic INSERT ... ON CONFLICT (chat_id, user_id) DO UPDATE: several violations
        from the same user arriving at once (a burst of ads) used to race on a
        select-then-insert, hit uq_group_warn and lose counts."""
        new_count = cls.count + delta
        set_: dict = {
            "count": case((new_count < 0, 0), else_=new_count),
            "updated_at": func.now(),
        }
        if full_name:
            set_["full_name"] = full_name
        if username is not None:
            set_["username"] = username
        if reason:
            set_["last_reason"] = reason
        stmt = (
            _dialect_insert(cls)
            .values(
                chat_id=chat_id,
                user_id=user_id,
                full_name=full_name,
                username=username,
                count=max(0, delta),
                mute_count=0,
                is_banned=False,
                last_reason=reason,
            )
            .on_conflict_do_update(index_elements=["chat_id", "user_id"], set_=set_)
            .returning(cls.count, cls.mute_count)
        )
        async with db.session() as session:
            count, mute_count = (await session.execute(stmt)).one()
            await session.commit()
            return int(count), int(mute_count)

    @classmethod
    async def register_mute_strike(
        cls,
        chat_id: int,
        user_id: int,
        muted_until: datetime | None = None,
        full_name: str | None = None,
        username: str | None = None,
        reason: str | None = None,
    ) -> int:
        """Resets warn `count` to 0, increments `mute_count`, sets `muted_until`, returns `mute_count`."""
        naive_until = (
            muted_until.astimezone(timezone.utc).replace(tzinfo=None)
            if (muted_until and muted_until.tzinfo)
            else muted_until
        )
        async with db.session() as session:
            res = await session.execute(
                select(cls).where(cls.chat_id == chat_id, cls.user_id == user_id)
            )
            row = res.scalar_one_or_none()
            if row is None:
                row = cls(
                    chat_id=chat_id,
                    user_id=user_id,
                    full_name=full_name,
                    username=username,
                    count=0,
                    mute_count=1,
                    muted_until=naive_until,
                    last_reason=reason,
                )
                session.add(row)
            else:
                row.count = 0
                row.mute_count = (row.mute_count or 0) + 1
                if naive_until is not None:
                    row.muted_until = naive_until
                if full_name:
                    row.full_name = full_name
                if username is not None:
                    row.username = username
                if reason:
                    row.last_reason = reason
            await session.commit()
            return row.mute_count

    @classmethod
    async def mark_muted(
        cls,
        chat_id: int,
        user_id: int,
        muted_until: datetime,
        full_name: str | None = None,
        username: str | None = None,
        reason: str = "Admin /mute",
    ) -> None:
        naive_until = (
            muted_until.astimezone(timezone.utc).replace(tzinfo=None)
            if muted_until.tzinfo
            else muted_until
        )
        async with db.session() as session:
            res = await session.execute(
                select(cls).where(cls.chat_id == chat_id, cls.user_id == user_id)
            )
            row = res.scalar_one_or_none()
            if row is None:
                row = cls(
                    chat_id=chat_id,
                    user_id=user_id,
                    full_name=full_name,
                    username=username,
                    muted_until=naive_until,
                    last_reason=reason,
                )
                session.add(row)
            else:
                row.muted_until = naive_until
                if full_name:
                    row.full_name = full_name
                if username is not None:
                    row.username = username
                row.last_reason = reason
            await session.commit()

    @classmethod
    async def mark_banned(
        cls,
        chat_id: int,
        user_id: int,
        full_name: str | None = None,
        username: str | None = None,
        reason: str = "Ban",
    ) -> None:
        async with db.session() as session:
            res = await session.execute(
                select(cls).where(cls.chat_id == chat_id, cls.user_id == user_id)
            )
            row = res.scalar_one_or_none()
            if row is None:
                row = cls(
                    chat_id=chat_id,
                    user_id=user_id,
                    full_name=full_name,
                    username=username,
                    count=0,
                    mute_count=0,
                    is_banned=True,
                    muted_until=None,
                    last_reason=reason,
                )
                session.add(row)
            else:
                row.count = 0
                row.mute_count = 0
                row.is_banned = True
                row.muted_until = None
                if full_name:
                    row.full_name = full_name
                if username is not None:
                    row.username = username
                row.last_reason = reason
            await session.commit()

    @classmethod
    async def reset_all(cls, chat_id: int, user_id: int) -> None:
        async with db.session() as session:
            res = await session.execute(
                select(cls).where(cls.chat_id == chat_id, cls.user_id == user_id)
            )
            row = res.scalar_one_or_none()
            if row is not None:
                row.count = 0
                row.mute_count = 0
                row.is_banned = False
                row.muted_until = None
                row.last_reason = None
                await session.commit()

    @classmethod
    async def get_single(cls, chat_id: int, user_id: int) -> "GroupWarning | None":
        async with db.session() as session:
            res = await session.execute(
                select(cls).where(cls.chat_id == chat_id, cls.user_id == user_id)
            )
            return res.scalar_one_or_none()

    @classmethod
    async def get_penalized(
        cls, chat_id: int, tab: str = "all"
    ) -> list["GroupWarning"]:
        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
        async with db.session() as session:
            base_cond = cls.chat_id == chat_id
            if tab == "ban":
                cond = base_cond & cls.is_banned.is_(True)
            elif tab == "mute":
                cond = base_cond & cls.is_banned.is_(False) & (cls.muted_until > now_naive)
            elif tab == "warn":
                cond = (
                    base_cond
                    & cls.is_banned.is_(False)
                    & or_(cls.count > 0, cls.mute_count > 0)
                )
            else:
                cond = base_cond & or_(
                    cls.is_banned.is_(True),
                    cls.muted_until > now_naive,
                    cls.count > 0,
                    cls.mute_count > 0,
                )
            stmt = select(cls).where(cond).order_by(cls.updated_at.desc())
            res = await session.execute(stmt)
            return list(res.scalars().all())


    @classmethod
    async def get_global_penalty_counts(cls) -> dict[str, int]:
        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
        async with db.session() as session:
            res = await session.execute(select(cls))
            rows = list(res.scalars().all())
            banned = sum(1 for r in rows if r.is_banned)
            active_muted = sum(
                1 for r in rows if (not r.is_banned and r.muted_until and r.muted_until > now_naive)
            )
            warned = sum(
                1 for r in rows if (not r.is_banned and ((r.count or 0) > 0 or (r.mute_count or 0) > 0))
            )
            return {
                "banned": banned,
                "active_muted": active_muted,
                "warned": warned,
                "total_rows": len(rows),
            }


class BadWord(Base, TimestampMixin):
    __tablename__ = "bad_words"
    __table_args__ = (UniqueConstraint("chat_id", "word", name="uq_bad_word"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int | None] = mapped_column(BIGINT, index=True, nullable=True)
    word: Mapped[str] = mapped_column(String(128), nullable=False)

    @classmethod
    async def add_many(cls, words: list[str], chat_id: int | None = None) -> int:
        apostrophe_map = str.maketrans({"‘": "'", "’": "'", "ʻ": "'", "ʼ": "'", "`": "'", "´": "'"})
        cleaned = []
        seen = set()
        for w in words:
            norm = w.translate(apostrophe_map).strip().lower()
            if norm and len(norm) <= 120 and norm not in seen:
                seen.add(norm)
                cleaned.append(norm)
        if not cleaned:
            return 0

        added = 0
        async with db.session() as session:
            if chat_id is None:
                existing_stmt = select(cls.word).where(cls.chat_id.is_(None))
            else:
                existing_stmt = select(cls.word).where(cls.chat_id == chat_id)
            existing = set((await session.execute(existing_stmt)).scalars().all())

            for norm in cleaned:
                if norm not in existing:
                    session.add(cls(chat_id=chat_id, word=norm))
                    added += 1
            await session.commit()
        return added

    @classmethod
    async def get_list(cls, chat_id: int | None = None) -> list["BadWord"]:
        async with db.session() as session:
            if chat_id is None:
                stmt = select(cls).where(cls.chat_id.is_(None)).order_by(cls.word.asc())
            else:
                stmt = select(cls).where(cls.chat_id == chat_id).order_by(cls.word.asc())
            res = await session.execute(stmt)
            return list(res.scalars().all())

    @classmethod
    async def count_by_scope(cls) -> tuple[int, int]:
        async with db.session() as session:
            g_res = await session.execute(
                select(func.count()).select_from(cls).where(cls.chat_id.is_(None))
            )
            c_res = await session.execute(
                select(func.count()).select_from(cls).where(cls.chat_id.is_not(None))
            )
            return int(g_res.scalar() or 0), int(c_res.scalar() or 0)

    @classmethod
    async def delete_by_id(cls, word_id: int, chat_id: int | None = None) -> bool:
        async with db.session() as session:
            row = await session.get(cls, word_id)
            if row is None:
                return False
            if chat_id is not None and row.chat_id != chat_id:
                return False
            if chat_id is None and row.chat_id is not None:
                return False
            await session.delete(row)
            await session.commit()
            return True


class BotSetting(Base, TimestampMixin):
    __tablename__ = "bot_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(1024), nullable=False)

    @classmethod
    async def get_value(cls, key: str) -> str | None:
        async with db.session() as session:
            row = await session.get(cls, key)
            return row.value if row else None

    @classmethod
    async def set_value(cls, key: str, value: str) -> None:
        async with db.session() as session:
            row = await session.get(cls, key)
            if row is None:
                session.add(cls(key=key, value=value))
            else:
                row.value = value
            await session.commit()


class GroupDailyStat(Base):
    __tablename__ = "group_daily_stats"
    __table_args__ = (UniqueConstraint("chat_id", "stat_date", name="uq_group_daily_stat"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BIGINT, index=True, nullable=False)
    stat_date: Mapped[str] = mapped_column(String(10), index=True, nullable=False)

    messages_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    regex_caught: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ai_requests: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ai_cached: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ai_caught: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ai_429: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ai_errors: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    deleted_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    muted_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    banned_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    del_links: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    del_bad_words: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    del_vacancy: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    del_sales: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    del_18plus: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    del_stickers: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    del_flood: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    @classmethod
    async def _bump(cls, chat_id: int, incs: dict[str, int]) -> None:
        """Atomic per-day upsert: INSERT ... ON CONFLICT (chat_id, stat_date) DO UPDATE x = x + n.
        No read-modify-write, so concurrent messages never lose counts."""
        incs = {k: int(v) for k, v in incs.items() if v}
        if not incs:
            return
        today = tashkent_today_str()
        try:
            stmt = _dialect_insert(cls).values(chat_id=chat_id, stat_date=today, **incs)
            stmt = stmt.on_conflict_do_update(
                index_elements=["chat_id", "stat_date"],
                set_={k: getattr(cls, k) + stmt.excluded[k] for k in incs},
            )
            async with db.session() as session:
                await session.execute(stmt)
                await session.commit()
        except Exception:
            logger.exception("GroupDailyStat bump failed chat=%s", chat_id)

    @classmethod
    async def record(
        cls,
        chat_id: int,
        messages: int = 0,
        regex_caught: int = 0,
        ai_requests: int = 0,
        ai_cached: int = 0,
        ai_caught: int = 0,
        ai_429: int = 0,
        ai_errors: int = 0,
    ) -> None:
        await cls._bump(
            chat_id,
            {
                "messages_total": messages,
                "regex_caught": regex_caught,
                "ai_requests": ai_requests,
                "ai_cached": ai_cached,
                "ai_caught": ai_caught,
                "ai_429": ai_429,
                "ai_errors": ai_errors,
            },
        )

    @classmethod
    async def record_moderation(
        cls,
        chat_id: int,
        deleted: int = 0,
        muted: int = 0,
        banned: int = 0,
        category: str | None = None,
    ) -> None:
        incs = {"deleted_total": deleted, "muted_total": muted, "banned_total": banned}
        col = CATEGORY_COLUMNS.get(category or "")
        if col and deleted > 0:
            incs[col] = deleted
        await cls._bump(chat_id, incs)

    @classmethod
    async def get_summary(
        cls,
        days: int | None = 1,
        period: str | None = None,
        chat_id: int | None = None,
    ) -> dict[int, dict[str, int]]:
        """
        Aggregates daily telemetry & moderation counts per `chat_id`.
        `period` can be 'today', 'yesterday', '7d', '30d', or 'all' (overrides `days` if set).
        """
        now_uz = datetime.now(TASHKENT_TZ)
        today_s = now_uz.strftime("%Y-%m-%d")

        async with db.session() as session:
            stmt = select(
                cls.chat_id,
                func.sum(cls.messages_total),
                func.sum(cls.regex_caught),
                func.sum(cls.ai_requests),
                func.sum(cls.ai_cached),
                func.sum(cls.ai_caught),
                func.sum(cls.ai_429),
                func.sum(cls.ai_errors),
                func.sum(cls.deleted_total),
                func.sum(cls.muted_total),
                func.sum(cls.banned_total),
                func.sum(cls.del_links),
                func.sum(cls.del_bad_words),
                func.sum(cls.del_vacancy),
                func.sum(cls.del_sales),
                func.sum(cls.del_18plus),
                func.sum(cls.del_stickers),
                func.sum(cls.del_flood),
            ).group_by(cls.chat_id)

            if chat_id is not None:
                stmt = stmt.where(cls.chat_id == chat_id)

            if period is not None:
                if period == "today":
                    stmt = stmt.where(cls.stat_date == today_s)
                elif period == "yesterday":
                    y_s = (now_uz - timedelta(days=1)).strftime("%Y-%m-%d")
                    stmt = stmt.where(cls.stat_date == y_s)
                elif period == "7d":
                    c_s = (now_uz - timedelta(days=6)).strftime("%Y-%m-%d")
                    stmt = stmt.where(cls.stat_date >= c_s)
                elif period == "30d":
                    c_s = (now_uz - timedelta(days=29)).strftime("%Y-%m-%d")
                    stmt = stmt.where(cls.stat_date >= c_s)
                # 'all' -> no date filter
            elif days is not None:
                cutoff = (now_uz - timedelta(days=max(0, days - 1))).strftime("%Y-%m-%d")
                stmt = stmt.where(cls.stat_date >= cutoff)

            res = await session.execute(stmt)
            out: dict[int, dict[str, int]] = {}
            for row in res.fetchall():
                out[int(row[0])] = {
                    "messages_total": int(row[1] or 0),
                    "regex_caught": int(row[2] or 0),
                    "ai_requests": int(row[3] or 0),
                    "ai_cached": int(row[4] or 0),
                    "ai_caught": int(row[5] or 0),
                    "ai_429": int(row[6] or 0),
                    "ai_errors": int(row[7] or 0),
                    "deleted_total": int(row[8] or 0),
                    "muted_total": int(row[9] or 0),
                    "banned_total": int(row[10] or 0),
                    "del_links": int(row[11] or 0),
                    "del_bad_words": int(row[12] or 0),
                    "del_vacancy": int(row[13] or 0),
                    "del_sales": int(row[14] or 0),
                    "del_18plus": int(row[15] or 0),
                    "del_stickers": int(row[16] or 0),
                    "del_flood": int(row[17] or 0),
                }
            return out
