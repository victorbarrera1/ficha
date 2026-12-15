"""Money in, model cost out: is your AI app making money?"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .core import Ficha

_CENTS = Decimal("0.01")


@dataclass(frozen=True)
class FeatureUsage:
    feature: str
    requests: int
    credits: int
    cost_usd: Decimal


@dataclass(frozen=True)
class Report:
    """Totals for a period. Amounts in USD are only as good as the costs you report."""

    since: float | None
    until: float | None
    users: int
    paid_orders: int
    revenue: dict[str, Decimal]
    credits_sold: int
    credits_granted: int
    credits_free: int
    credits_spent: int
    credits_unpaid: int
    credits_outstanding: int
    cost_usd: Decimal
    features: list[FeatureUsage] = field(default_factory=list)
    revenue_usd: Decimal | None = None
    missing_rates: list[str] = field(default_factory=list)

    @property
    def margin_usd(self) -> Decimal | None:
        """Revenue minus model cost, when every currency has a USD rate."""
        return None if self.revenue_usd is None else self.revenue_usd - self.cost_usd

    def as_text(self) -> str:
        """A short report for the terminal."""
        money = ", ".join(f"{amount} {code}" for code, amount in sorted(self.revenue.items()))
        lines = [
            f"Users:               {self.users}",
            f"Paid orders:         {self.paid_orders}",
            f"Revenue:             {money or '0'}",
            f"Credits sold:        {self.credits_sold:,}",
            f"Credits given free:  {self.credits_free + self.credits_granted:,}",
            f"Credits spent:       {self.credits_spent:,}",
            f"Credits not covered: {self.credits_unpaid:,}",
            f"Credits still owed:  {self.credits_outstanding:,}",
            f"Model cost:          {self.cost_usd.quantize(_CENTS)} USD",
        ]
        if self.revenue_usd is not None:
            lines.append(f"Revenue in USD:      {self.revenue_usd.quantize(_CENTS)} USD")
            margin = self.margin_usd or Decimal(0)
            lines.append(f"Margin:              {margin.quantize(_CENTS)} USD")
        elif self.missing_rates:
            missing = ", ".join(self.missing_rates)
            lines.append(f"Margin:              add [report] usd_rates for {missing}")
        if self.features:
            lines.append("")
            lines.append("By feature:")
            for item in self.features:
                lines.append(
                    f"  {item.feature:<18} {item.requests:>6} requests "
                    f"{item.credits:>9,} credits {item.cost_usd.quantize(_CENTS):>9} USD"
                )
        return "\n".join(lines)


def build_report(ficha: Ficha, since: float | None = None, until: float | None = None) -> Report:
    """Add up the ledger and paid orders between ``since`` and ``until`` (Unix times)."""
    low = float("-inf") if since is None else since
    high = float("inf") if until is None else until
    with ficha.store.tx() as conn:
        users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        entries = conn.execute(
            "SELECT kind, delta, feature, cost_usd FROM entries "
            "WHERE created_at >= ? AND created_at < ?",
            (low, high),
        ).fetchall()
        orders = conn.execute(
            "SELECT amount, currency FROM orders "
            "WHERE status = 'paid' AND paid_at >= ? AND paid_at < ?",
            (low, high),
        ).fetchall()
        unpaid = conn.execute(
            "SELECT COALESCE(SUM(overage), 0) FROM holds "
            "WHERE status = 'settled' AND created_at >= ? AND created_at < ?",
            (low, high),
        ).fetchone()[0]
        outstanding = conn.execute("SELECT COALESCE(SUM(delta), 0) FROM entries").fetchone()[0]

    totals = {"purchase": 0, "grant": 0, "allowance": 0, "charge": 0}
    cost = Decimal(0)
    features: dict[str, list] = {}
    for row in entries:
        totals[row["kind"]] = totals.get(row["kind"], 0) + row["delta"]
        if row["kind"] == "charge":
            item_cost = Decimal(row["cost_usd"]) if row["cost_usd"] else Decimal(0)
            cost += item_cost
            item = features.setdefault(row["feature"] or "-", [0, 0, Decimal(0)])
            item[0] += 1
            item[1] -= row["delta"]
            item[2] += item_cost

    revenue: dict[str, Decimal] = {}
    for row in orders:
        revenue[row["currency"]] = revenue.get(row["currency"], Decimal(0)) + Decimal(row["amount"])

    rates = {"USD": Decimal(1), **ficha.config.usd_rates}
    missing = sorted(code for code in revenue if code not in rates)
    revenue_usd = None
    if not missing:
        revenue_usd = sum((amount * rates[code] for code, amount in revenue.items()), Decimal(0))

    return Report(
        since=since,
        until=until,
        users=users,
        paid_orders=len(orders),
        revenue=revenue,
        credits_sold=totals["purchase"],
        credits_granted=totals["grant"],
        credits_free=totals["allowance"],
        credits_spent=-totals["charge"],
        credits_unpaid=unpaid,
        credits_outstanding=outstanding,
        cost_usd=cost,
        features=[
            FeatureUsage(name, *values)
            for name, values in sorted(features.items(), key=lambda kv: -kv[1][1])
        ],
        revenue_usd=revenue_usd,
        missing_rates=missing,
    )
