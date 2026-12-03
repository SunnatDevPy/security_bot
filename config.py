import os
from dataclasses import dataclass, field
from dotenv import load_dotenv

load_dotenv()


def _parse_admins(raw: str | None) -> set[int]:
    if not raw:
        return set()
    result: set[int] = set()
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            result.add(int(part))
    return result


@dataclass
class DatabaseConfig:
    DB_NAME: str | None = os.getenv("DB_NAME")
    DB_USER: str | None = os.getenv("DB_USER")
    DB_PASS: str | None = os.getenv("DB_PASS")
    DB_HOST: str | None = os.getenv("DB_HOST")
    DB_PORT: str | None = os.getenv("DB_PORT", "5432")
    DATABASE_URL: str | None = os.getenv("DATABASE_URL")

    @property
    def db_url(self) -> str:
        if self.DATABASE_URL:
            return self.DATABASE_URL
        if self.DB_HOST and self.DB_NAME and self.DB_USER:
            port = self.DB_PORT or "5432"
            return (
                f"postgresql+asyncpg://{self.DB_USER}:{self.DB_PASS}"
                f"@{self.DB_HOST}:{port}/{self.DB_NAME}"
            )
        return "postgresql+asyncpg://postgres:postgres@localhost:5432/security_bot"


def _parse_int(raw: str | None, default: int = 0) -> int:
    if not raw:
        return default
    cleaned = raw.strip()
    return int(cleaned) if cleaned.lstrip("-").isdigit() else default


@dataclass
class BotConfig:
    BOT_TOKEN: str = os.getenv("BOT_TOKEN", "")
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    OWNER_ID: int = field(default_factory=lambda: _parse_int(os.getenv("OWNER_ID"), 0))
    ADMINS: set[int] = field(
        default_factory=lambda: _parse_admins(
            os.getenv("ADMINS") or os.getenv("ADMIN")
        )
    )

    def __post_init__(self) -> None:
        if self.OWNER_ID:
            self.ADMINS.add(self.OWNER_ID)


@dataclass
class Config:
    db: DatabaseConfig = field(default_factory=DatabaseConfig)
    bot: BotConfig = field(default_factory=BotConfig)


conf = Config()
