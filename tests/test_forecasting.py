from datetime import date, datetime

import numpy as np
import pytest

from arthanetra.forecasting import backtest, models
from arthanetra.forecasting.service import evaluate, issued, save_issued, score_issued
from arthanetra.models import Forecast
from arthanetra.timeutil import add_months


def panel(values, start=date(2020, 1, 31), lag=20):
    """Period -> one vintage, released ``lag`` days after the period ends."""
    out = {}
    for i, v in enumerate(values):
        period = add_months(start, i)
        out[period] = [(datetime.fromordinal(period.toordinal() + lag), float(v))]
    return out


@pytest.fixture(scope="module")
def telecom(snapshot):
    from sqlalchemy.orm import Session

    with Session(snapshot) as session:
        return evaluate(session, "telecom.mobile_access")


def test_backtest_never_sees_the_future():
    """Changing data released after an origin must not change that origin's forecast."""
    rng = np.random.default_rng(1)
    values = 1000 * np.cumprod(1 + rng.normal(0.005, 0.01, 60))
    changed = values.copy()
    changed[50:] *= 3
    run = lambda v: {
        (r.model, r.horizon, r.origin): r.predicted
        for r in backtest.rolling_origin(  # noqa: E731
            {"a": panel(v), "b": panel(v * 2)}, {}, "monthly", (1, 3), 12, False
        )
    }
    first, second = run(values), run(changed)
    limit = add_months(date(2020, 1, 31), 49)
    early = [k for k in first if k[2] <= limit]
    assert early and all(first[k] == second[k] for k in early)
    assert any(first[k] != second[k] for k in first if k[2] > limit)


def test_late_restatement_is_not_used_early():
    data = panel(range(100, 140))
    period = add_months(date(2020, 1, 31), 10)
    data[period].append((datetime(2030, 1, 1), 999.0))
    _, history = backtest.known_history(data, datetime(2023, 12, 1), 1, [])
    assert history[10] == 110


def test_history_restarts_at_a_definition_break():
    start = add_months(date(2020, 1, 31), 30)
    last, history = backtest.known_history(panel(range(40)), datetime(2030, 1, 1), 1, [start])
    assert len(history) == 10 and history[0] == 30


def test_methods_on_known_series():
    line = np.arange(100.0, 160.0)
    assert models.last_value(line, 1, 12) == 159
    assert models.smoothing(line, 1, 12) == pytest.approx(160, abs=0.5)
    season = np.tile(np.arange(1.0, 13.0), 5) * 100
    assert models.seasonal_naive(season, 1, 12) == pytest.approx(100)
    assert models.smoothing(season, 1, 12, True) == pytest.approx(100, rel=0.15)
    assert models.seasonal_naive(np.ones(5), 1, 12) is None


def test_interval_uses_only_resolved_errors():
    rows = [
        backtest.Result(
            "a",
            "m",
            1,
            date(2020, 1, 31),
            date(2020, 2, 29),
            datetime(2020, 2, 1),
            datetime(2020, 3, i + 1),
            100,
            100 + i,
            100,
        )
        for i in range(20)
    ]
    assert backtest.error_band(rows, datetime(2020, 2, 28)) is None
    assert backtest.error_band(rows, datetime(2020, 3, 15)) < backtest.error_band(rows, datetime(2020, 4, 1))


def company(study, entity_id):
    return next(c for c in study["companies"] if c["entity_id"] == entity_id)


def test_airtel_is_withheld_so_no_leader_is_projected(telecom):
    assert "definition changed" in company(telecom, "bharti-airtel")["suppressed"].lower()
    assert all(x["status"] == "withheld" and "Bharti Airtel" in x["reason"] for x in telecom["leaders"])


def test_published_method_never_loses_to_the_simple_one(telecom):
    seen = 0
    for c in telecom["companies"]:
        for f in c["forecasts"]:
            study = c["validation"][str(f["horizon"])]
            chosen, simple = (study["models"][k]["final"]["mae_percent"] for k in (f["model"], study["best_baseline"]))
            assert chosen <= simple
            assert f["low"] <= f["point"] <= f["high"]
            seen += 1
    assert seen >= 6


def test_final_block_is_untouched_by_selection(telecom):
    jio = company(telecom, "reliance-jio")["validation"]["1"]["models"]
    assert len({(m["selection"]["n"], m["final"]["n"]) for m in jio.values()}) == 1
    assert jio["smoothing"]["final"]["n"] >= 8


def test_one_month_cannot_support_a_forecast(db):
    study = evaluate(db, "telecom.mobile_access", as_of=date(2018, 12, 31))
    assert not any(c["forecasts"] for c in study["companies"])


def test_short_quarterly_history_is_suppressed(db):
    study = evaluate(db, "banking.psu")
    assert study["status"] == "suppressed"
    assert all("20 are needed" in c["suppressed"] for c in study["companies"])


def test_news_features_are_declared_unavailable(telecom):
    assert telecom["text_features"]["status"] == "unavailable"


def test_issued_forecast_is_kept_and_scored_once_actuals_arrive(db):
    cutoff = date(2026, 11, 30)  # before the November report
    study = evaluate(db, "telecom.mobile_access", as_of=cutoff)
    added = save_issued(db, study, cutoff)
    assert added and save_issued(db, study, cutoff) == 0
    before = {(f.entity_id, f.horizon): f.point for f in db.query(Forecast)}
    assert score_issued(db) >= 1
    assert before == {(f.entity_id, f.horizon): f.point for f in db.query(Forecast)}
    scored = [r for r in issued(db) if r["actual"]]
    assert scored and all(r["horizon"] == 1 or r["target"] <= "2026-11-30" for r in scored)
