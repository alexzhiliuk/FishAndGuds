from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import case, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import MarketingLink, MarketingVisit, User


@dataclass(frozen=True)
class MarketingLinkStats:
    unique_visitors: int = 0
    total_clicks: int = 0
    new_visitors: int = 0
    registered_users: int = 0

    @property
    def already_registered_visitors(self) -> int:
        return max(self.unique_visitors - self.new_visitors, 0)

    @property
    def not_registered_visitors(self) -> int:
        return max(self.new_visitors - self.registered_users, 0)

    @property
    def conversion_percent(self) -> int:
        if self.new_visitors <= 0:
            return 0
        return min(100, round(self.registered_users * 100 / self.new_visitors))


class MarketingRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def create_link(self, *, name: str, code: str) -> MarketingLink:
        item = MarketingLink(name=name, code=code)
        self.session.add(item)
        await self.session.flush()
        return item

    async def by_id(self, link_id: int) -> MarketingLink | None:
        return await self.session.get(MarketingLink, link_id)

    async def by_code(self, code: str) -> MarketingLink | None:
        return await self.session.scalar(
            select(MarketingLink).where(MarketingLink.code == code)
        )

    async def update_name(self, link_id: int, name: str) -> MarketingLink | None:
        item = await self.by_id(link_id)
        if item is None:
            return None
        item.name = name
        await self.session.flush()
        return item

    async def delete_link(self, link_id: int) -> bool:
        item = await self.by_id(link_id)
        if item is None:
            return False
        await self.session.execute(
            update(User)
            .where(User.marketing_link_id == link_id)
            .values(marketing_link_id=None)
        )
        await self.session.delete(item)
        await self.session.flush()
        return True

    async def page(self, page: int, size: int = 5) -> tuple[list[MarketingLink], bool]:
        stmt = (
            select(MarketingLink)
            .order_by(MarketingLink.created_at.desc(), MarketingLink.id.desc())
            .offset(page * size)
            .limit(size + 1)
        )
        rows = list((await self.session.scalars(stmt)).all())
        return rows[:size], len(rows) > size

    async def list_all(self) -> list[MarketingLink]:
        return list(
            (
                await self.session.scalars(
                    select(MarketingLink).order_by(
                        MarketingLink.created_at.desc(), MarketingLink.id.desc()
                    )
                )
            ).all()
        )

    async def visits_since(
        self,
        since: datetime | None,
        link_id: int | None = None,
        until: datetime | None = None,
    ) -> list[tuple[datetime, bool]]:
        rows = await self.visits_by_link_since(since, link_id=link_id, until=until)
        return [(visited_at, was_reg) for _, visited_at, was_reg in rows]

    async def visits_by_link_since(
        self,
        since: datetime | None,
        *,
        link_id: int | None = None,
        until: datetime | None = None,
    ) -> list[tuple[int, datetime, bool]]:
        stmt = select(
            MarketingVisit.link_id,
            MarketingVisit.first_visited_at,
            MarketingVisit.was_registered_on_first_visit,
        )
        if since is not None:
            stmt = stmt.where(MarketingVisit.first_visited_at >= since)
        if until is not None:
            stmt = stmt.where(MarketingVisit.first_visited_at < until)
        if link_id is not None:
            stmt = stmt.where(MarketingVisit.link_id == link_id)
        rows = await self.session.execute(stmt)
        return [
            (int(row_link_id), visited_at, bool(was_reg))
            for row_link_id, visited_at, was_reg in rows.all()
        ]

    async def attributed_registrations_since(
        self,
        since: datetime | None,
        link_id: int | None = None,
        until: datetime | None = None,
    ) -> list[datetime]:
        rows = await self.attributed_registrations_by_link_since(
            since, link_id=link_id, until=until
        )
        return [created_at for _, created_at in rows]

    async def attributed_registrations_by_link_since(
        self,
        since: datetime | None,
        *,
        link_id: int | None = None,
        until: datetime | None = None,
    ) -> list[tuple[int, datetime]]:
        stmt = select(User.marketing_link_id, User.created_at).where(
            User.marketing_link_id.is_not(None)
        )
        if since is not None:
            stmt = stmt.where(User.created_at >= since)
        if until is not None:
            stmt = stmt.where(User.created_at < until)
        if link_id is not None:
            stmt = stmt.where(User.marketing_link_id == link_id)
        rows = await self.session.execute(stmt)
        return [
            (int(row_link_id), created_at)
            for row_link_id, created_at in rows.all()
            if row_link_id is not None
        ]

    async def record_visit(
        self,
        link_id: int,
        telegram_id: int,
        *,
        is_registered: bool,
        visited_at: datetime,
    ) -> MarketingVisit:
        visit = await self.session.scalar(
            select(MarketingVisit).where(
                MarketingVisit.link_id == link_id,
                MarketingVisit.telegram_id == telegram_id,
            )
        )
        if visit is None:
            visit = MarketingVisit(
                link_id=link_id,
                telegram_id=telegram_id,
                clicks_count=1,
                was_registered_on_first_visit=is_registered,
                first_visited_at=visited_at,
                last_visited_at=visited_at,
            )
            self.session.add(visit)
        else:
            visit.clicks_count += 1
            visit.last_visited_at = visited_at
            if not is_registered and visit.was_registered_on_first_visit:
                visit.was_registered_on_first_visit = False
        await self.session.flush()
        return visit

    async def latest_unregistered_link_id(self, telegram_id: int) -> int | None:
        return await self.session.scalar(
            select(MarketingVisit.link_id)
            .where(
                MarketingVisit.telegram_id == telegram_id,
                MarketingVisit.was_registered_on_first_visit.is_(False),
            )
            .order_by(MarketingVisit.last_visited_at.desc(), MarketingVisit.id.desc())
            .limit(1)
        )

    async def summary_counts(self) -> tuple[int, int]:
        total_users = int(await self.session.scalar(select(func.count(User.id))) or 0)
        attributed_users = int(
            await self.session.scalar(
                select(func.count(User.id)).where(User.marketing_link_id.is_not(None))
            )
            or 0
        )
        return total_users, attributed_users

    async def stats_for_links(
        self, link_ids: list[int]
    ) -> dict[int, MarketingLinkStats]:
        if not link_ids:
            return {}
        visit_rows = await self.session.execute(
            select(
                MarketingVisit.link_id,
                func.count(MarketingVisit.id),
                func.coalesce(func.sum(MarketingVisit.clicks_count), 0),
                func.count(
                    case((MarketingVisit.was_registered_on_first_visit.is_(False), 1))
                ),
            )
            .where(MarketingVisit.link_id.in_(link_ids))
            .group_by(MarketingVisit.link_id)
        )
        visit_map = {
            link_id: (int(unique), int(clicks), int(new_visitors))
            for link_id, unique, clicks, new_visitors in visit_rows.all()
        }

        user_rows = await self.session.execute(
            select(User.marketing_link_id, func.count(User.id))
            .where(User.marketing_link_id.in_(link_ids))
            .group_by(User.marketing_link_id)
        )
        user_map = {link_id: int(count) for link_id, count in user_rows.all()}

        result: dict[int, MarketingLinkStats] = {}
        for link_id in link_ids:
            unique, clicks, new_visitors = visit_map.get(link_id, (0, 0, 0))
            result[link_id] = MarketingLinkStats(
                unique_visitors=unique,
                total_clicks=clicks,
                new_visitors=new_visitors,
                registered_users=user_map.get(link_id, 0),
            )
        return result
