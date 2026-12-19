"""
EverApply — Usage Report
Run: python scripts/usage_report.py
"""
import asyncio
import sys
from datetime import datetime, timedelta
from pathlib import Path

# Allow imports from project root
sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv
load_dotenv()

from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker
from sqlalchemy import select

from apps.ever_apply.models import User
from core.config import settings

# Scraper runs 4x/day on weekdays (6am, 10am, 2pm, 6pm MT), never on weekends
# Average across 30 days: (22 weekdays × 4) / 30 ≈ 2.93 runs/day
RUNS_PER_DAY = 22 * 4 / 30
# Indeed only runs on the first fetch of the day
INDEED_RUNS_PER_DAY = 22 * 1 / 30
DAYS_PER_MONTH = 30

# EVER_APPLY_DEEPSEEK_COST was estimated for 6000 scored jobs per user/month — scaled
# to the real job volume below now that LinkedIn adds its own budget
DEEPSEEK_COST_BASIS_JOBS = 6000


def indeed_jobs_per_month() -> float:
    return settings.EVER_APPLY_INDEED_MAX_JOBS * INDEED_RUNS_PER_DAY * DAYS_PER_MONTH


def linkedin_jobs_per_month() -> float:
    if not settings.EVER_APPLY_LINKEDIN_ENABLED:
        return 0
    return settings.EVER_APPLY_LINKEDIN_MAX_JOBS * RUNS_PER_DAY * DAYS_PER_MONTH


async def fetch_users():
    engine = create_async_engine(settings.DATABASE_URL)
    async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with async_session() as db:
        result = await db.execute(select(User))
        users = result.scalars().all()
    await engine.dispose()
    return users


def calculate_apify_cost(n_active: int) -> float:
    # Each source is billed at its own actor's price per 1,000 results
    cost_per_user = (
        (indeed_jobs_per_month() / 1000) * settings.EVER_APPLY_APIFY_PPR
        + (linkedin_jobs_per_month() / 1000) * settings.EVER_APPLY_LINKEDIN_PPR
    )
    return n_active * cost_per_user


def run_report(users: list, apify_balance: float, deepseek_balance: float):
    now = datetime.utcnow()
    trial_cutoff = now - timedelta(days=settings.EVER_APPLY_TRIAL_DAYS)

    free_users    = [u for u in users if u.is_whitelisted]
    paying_users  = [u for u in users if not u.is_whitelisted and u.is_paid]
    trial_users   = [u for u in users if not u.is_whitelisted and not u.is_paid and u.created_at >= trial_cutoff]
    expired_users = [u for u in users if not u.is_whitelisted and not u.is_paid and u.created_at < trial_cutoff]

    n_free    = len(free_users)
    n_trial   = len(trial_users)
    n_paying  = len(paying_users)
    n_expired = len(expired_users)
    # Costs follow the scheduler: it fetches for whitelisted, paid and in-trial users
    # with scraping on — expired trials and paused users cost nothing
    n_active  = sum(
        getattr(u, "scraping_enabled", True)
        for u in free_users + paying_users + trial_users
    )
    total     = len(users)

    monthly_revenue = n_paying * settings.EVER_APPLY_PRICE
    apify_cost      = calculate_apify_cost(n_active)
    jobs_per_month  = indeed_jobs_per_month() + linkedin_jobs_per_month()
    deepseek_per_user = settings.EVER_APPLY_DEEPSEEK_COST * jobs_per_month / DEEPSEEK_COST_BASIS_JOBS
    deepseek_cost   = n_active * deepseek_per_user
    total_cost      = apify_cost + deepseek_cost
    net_margin      = monthly_revenue - total_cost

    apify_daily    = apify_cost / DAYS_PER_MONTH if apify_cost > 0 else 0
    deepseek_daily = deepseek_cost / DAYS_PER_MONTH if deepseek_cost > 0 else 0
    apify_runway    = int(apify_balance / apify_daily) if apify_daily > 0 else None
    deepseek_runway = int(deepseek_balance / deepseek_daily) if deepseek_daily > 0 else None

    today = now.strftime("%Y-%m-%d")

    print()
    print(f"EverApply — Usage Report ({today})")
    print("=" * 44)
    print(f"Total users:         {total:>4}")
    print(f"  Free (bypassed):   {n_free:>4}")
    print(f"  Active trial:      {n_trial:>4}")
    print(f"  Paying:            {n_paying:>4}")
    print(f"  Trial expired:     {n_expired:>4}")
    print()
    print("Revenue")
    print(f"  Monthly (est):     ${monthly_revenue:>6}  ({n_paying} x ${settings.EVER_APPLY_PRICE})")
    print()
    print("API costs (est/month)")
    print(f"  Active users:      {n_active:>4}  (free + paying + trial, scraping on)")
    print(f"  Jobs/user/month:   {jobs_per_month:>4.0f}  (max, {RUNS_PER_DAY:.2f} runs/day x {DAYS_PER_MONTH} days)")
    print(f"    Indeed:          {indeed_jobs_per_month():>4.0f}  ({settings.EVER_APPLY_INDEED_MAX_JOBS} jobs/run @ ${settings.EVER_APPLY_APIFY_PPR}/1k)")
    print(f"    LinkedIn:        {linkedin_jobs_per_month():>4.0f}  ({settings.EVER_APPLY_LINKEDIN_MAX_JOBS if settings.EVER_APPLY_LINKEDIN_ENABLED else 0} jobs/run @ ${settings.EVER_APPLY_LINKEDIN_PPR}/1k)")
    print(f"  Apify:             ${apify_cost:>7.2f}  ({n_active} x ${apify_cost / n_active:.2f})" if n_active else f"  Apify:             $  0.00")
    print(f"  DeepSeek:          ${deepseek_cost:>7.2f}  ({n_active} x ${deepseek_per_user:.2f})" if n_active else f"  DeepSeek:          $  0.00")
    print(f"  Total:             ${total_cost:>7.2f}")
    print()
    if net_margin >= 0:
        print(f"Net margin (est):    ${net_margin:.2f}/month")
    else:
        print(f"Net margin (est):    -${abs(net_margin):.2f}/month  *** LOSS ***")
    print()
    print("Balances")
    print(f"  Apify:             ${apify_balance:.2f}")
    if apify_runway is not None:
        print(f"    Runway:          ~{apify_runway} days  (${apify_daily:.2f}/day)")
    else:
        print(f"    Runway:          N/A (no active users)")
    print(f"  DeepSeek:          ${deepseek_balance:.2f}")
    if deepseek_runway is not None:
        print(f"    Runway:          ~{deepseek_runway} days  (${deepseek_daily:.2f}/day)")
    else:
        print(f"    Runway:          N/A (no active users)")
    print()


async def main():
    print("\nFetching users from database...")
    users = await fetch_users()

    print(f"Found {len(users)} user(s).\n")

    # Balances come straight from the providers; type them in only if a lookup fails
    from apps.ever_apply.services.usage_report import _apify_usage, _deepseek_balance
    try:
        apify = await _apify_usage()
        apify_balance = apify["limit"] - apify["used"]
        print(f"Apify: ${apify['used']:.2f} used of ${apify['limit']:.2f} this cycle")
    except Exception:
        apify_balance = float(input("Apify lookup failed — current balance ($): ") or 0)
    try:
        deepseek_balance = await _deepseek_balance()
        print(f"DeepSeek: ${deepseek_balance:.2f} balance")
    except Exception:
        deepseek_balance = float(input("DeepSeek lookup failed — current balance ($): ") or 0)

    run_report(users, apify_balance, deepseek_balance)


if __name__ == "__main__":
    asyncio.run(main())
