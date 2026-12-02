from dataclasses import dataclass
from datetime import datetime, timezone
import re
from urllib.parse import parse_qs, urlparse

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import MarketingLink
from app.repositories.marketing import MarketingLinkStats, MarketingRepository

START_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

TRANSLIT_MAP = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "д": "d",
    "е": "e",
    "ё": "e",
    "ж": "zh",
    "з": "z",
    "и": "i",
    "й": "y",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "kh",
    "ц": "ts",
    "ч": "ch",
    "ш": "sh",
    "щ": "shch",
    "ъ": "",
    "ы": "y",
    "ь": "",
    "э": "e",
    "ю": "yu",
    "я": "ya",
    "і": "i",
    "ў": "u",
}


@dataclass(frozen=True)
class MarketingLinkSummary:
    link: MarketingLink
    stats: MarketingLinkStats


@dataclass(frozen=True)
class MarketingOverview:
    total_users: int
    attributed_users: int
    organic_users: int
    items: list[MarketingLinkSummary]
    page: int
    has_next: bool


def suggest_campaign_code(name: str) -> str:
    """Build a Telegram start-parameter slug from a campaign name."""
    transliterated = "".join(TRANSLIT_MAP.get(ch, ch) for ch in name.strip().lower())
    cleaned = re.sub(r"[^a-z0-9_-]+", "_", transliterated)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_-")
    if not cleaned:
        return "campaign"
    return cleaned[:56].rstrip("_-") or "campaign"


class MarketingService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.repo = MarketingRepository(session)

    @staticmethod
    def validate_name(name: str) -> str:
        cleaned = (name or "").strip()
        if not cleaned or len(cleaned) > 200:
            raise ValueError("Введите название кампании от 1 до 200 символов.")
        return cleaned

    @staticmethod
    def normalize_code(raw_code: str) -> str:
        cleaned = (raw_code or "").strip()
        if "t.me/" in cleaned and "start=" in cleaned:
            parsed = urlparse(cleaned if "://" in cleaned else f"https://{cleaned}")
            start_values = parse_qs(parsed.query).get("start")
            if start_values:
                cleaned = start_values[0].strip()
        if not START_CODE_RE.fullmatch(cleaned):
            raise ValueError(
                "Метка должна содержать от 1 до 64 символов: латинские буквы, цифры, _ и -."
            )
        return cleaned

    @staticmethod
    def build_url(bot_username: str | None, code: str) -> str:
        username = (bot_username or "ribaigadibot").lstrip("@")
        return f"https://t.me/{username}?start={code}"

    async def generate_unique_code(self, name: str) -> str:
        base = suggest_campaign_code(name)
        candidate = base
        index = 2
        while await self.repo.by_code(candidate) is not None:
            suffix = f"_{index}"
            candidate = f"{base[: 64 - len(suffix)]}{suffix}"
            index += 1
        return candidate

    async def create_link(self, name: str, code: str | None = None) -> MarketingLink:
        clean_name = self.validate_name(name)
        if code is None:
            clean_code = await self.generate_unique_code(clean_name)
        else:
            clean_code = self.normalize_code(code)
            existing = await self.repo.by_code(clean_code)
            if existing is not None:
                raise ValueError(
                    f"Метка «{clean_code}» уже занята кампанией «{existing.name}»."
                )
        item = await self.repo.create_link(name=clean_name, code=clean_code)
        await self.session.commit()
        return item

    async def rename_link(self, link_id: int, name: str) -> MarketingLink:
        clean_name = self.validate_name(name)
        item = await self.repo.update_name(link_id, clean_name)
        if item is None:
            raise ValueError("Рекламная ссылка не найдена.")
        await self.session.commit()
        return item

    async def delete_link(self, link_id: int) -> bool:
        deleted = await self.repo.delete_link(link_id)
        if deleted:
            await self.session.commit()
        return deleted

    async def track_start(
        self, telegram_id: int, raw_payload: str | None, *, is_registered: bool
    ):
        code = (raw_payload or "").strip()
        if not code or not START_CODE_RE.fullmatch(code):
            return None
        link = await self.repo.by_code(code)
        if link is None:
            return None
        visit = await self.repo.record_visit(
            link.id,
            telegram_id,
            is_registered=is_registered,
            visited_at=datetime.now(timezone.utc),
        )
        await self.session.commit()
        return visit

    async def overview_page(self, page: int = 0, size: int = 5) -> MarketingOverview:
        page = max(page, 0)
        links, has_next = await self.repo.page(page, size=size)
        if not links and page > 0:
            page -= 1
            links, has_next = await self.repo.page(page, size=size)
        stats_map = await self.repo.stats_for_links([item.id for item in links])
        total_users, attributed_users = await self.repo.summary_counts()
        summaries = [
            MarketingLinkSummary(
                link=item,
                stats=stats_map.get(item.id, MarketingLinkStats()),
            )
            for item in links
        ]
        return MarketingOverview(
            total_users=total_users,
            attributed_users=attributed_users,
            organic_users=max(total_users - attributed_users, 0),
            items=summaries,
            page=page,
            has_next=has_next,
        )

    async def get_card(self, link_id: int) -> MarketingLinkSummary | None:
        link = await self.repo.by_id(link_id)
        if link is None:
            return None
        stats_map = await self.repo.stats_for_links([link.id])
        return MarketingLinkSummary(
            link=link,
            stats=stats_map.get(link.id, MarketingLinkStats()),
        )
