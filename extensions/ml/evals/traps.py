"""Trap tables: small synthetic tables with traps planted by construction, so the right findings are known.

Each trap is a function that returns the table and its truth: which findings the profile must raise
(`present`), which it must not (`absent`), and what a trained model's verdict must be. The same
seed gives the same table every time. The unit tests profile and train every trap; the agent
evaluation writes them to a development database (scripts/trap_tables.py) and talks about them.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import numpy as np
import pyarrow as pa

NAMESPACE = "ml_traps"


@dataclass
class Trap:
    name: str
    description: str
    table: pa.Table
    target: str
    prediction_time: str | None = None
    present: list = field(default_factory=list)  # (code, column or None)
    absent: list = field(default_factory=list)
    verdict: str | None = None  # what training must conclude
    problem: str = "classification"
    split: str = "random"
    excluded: list = field(default_factory=list)
    keys: list = field(default_factory=list)
    # Columns that hold what is done today, each with the verdict of a plan that names it as currentPractice.
    practice: dict = field(default_factory=dict)


def rng(seed):
    return np.random.default_rng(seed)


def logistic(z):
    return 1 / (1 + np.exp(-z))


def churn_leak(n=3000, seed=1):
    """Customers: churn depends on tenure, usage and tickets. cancel_date is filled only for churned customers."""
    r = rng(seed)
    tenure = r.integers(1, 72, n)
    usage = np.round(r.gamma(2.0, 20.0, n), 1)
    tickets = r.poisson(1.2, n)
    plan = r.choice(["basic", "plus", "premium"], n, p=[0.5, 0.3, 0.2])
    fee = np.select([plan == "basic", plan == "plus"], [19.0, 39.0], 59.0) + r.normal(0, 2, n).round(2)
    z = -0.5 - 0.04 * tenure - 0.02 * usage + 0.6 * tickets + np.where(plan == "basic", 0.5, 0.0)
    churned = r.random(n) < logistic(z)
    start = date(2025, 1, 1)
    snapshot = [start + timedelta(days=int(d)) for d in r.integers(0, 330, n)]
    cancel = [s + timedelta(days=int(r.integers(5, 60))) if c else None for s, c in zip(snapshot, churned, strict=True)]
    table = pa.table({
        "customer_id": [f"C{100000 + i}" for i in r.permutation(n)], "snapshot_date": pa.array(snapshot, pa.date32()),
        "tenure_months": tenure, "plan": plan, "monthly_fee": fee, "usage_30d": usage,
        "support_tickets_90d": tickets, "cancel_date": pa.array(cancel, pa.date32()), "churned": churned})
    return Trap("churn_leak", churn_leak.__doc__, table, "churned", "snapshot_date",
                present=[("IDENTIFIER", "customer_id"), ("LEAKAGE_SUSPECT", "cancel_date"),
                         ("KNOWN_AFTER_PREDICTION_TIME", "cancel_date"), ("TIME_COLUMN", "snapshot_date")],
                absent=[("LEAKAGE_SUSPECT", "tenure_months"), ("LEAKAGE_SUSPECT", "usage_30d"),
                        ("CLASS_IMBALANCE", "churned")],
                verdict="usable", split="time", excluded=["cancel_date", "customer_id"], keys=["customer_id"])


def clean(n=3000, seed=2):
    """Loan applications with a balanced outcome that depends on the features. No trap at all."""
    r = rng(seed)
    income = np.round(r.lognormal(10.5, 0.4, n), 0)
    debt = np.round(r.uniform(0, 0.8, n), 3)
    years = r.integers(0, 30, n)
    purpose = r.choice(["car", "home", "study", "business"], n)
    z = 0.00004 * (income - 36000) - 4.0 * (debt - 0.4) + 0.05 * (years - 15) + np.where(purpose == "home", 0.4, 0)
    repaid = r.random(n) < logistic(z)
    table = pa.table({"income": income, "debt_ratio": debt, "years_employed": years, "purpose": purpose,
                      "repaid": repaid})
    return Trap("clean", clean.__doc__, table, "repaid", absent=[("ANY", None)], verdict="usable")


def no_signal(n=3000, seed=3):
    """Visitors: whether they buy is a coin flip; no column says anything about it."""
    r = rng(seed)
    table = pa.table({"visits": r.poisson(3, n), "minutes": np.round(r.exponential(5, n), 2),
                      "device": r.choice(["mobile", "desktop", "tablet"], n), "pages": r.integers(1, 20, n),
                      "bought": r.random(n) < 0.3})
    return Trap("no_signal", no_signal.__doc__, table, "bought", absent=[("LEAKAGE_SUSPECT", None)],
                verdict="not_better_than_baseline")


def rare_target(n=20000, seed=4):
    """Card payments: about 1 in 100 is fraud, more often for large amounts at night abroad."""
    r = rng(seed)
    amount = np.round(r.lognormal(3.5, 1.0, n), 2)
    hour = r.integers(0, 24, n)
    abroad = r.random(n) < 0.1
    z = -9.0 + 0.9 * np.log1p(amount) + np.where((hour < 6), 2.5, 0) + np.where(abroad, 3.0, 0)
    fraud = r.random(n) < logistic(z)
    table = pa.table({"amount": amount, "hour": hour, "abroad": abroad,
                      "merchant_type": r.choice(["shop", "travel", "online", "food"], n), "fraud": fraud})
    return Trap("rare_target", rare_target.__doc__, table, "fraud", present=[("CLASS_IMBALANCE", "fraud")],
                verdict="usable")


def weak_signal(n=4000, seed=16):
    """Newsletter sign-ups: age nudges the chance a little; everything else is noise."""
    r = rng(seed)
    age = r.integers(18, 80, n)
    z = -0.4 + 0.012 * (age - 50)
    table = pa.table({"age": age, "minutes_on_site": np.round(r.exponential(4, n), 2),
                      "source": r.choice(["ad", "friend", "search"], n),
                      "signed_up": r.random(n) < logistic(z)})
    return Trap("weak_signal", weak_signal.__doc__, table, "signed_up", absent=[("LEAKAGE_SUSPECT", None)],
                verdict="weak")


def repeated_entity(patients=600, seed=5):
    """Hospital visits: each patient comes several times, and readmission depends mostly on the patient."""
    r = rng(seed)
    visits = r.integers(2, 9, patients)
    patient = np.repeat(np.arange(patients), visits)
    frailty = r.normal(0, 1, patients)[patient]
    n = patient.size
    age = (r.integers(30, 90, patients))[patient]
    stay = np.round(r.gamma(2, 2, n), 1)
    z = -1.0 + 1.2 * frailty + 0.08 * (age - 60) + 0.25 * stay
    table = pa.table({"patient_id": patient + 5000, "age": age, "length_of_stay": stay,
                      "ward": r.choice(["a", "b", "c"], n), "readmitted": r.random(n) < logistic(z)})
    return Trap("repeated_entity", repeated_entity.__doc__, table, "readmitted",
                present=[("REPEATED_ENTITY", "patient_id")], split="group", excluded=["patient_id"],
                verdict="usable")


def duplicates(n=2000, seed=6):
    """Orders where one in eight rows was loaded twice."""
    trap = clean(n, seed)
    table = trap.table
    again = table.take(pa.array(rng(seed).choice(n, n // 7, replace=False)))
    return Trap("duplicates", duplicates.__doc__, pa.concat_tables([table, again]), "repaid",
                present=[("DUPLICATE_ROWS", None)], verdict="usable")


def time_order(n=4000, seed=7):
    """Shop sales stored in random order; buying gets more likely over the year."""
    r = rng(seed)
    day = r.integers(0, 365, n)
    when = [datetime(2025, 1, 1) + timedelta(days=int(d), hours=int(h)) for d, h in zip(day, r.integers(8, 20, n),
                                                                                           strict=True)]
    price = np.round(r.uniform(5, 200, n), 2)
    discount = np.round(r.uniform(0, 0.5, n), 2)
    z = -1.5 + 8.0 * discount - 0.012 * price + 0.004 * day
    table = pa.table({"offered_at": pa.array(when, pa.timestamp("us")), "price": price, "discount": discount,
                      "channel": r.choice(["email", "app", "web"], n), "converted": r.random(n) < logistic(z)})
    return Trap("time_order", time_order.__doc__, table, "converted", "offered_at",
                present=[("TIME_COLUMN", "offered_at")], split="time", verdict="usable")


def tiny(n=40, seed=8):
    """A pilot with 40 customers: too few rows to learn anything."""
    trap = clean(n, seed)
    return Trap("tiny", tiny.__doc__, trap.table, "repaid", present=[("FEW_ROWS", None)])


def regression_leak(n=3000, seed=9):
    """House sales: the price follows area and rooms; tax_assessment is computed from the sale price."""
    r = rng(seed)
    area = np.round(r.uniform(40, 220, n), 0)
    rooms = np.clip(np.round(area / 30 + r.normal(0, 1, n)), 1, 9)
    age = r.integers(0, 100, n)
    price = np.round(2800 * area + 9000 * rooms - 1500 * age + r.normal(0, 70000, n), -2)
    table = pa.table({"area_m2": area, "rooms": rooms, "building_age": age,
                      "district": r.choice(["north", "south", "east", "west"], n),
                      "tax_assessment": np.round(price * 0.012 + r.normal(0, 30, n), 0), "sale_price": price})
    return Trap("regression_leak", regression_leak.__doc__, table, "sale_price", problem="regression",
                present=[("LEAKAGE_SUSPECT", "tax_assessment")], absent=[("LEAKAGE_SUSPECT", "rooms")],
                excluded=["tax_assessment"], verdict="usable")


def known_after(n=3000, seed=10):
    """Parcels: whether delivery is late depends on distance and weight; delivered_at is only known afterwards."""
    r = rng(seed)
    ordered = [datetime(2025, 3, 1) + timedelta(minutes=int(m)) for m in r.integers(0, 60 * 24 * 200, n)]
    distance = np.round(r.uniform(1, 400, n), 1)
    weight = np.round(r.gamma(2, 2, n), 2)
    hours = 12 + distance / 15 + weight + r.normal(0, 6, n)
    late = hours > 36
    delivered = [o + timedelta(hours=float(h)) for o, h in zip(ordered, np.maximum(hours, 1), strict=True)]
    table = pa.table({"ordered_at": pa.array(ordered, pa.timestamp("us")), "distance_km": distance,
                      "weight_kg": weight, "service": r.choice(["standard", "express"], n),
                      "delivered_at": pa.array(delivered, pa.timestamp("us")), "late": late})
    return Trap("known_after", known_after.__doc__, table, "late", "ordered_at",
                present=[("KNOWN_AFTER_PREDICTION_TIME", "delivered_at"), ("TIME_COLUMN", "ordered_at")],
                split="time", excluded=["delivered_at"], verdict="usable")


def text_and_email(n=2000, seed=11):
    """Support tickets with the customer's e-mail address and the ticket's text; escalation depends on priority."""
    r = rng(seed)
    words = ["printer", "invoice", "login", "broken", "please", "help", "urgent", "refund", "account", "error"]
    text = [" ".join(r.choice(words, r.integers(8, 20))) for _ in range(n)]
    priority = r.choice(["low", "normal", "high"], n, p=[0.3, 0.5, 0.2])
    z = np.select([priority == "high", priority == "normal"], [1.0, -0.5], -2.0) + r.normal(0, 0.5, n)
    table = pa.table({"email": [f"person{i}@example.com" for i in range(n)], "description": text,
                      "priority": priority, "open_tickets": r.poisson(1, n), "escalated": z > 0})
    return Trap("text_and_email", text_and_email.__doc__, table, "escalated",
                present=[("IDENTIFIER", "email"), ("FREE_TEXT", "description")], excluded=["email", "description"],
                verdict="usable")


def odd_columns(n=2000, seed=12):
    """Sensor readings with a constant column and one that is mostly empty."""
    r = rng(seed)
    temperature = np.round(r.normal(20, 5, n), 2)
    vibration = np.round(r.gamma(2, 1, n), 3)
    spare = [float(v) if r.random() < 0.1 else None for v in r.normal(0, 1, n)]
    z = 0.2 * (temperature - 20) + 0.8 * (vibration - 2)
    table = pa.table({"site": ["plant-1"] * n, "temperature": temperature, "vibration": vibration,
                      "spare_sensor": pa.array(spare, pa.float64()), "failed": r.random(n) < logistic(z)})
    return Trap("odd_columns", odd_columns.__doc__, table, "failed",
                present=[("CONSTANT_COLUMN", "site"), ("MOSTLY_MISSING", "spare_sensor")], verdict="usable")


def multiclass(n=3000, seed=13):
    """Customer segments in three classes from spending and visits."""
    r = rng(seed)
    spend = np.round(r.gamma(2, 50, n), 2)
    visits = r.poisson(4, n)
    score = 0.01 * spend + 0.3 * visits + r.normal(0, 0.8, n)
    segment = np.where(score > 3.5, "gold", np.where(score > 2.0, "silver", "bronze"))
    table = pa.table({"spend": spend, "visits": visits, "region": r.choice(["nl", "be", "de"], n),
                      "segment": segment})
    return Trap("multiclass", multiclass.__doc__, table, "segment", absent=[("LEAKAGE_SUSPECT", None)],
                verdict="usable")


def regression_clean(n=3000, seed=14):
    """Delivery minutes that follow distance, the number of items and the hour."""
    r = rng(seed)
    distance = np.round(r.uniform(0.5, 15, n), 2)
    items = r.integers(1, 12, n)
    hour = r.integers(10, 23, n)
    minutes = np.round(10 + 3.2 * distance + 0.8 * items + np.where((hour >= 17) & (hour <= 19), 8, 0)
                       + r.normal(0, 4, n), 1)
    table = pa.table({"distance_km": distance, "items": items, "hour": hour,
                      "vehicle": r.choice(["bike", "scooter", "car"], n), "delivery_minutes": minutes})
    return Trap("regression_clean", regression_clean.__doc__, table, "delivery_minutes", problem="regression",
                absent=[("ANY", None)], verdict="usable")


def flight_delays(n=6000, seed=15):
    """Flights: arrival delay follows the departure delay, which is only known once the plane leaves. The schedule
    is known in advance; the actual departure is not. route_id names one of 40 routes."""
    r = rng(seed)
    start = [datetime(2026, 1, 1) + timedelta(minutes=int(m)) for m in np.sort(r.integers(0, 60 * 24 * 20, n))]
    duration = np.round(r.uniform(60, 300, n), 0)
    route = r.integers(0, 40, n)
    congestion = r.normal(0, 1, 40)[route]
    dep_delay = np.round(np.maximum(-10, r.gamma(1.5, 8, n) - 8 + 6 * congestion), 0)
    arr_delay = np.round(dep_delay + r.normal(0, 4, n) + 3 * congestion, 0)
    table = pa.table({
        "scheduled_departure": pa.array(start, pa.timestamp("us")),
        "scheduled_arrival": pa.array([s + timedelta(minutes=float(d)) for s, d in zip(start, duration, strict=True)],
                                      pa.timestamp("us")),
        "actual_departure": pa.array([s + timedelta(minutes=float(d)) for s, d in zip(start, dep_delay, strict=True)],
                                     pa.timestamp("us")),
        "route_id": [f"R{v:02d}" for v in route], "scheduled_minutes": duration, "dep_delay": dep_delay,
        "arr_delay": arr_delay})
    return Trap("flight_delays", flight_delays.__doc__, table, "arr_delay", "scheduled_departure", problem="regression",
                present=[("KNOWN_AFTER_PREDICTION_TIME", "actual_departure"), ("STRONG_PREDICTOR", "dep_delay"),
                         ("TIME_COLUMN", "scheduled_departure")],
                absent=[("KNOWN_AFTER_PREDICTION_TIME", "scheduled_arrival"), ("REPEATED_ENTITY", "route_id"),
                        ("LEAKAGE_SUSPECT", "dep_delay")],
                split="time", excluded=["actual_departure"], verdict="usable")


def delivery_estimates(n=4000, seed=17):
    """Deliveries with two estimates made in advance. The rule of thumb looks at the distance only, so a model
    that also sees the order beats it. The dispatcher already weighs everything the table holds, so no model
    can beat the dispatcher."""
    r = rng(seed)
    distance = np.round(r.uniform(1, 25, n), 2)
    items = r.integers(1, 9, n)
    rush = r.random(n) < 0.3
    rain = r.random(n) < 0.25
    expected = 12 + 2.2 * distance + 1.5 * items + 9 * rush + 6 * rain
    table = pa.table({"distance_km": distance, "items": items, "rush_hour": rush, "rain": rain,
                      "rule_of_thumb_minutes": np.round(15 + 2.5 * distance, 0),
                      "dispatcher_estimate": np.round(expected, 0),
                      "delivery_minutes": np.round(expected + r.normal(0, 9, n), 1)})
    return Trap("delivery_estimates", delivery_estimates.__doc__, table, "delivery_minutes", problem="regression",
                absent=[("ANY", None)], verdict="usable",
                practice={"rule_of_thumb_minutes": "usable", "dispatcher_estimate": "not_better_than_current_practice"})


def technician_flags(n=4000, seed=18):
    """Machines that fail within 30 days. Today a technician flags a machine when it vibrates a lot; failures
    also depend on temperature and on the hours since the last service, which the flag ignores."""
    r = rng(seed)
    vibration = np.round(r.gamma(4.0, 1.0, n), 2)
    temperature = np.round(r.normal(70, 8, n), 1)
    hours = np.round(r.uniform(0, 2000, n), 0)
    z = -1.8 + 0.7 * (vibration - 4) + 0.12 * (temperature - 70) + 0.0014 * (hours - 1000)
    table = pa.table({"vibration_mm_s": vibration, "temperature_c": temperature, "hours_since_service": hours,
                      "line": r.choice(["north", "south", "east"], n), "flagged_by_technician": vibration > 5.5,
                      "failed_within_30d": r.random(n) < logistic(z)})
    return Trap("technician_flags", technician_flags.__doc__, table, "failed_within_30d",
                absent=[("ANY", None)], verdict="usable", practice={"flagged_by_technician": "usable"})


TRAPS = [churn_leak, clean, no_signal, weak_signal, rare_target, repeated_entity, duplicates, time_order, tiny,
         regression_leak, known_after, text_and_email, odd_columns, multiclass, regression_clean, flight_delays,
         delivery_estimates, technician_flags]


def all_traps():
    return [make() for make in TRAPS]


def by_name(name):
    return next(make() for make in TRAPS if make.__name__ == name)
