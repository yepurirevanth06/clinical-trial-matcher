"""Seed CriteriaNode rows from parsed eligibility text.

Skips any trial that already has CriteriaNode rows -- this protects the 3
hand-authored trees: load_tree() finds a root via parent_id IS NULL with no
uniqueness check, so a second root inserted for the same trial would
silently win or lose depending on row order, discarding curated criteria in
favour of a cruder auto-parsed tree. Only trials with zero existing rows
get a parsed tree written, which also makes this script safe to re-run --
a second run only touches trials that got nothing the first time (there
shouldn't be any, since parsing is deterministic, but it's a no-op either
way rather than a duplicate).

Run: docker compose exec api python -m scripts.seed_parsed_criteria
"""

from __future__ import annotations

import asyncio

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.models.criteria import CriteriaNode
from app.models.trial import Trial
from app.services.parser import parse_eligibility


async def seed() -> None:
    engine = create_async_engine(settings.database_url)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    created = skipped_existing = skipped_no_parse = 0
    async with maker() as session:
        existing_trial_ids = set(
            (await session.scalars(select(CriteriaNode.trial_id).distinct())).all()
        )
        trials = (await session.scalars(select(Trial))).all()
        print(f"seeding parsed criteria for up to {len(trials)} trial(s)")

        for trial in trials:
            if trial.id in existing_trial_ids:
                skipped_existing += 1
                continue
            nodes = parse_eligibility(trial, trial.eligibility_text)
            if not nodes:
                skipped_no_parse += 1
                continue
            # nodes is [root]; cascade="all, delete-orphan" on the children
            # relationship means adding the root adds the whole subtree.
            session.add(nodes[0])
            created += 1
            if created % 200 == 0:
                await session.commit()
                print(f"  ...{created} committed")

        await session.commit()

    await engine.dispose()
    print(
        f"seed complete: created trees for {created} trial(s), "
        f"skipped {skipped_existing} with existing criteria, "
        f"skipped {skipped_no_parse} with nothing parseable"
    )


if __name__ == "__main__":
    asyncio.run(seed())
