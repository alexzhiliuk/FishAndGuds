from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import re
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import MarketingLink, MarketingVisit
from app.repositories.marketing import MarketingLinkStats, MarketingRepository
from app.services.mailings import utc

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
    ) -> MarketingVisit | None:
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

    @staticmethod
    def _resolve_date_window(
        today: date,
        tz: ZoneInfo,
        *,
        days: int | None,
        start_date: date | None,
        end_date: date | None,
    ) -> tuple[date, date, datetime | None, datetime | None, bool]:
        has_custom_range = start_date is not None or end_date is not None
        if has_custom_range:
            end_day = min(end_date or today, today)
            start_day = start_date or end_day
            if start_day > end_day:
                start_day, end_day = end_day, start_day
            if (end_day - start_day).days > 365:
                start_day = end_day - timedelta(days=365)
            since = datetime(
                start_day.year, start_day.month, start_day.day, tzinfo=tz
            ).astimezone(timezone.utc)
            next_day = end_day + timedelta(days=1)
            until = datetime(
                next_day.year, next_day.month, next_day.day, tzinfo=tz
            ).astimezone(timezone.utc)
            return start_day, end_day, since, until, True

        if days is not None:
            clamped_days = max(1, min(days, 365))
            start_day = today - timedelta(days=clamped_days - 1)
            since = datetime(
                start_day.year, start_day.month, start_day.day, tzinfo=tz
            ).astimezone(timezone.utc)
            return start_day, today, since, None, False

        return today - timedelta(days=13), today, None, None, False

    @staticmethod
    def _bucket_daily_activity(
        visits: list[tuple[int, datetime, bool]],
        registrations: list[tuple[int, datetime]],
        *,
        tz: ZoneInfo,
        selected_link_id: int | None,
    ) -> tuple[
        dict[int, dict[date, dict[str, int]]],
        dict[date, dict[str, int]],
        list[date],
    ]:
        by_link_day: dict[int, dict[date, dict[str, int]]] = {}
        selected_by_day: dict[date, dict[str, int]] = {}
        all_dates: list[date] = []

        def _empty_bucket() -> dict[str, int]:
            return {
                "visits": 0,
                "new_visitors": 0,
                "already_registered": 0,
                "registered": 0,
            }

        for row_link_id, visited_at, was_registered in visits:
            day = utc(visited_at).astimezone(tz).date()
            all_dates.append(day)
            bucket = by_link_day.setdefault(row_link_id, {}).setdefault(
                day, _empty_bucket()
            )
            bucket["visits"] += 1
            bucket["already_registered" if was_registered else "new_visitors"] += 1
            if selected_link_id is None or row_link_id == selected_link_id:
                sel = selected_by_day.setdefault(day, _empty_bucket())
                sel["visits"] += 1
                sel["already_registered" if was_registered else "new_visitors"] += 1

        for row_link_id, created_at in registrations:
            day = utc(created_at).astimezone(tz).date()
            all_dates.append(day)
            bucket = by_link_day.setdefault(row_link_id, {}).setdefault(
                day, _empty_bucket()
            )
            bucket["registered"] += 1
            if selected_link_id is None or row_link_id == selected_link_id:
                sel = selected_by_day.setdefault(day, _empty_bucket())
                sel["registered"] += 1

        return by_link_day, selected_by_day, all_dates

    @staticmethod
    def _campaign_rows(
        links: list[MarketingLink],
        stats_map: dict[int, MarketingLinkStats],
    ) -> list[dict]:
        rows = []
        for item in links:
            st = stats_map.get(item.id, MarketingLinkStats())
            rows.append(
                {
                    "id": item.id,
                    "name": item.name,
                    "code": item.code,
                    "unique_visitors": st.unique_visitors,
                    "new_visitors": st.new_visitors,
                    "registered_users": st.registered_users,
                    "not_registered_visitors": st.not_registered_visitors,
                    "already_registered_visitors": st.already_registered_visitors,
                    "conversion_percent": st.conversion_percent,
                }
            )
        rows.sort(
            key=lambda row: (
                row["unique_visitors"],
                row["registered_users"],
                row["id"],
            ),
            reverse=True,
        )
        return rows

    async def dashboard_data(
        self,
        *,
        days: int | None = 30,
        link_id: int | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        tz_name: str = "Europe/Minsk",
        now: datetime | None = None,
    ) -> dict:
        tz = ZoneInfo(tz_name)
        current = now.astimezone(tz) if now is not None else datetime.now(tz)
        today = current.date()

        links = await self.repo.list_all()
        stats_map = await self.repo.stats_for_links([item.id for item in links])
        total_users, attributed_users = await self.repo.summary_counts()
        organic_users = max(total_users - attributed_users, 0)

        selected_link_id = (
            link_id if any(item.id == link_id for item in links) else None
        )
        start_day, end_day, since, until, has_custom_range = self._resolve_date_window(
            today, tz, days=days, start_date=start_date, end_date=end_date
        )

        visits = await self.repo.visits_by_link_since(since, until=until)
        registrations = await self.repo.attributed_registrations_by_link_since(
            since, until=until
        )
        by_link_day, selected_by_day, all_dates = self._bucket_daily_activity(
            visits, registrations, tz=tz, selected_link_id=selected_link_id
        )

        if not has_custom_range and days is None and all_dates:
            start_day = min(min(all_dates), today - timedelta(days=6))
        min_date = min(all_dates) if all_dates else start_day

        daily: list[dict] = []
        cursor = start_day
        while cursor <= end_day:
            counts = selected_by_day.get(cursor)
            daily.append(
                {
                    "date": cursor.isoformat(),
                    "label": f"{cursor:%d.%m}",
                    "visits": counts["visits"] if counts else 0,
                    "new_visitors": counts["new_visitors"] if counts else 0,
                    "already_registered": counts["already_registered"] if counts else 0,
                    "registered": counts["registered"] if counts else 0,
                }
            )
            cursor += timedelta(days=1)

        daily_by_link = {
            str(row_link_id): [
                {"date": day.isoformat(), **counts}
                for day, counts in sorted(days_map.items())
            ]
            for row_link_id, days_map in by_link_day.items()
        }

        period_visits = sum(item["visits"] for item in daily)
        period_new = sum(item["new_visitors"] for item in daily)
        period_already = sum(item["already_registered"] for item in daily)
        period_registered = sum(item["registered"] for item in daily)
        period_not_registered = max(period_new - period_registered, 0)
        period_conversion = (
            min(100, round(period_registered * 100 / period_new))
            if period_new > 0
            else 0
        )

        return {
            "days": None if has_custom_range else days,
            "today": today.isoformat(),
            "min_date": min_date.isoformat(),
            "start_date": start_day.isoformat(),
            "end_date": end_day.isoformat(),
            "selected_link_id": selected_link_id,
            "summary": {
                "total_users": total_users,
                "attributed_users": attributed_users,
                "organic_users": organic_users,
                "total_visits": period_visits,
                "new_visitors": period_new,
                "registered_users": period_registered,
                "not_registered_visitors": period_not_registered,
                "already_registered_visitors": period_already,
                "conversion_percent": period_conversion,
            },
            "daily": daily,
            "daily_by_link": daily_by_link,
            "campaigns": self._campaign_rows(links, stats_map),
        }
