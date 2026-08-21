"""Measure real parser coverage against the full trial corpus.

Read-only: parses eligibility_text for every trial and reports what
fraction produced at least one leaf, broken down by category, without
writing anything to the database. Run this before trusting any coverage
claim in the README -- "looks like it works" on a handful of examples is
not the same as knowing the real number across ~1,800 trials.

Run: docker compose exec api python -m scripts.measure_parser_coverage
"""

from __future__ import annotations

import asyncio
import random

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.models.trial import Trial
from app.services.parser import parse_eligibility


async def measure() -> None:
    engine = create_async_engine(settings.database_url)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with maker() as session:
        rows = (
            await session.execute(select(Trial.id, Trial.nct_id, Trial.eligibility_text))
        ).all()

    total = len(rows)
    any_leaf = 0
    with_age = with_sex = with_lab = 0
    zero_leaf_samples: list[str] = []

    for trial_id, nct_id, text in rows:
        # A throwaway object with just the .id attribute the parser reads --
        # avoids re-fetching a full ORM Trial per row for a read-only report.
        stub = type("StubTrial", (), {"id": trial_id})()
        nodes = parse_eligibility(stub, text)
        if not nodes:
            if len(zero_leaf_samples) < 15:
                zero_leaf_samples.append(nct_id)
            continue
        any_leaf += 1
        fields = {n.field for n in nodes[0].children if n.field}
        if "age" in fields:
            with_age += 1
        if "sex" in fields:
            with_sex += 1
        if any(f.startswith("lab_values.") for f in fields):
            with_lab += 1

    await engine.dispose()

    print(f"total trials:              {total}")
    print(f"parsed >=1 leaf:           {any_leaf} ({100 * any_leaf / total:.1f}%)")
    print(f"  with an age leaf:        {with_age} ({100 * with_age / total:.1f}%)")
    print(f"  with a sex leaf:         {with_sex} ({100 * with_sex / total:.1f}%)")
    print(f"  with a lab-threshold leaf: {with_lab} ({100 * with_lab / total:.1f}%)")
    pct_zero = 100 * (total - any_leaf) / total
    print(f"parsed 0 leaves:           {total - any_leaf} ({pct_zero:.1f}%)")
    print()
    print("sample of trials that parsed to zero leaves (for manual review):")
    for nct_id in random.sample(zero_leaf_samples, min(10, len(zero_leaf_samples))):
        print(f"  {nct_id}")


if __name__ == "__main__":
    asyncio.run(measure())
