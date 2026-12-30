"""The total on the screen is calculated in the browser, the saved one by the server. They must never differ."""
from __future__ import annotations

import json
import random

from app import assets
from app.domain.billing import line_amounts
from app.domain.values import parse_money, parse_percent, parse_qty


def _random_line(rng: random.Random) -> dict[str, float]:
    return {
        "qty": rng.choice([rng.randint(1, 500), round(rng.uniform(0.001, 50), 3), rng.randint(1, 9_999_999)]),
        "ptr": rng.choice([0, rng.randint(1, 999), round(rng.uniform(0, 5000), 2), round(rng.uniform(0, 100), 5), 0.005, 1.005, 2.675]),
        "bonus_pct": rng.choice([0, 10, 33.33, round(rng.uniform(0, 100), 2), 100]),
        "discount_pct": rng.choice([0, 5, 2.5, round(rng.uniform(0, 100), 2), 100]),
        "gst_pct": rng.choice([0, 5, 12, 18, 28, round(rng.uniform(0, 100), 2)]),
    }


def test_browser_and_server_calculate_the_same(visit):
    rng = random.Random(7)
    lines = [_random_line(rng) for _ in range(20_000)]
    in_browser = visit().page.evaluate(
        """async ([address, lines]) => {
            const { lineAmounts, toRupees } = await import(address);
            return JSON.stringify(JSON.parse(lines).map((line) => {
                const { gross, bonus, discount, tax, total } = lineAmounts(line);
                return [gross, bonus, discount, tax, total].map(toRupees);
            }));
        }""",
        [f"/assets/{assets.version()}/js/money.js", json.dumps(lines)],
    )
    for line, amounts in zip(lines, json.loads(in_browser), strict=True):
        percents = [parse_percent(line[key], key) for key in ("bonus_pct", "discount_pct", "gst_pct")]
        server = line_amounts(parse_qty(line["qty"]), parse_money(line["ptr"]), *percents)
        assert amounts == [server[key] for key in ("gross", "bonus_amount", "discount_amount", "tax_amount", "line_total")], line
