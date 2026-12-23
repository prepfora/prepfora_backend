#!/usr/bin/env python3
"""
Prefora Payment Plans Seeder
============================
Idempotently ensures the default Pro Monthly (₦1,000) and Pro Annual (₦10,000)
subscription plans exist in PostgreSQL. Safe to run automatically on startup.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))

from modules.payment_plan.service import PaymentPlanService


async def seed_pro_payment_plans_in_session(
    session: AsyncSession,
    sync_prices: bool = False,
) -> list[dict]:
    service = PaymentPlanService(session)
    plans = await service.seed_default_pro_plans(sync_prices=sync_prices)
    return [
        {
            "id": str(p.id),
            "name": p.name,
            "duration": p.duration.value,
            "amount": p.amount,
            "is_active": p.is_active,
        }
        for p in plans
    ]


async def _main() -> None:
    from common.database import AsyncSessionLocal

    sync = "--sync" in sys.argv
    async with AsyncSessionLocal() as session:
        seeded = await seed_pro_payment_plans_in_session(session, sync_prices=sync)
        for item in seeded:
            print(f"Plan ready: {item['name']} ({item['duration']}) - ₦{item['amount']:,.0f}")


if __name__ == "__main__":
    asyncio.run(_main())
