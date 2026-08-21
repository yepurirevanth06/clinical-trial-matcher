"""Backfill eligibility_text for trials synced before the field was persisted.

sync.py used to fetch eligibility_text from CT.gov and then discard it before
insert. Trials already in the DB never got it written, and re-running a
condition-based sync isn't practical here: the trials table spans over 2,000
distinct condition strings, so there's no small set of `query.cond` values
that would touch every row. Fetching by nct_id instead touches exactly the
rows that exist, no more, no less.

This does a targeted UPDATE rather than the sync task's upsert on purpose:
re-running the full upsert would also overwrite title/status/conditions/etc
with whatever CT.gov reports today, which may have drifted from what this
dev DB was seeded and tested against. Only eligibility_text is missing, so
only eligibility_text gets written.

Run: docker compose exec api python -m scripts.backfill_eligibility_text
"""

from __future__ import annotations

import asyncio

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.models.trial import Trial
from app.services.ctgov import ClinicalTrialsClient


async def backfill() -> None:
    engine = create_async_engine(settings.database_url)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    client = ClinicalTrialsClient()

    updated = 0
    async with maker() as session:
        stmt = select(Trial.nct_id).where(Trial.eligibility_text.is_(None))
        nct_ids = (await session.scalars(stmt)).all()
        print(f"backfilling eligibility_text for {len(nct_ids)} trial(s)")

        seen: set[str] = set()
        async for study in client.iter_studies_by_ids(list(nct_ids)):
            nct_id = study.get("nct_id")
            text = study.get("eligibility_text")
            if not nct_id or not text:
                continue
            seen.add(nct_id)
            await session.execute(
                update(Trial).where(Trial.nct_id == nct_id).values(eligibility_text=text)
            )
            updated += 1
            if updated % 200 == 0:
                await session.commit()
                print(f"  ...{updated} committed")

        await session.commit()
        missing_upstream = len(set(nct_ids) - seen)

    await engine.dispose()
    print(f"backfill complete: updated {updated}, {missing_upstream} not found upstream")


if __name__ == "__main__":
    asyncio.run(backfill())
