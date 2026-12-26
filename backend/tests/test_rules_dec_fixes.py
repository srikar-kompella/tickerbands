"""Fixes from the 2026-12-03 report review. Fictional tickers and amounts.

1. The monthly purchase limit counts single stocks by default; funds and
   cash funds do not use the slot (limits.purchase_limit_scope /
   purchase_limit_exempt).
2. A number in the user's falsifier is shown wherever a research condition
   on the same event uses another number.
3. The owner line of the verdict follows the Rules check.
4. The last session is judged against the band set at the prior close,
   with that band's edges, and "at the edge" within a small tolerance.
"""
import datetime as dt

import pytest

from analysis import research_quality, rules_store, rules_verdict, vol_bands
from providers.schwab import normalize_transactions
from tests.test_rules_check import account, ctx, filler, holding, ny, row, run, state

DEC = ny(2026, 12, 3, 12, 0)


def buy(day, sym, asset_type=None):
    t = {"date": day, "type": "buy", "symbol": sym, "qty": 10, "price": 100.0}
    if asset_type:
        t["asset_type"] = asset_type
    return t


def acct_with(*extra):
    return account([("ZZAA", 10, 1_000.0, 1_000.0), *extra] + filler(1_000 + sum(e[2] for e in extra)))


# ─── 1. purchase limit scope ───────────────────────────────────────────────────

def test_a_cash_fund_buy_does_not_use_the_months_purchase():
    acct = acct_with(("ZZTB", 100, 10_000.0, 10_000.0))
    acct["positions"][1]["asset_type"] = "COLLECTIVE_INVESTMENT"
    out = run("ZZAA", state([holding("ZZAA")]),
              ctx(acct, 100.0, transactions=[buy("2026-12-01", "ZZTB")]), now=DEC)
    p = row(out, "purchase_this_month")
    assert p["result"] == "Available" and p["state"] == "ok"
    assert "assumed: single stocks only" in p["detail"]
    assert "not counted: 2026-12-01 (ZZTB, a fund)" in p["detail"]
    assert p["inputs"]["scope"] == "single_stocks" and p["inputs"]["scope_assumed"] is True
    assert out["room_to_add"]["reason_key"] != "purchase_used"


def test_the_type_on_the_transaction_decides_when_the_fund_is_no_longer_held():
    out = run("ZZAA", state([holding("ZZAA")]),
              ctx(acct_with(), 100.0,
                  transactions=[buy("2026-12-01", "ZZTB", "COLLECTIVE_INVESTMENT")]), now=DEC)
    assert row(out, "purchase_this_month")["result"] == "Available"


@pytest.mark.parametrize("kind,counts", [("core_fund", False), ("conviction", True),
                                         ("undecided", True), ("exit", True)])
def test_the_rules_entry_kind_decides_first(kind, counts):
    # typed EQUITY by the broker, but the user's entry calls it a core fund
    st = state([holding("ZZAA"), holding("ZZBB", kind=kind)])
    out = run("ZZAA", st, ctx(acct_with(), 100.0,
                              transactions=[buy("2026-12-01", "ZZBB", "EQUITY")]), now=DEC)
    p = row(out, "purchase_this_month")
    assert (p["state"] == "blocked") is counts
    assert p["result"] == ("Used on 2026-12-01 (ZZBB)" if counts else "Available")


def test_a_single_stock_buy_still_uses_it_and_an_unknown_type_counts():
    txs = [buy("2026-12-01", "ZZTB", "COLLECTIVE_INVESTMENT"), buy("2026-12-02", "ZZBB", "EQUITY"),
           buy("2026-12-02", "ZZCC")]
    p = row(run("ZZAA", state([holding("ZZAA")]), ctx(acct_with(), 100.0, transactions=txs),
                now=DEC), "purchase_this_month")
    assert p["result"] == "Used on 2026-12-02 (ZZBB), 2026-12-02 (ZZCC)"
    assert "type not known — counted" in p["detail"]


def test_scope_all_counts_funds_and_the_exempt_list_always_wins():
    txs = [buy("2026-12-01", "ZZTB", "COLLECTIVE_INVESTMENT"),
           buy("2026-12-02", "ZZMM", "COLLECTIVE_INVESTMENT")]
    st = state([holding("ZZAA")], limits={"purchase_limit_scope": "all",
                                           "purchase_limit_exempt": ["zztb"]})
    p = row(run("ZZAA", st, ctx(acct_with(), 100.0, transactions=txs), now=DEC),
            "purchase_this_month")
    assert p["result"] == "Used on 2026-12-02 (ZZMM)"
    assert "assumed" not in p["detail"] and "every purchase counts" in p["detail"]
    assert "not counted: 2026-12-01 (ZZTB, on your exempt list)" in p["detail"]
    st = state([holding("ZZAA")], limits={"purchase_limit_scope": "single_stocks",
                                           "purchase_limit_exempt": ["ZZBB"]})
    p = row(run("ZZAA", st, ctx(acct_with(), 100.0,
                                transactions=[buy("2026-12-02", "ZZBB", "EQUITY")]), now=DEC),
            "purchase_this_month")
    assert p["result"] == "Available" and "assumed" not in p["detail"]


def test_the_store_takes_the_two_new_limits_and_refuses_bad_values(tmp_path, monkeypatch):
    doc, _ = rules_store.upgrade({"schema_version": 2, "limits": {
        "purchase_limit_scope": "all", "purchase_limit_exempt": ["zztb", " ZZMM "]}})
    assert rules_store.validate(doc) == []
    assert doc["limits"]["purchase_limit_exempt"] == ["ZZTB", "ZZMM"]
    assert rules_store.DEFAULT_LIMITS["purchase_limit_scope"] is None
    bad, _ = rules_store.upgrade({"schema_version": 2, "limits": {
        "purchase_limit_scope": "stocks", "purchase_limit_exempt": "ZZTB"}})
    errs = " ".join(rules_store.validate(bad))
    assert "purchase_limit_scope" in errs and "purchase_limit_exempt" in errs


def test_the_broker_instrument_type_travels_with_the_transaction():
    raw = [{"activityId": 1, "type": "TRADE", "time": "2026-12-01T15:00:00+0000",
            "netAmount": -1000.0, "transferItems": [
                {"instrument": {"symbol": "ZZTB", "assetType": "COLLECTIVE_INVESTMENT"},
                 "amount": 10, "cost": -1000.0, "price": 100.0, "positionEffect": "OPENING"}]}]
    assert normalize_transactions(raw)[0]["asset_type"] == "COLLECTIVE_INVESTMENT"


# ─── 2. the user's falsifier number beside the app's ───────────────────────────

FALS = [{"id": "zzaa-1", "text": "Net revenue retention below 105%"},
        {"id": "zzaa-2", "text": "2031 growth guidance below 20%"},
        {"id": "zzaa-3", "text": "Operating cash flow guidance cut"}]


def test_a_condition_on_the_same_event_with_another_number_shows_both():
    meta = {"downgrade_if": [
                "by 2031-02-08: the Q4 2030 release guides FY2031 revenue growth below 16% "
                "or shows NRR below 105% (review the value basis)",
                "any restatement or late-filing notice"],
            "upgrade_if": ["confidence rises if the Q4 2030 release shows NRR at or above 108% "
                           "and FY2031 revenue guidance at or above 20%"],
            "proposed_triggers": ["trim if the Q4 2030 release (estimated 2031-02-08) guides "
                                  "FY2031 revenue growth below 16% — PENDING",
                                  "trim if FY2030 operating cash flow is below $300M"]}
    out = rules_verdict.align_thresholds(meta, FALS)
    label = "your falsifier (zzaa-2): below 20% · app's downgrade line: below 16%"
    assert label in out["downgrade_if"][0]
    assert out["downgrade_if"][0].startswith(meta["downgrade_if"][0])     # nothing removed
    assert out["downgrade_if"][1] == meta["downgrade_if"][1]
    assert out["upgrade_if"] == meta["upgrade_if"]                        # 20% on both sides
    assert ("your falsifier (zzaa-2): below 20% · app's trigger line: below 16%"
            in out["proposed_triggers"][0])
    assert out["proposed_triggers"][1] == meta["proposed_triggers"][1]
    assert [c["falsifier_id"] for c in out["threshold_conflicts"]] == ["zzaa-2", "zzaa-2"]
    assert meta["downgrade_if"][0].endswith("(review the value basis)")   # input untouched
    # every mention of the FY2031 growth threshold carries the user's number
    for line in out["downgrade_if"] + out["upgrade_if"] + out["proposed_triggers"]:
        if "FY2031" in line and "growth" in line:
            assert "20%" in line


def test_a_line_that_names_the_falsifier_id_is_paired_without_guessing():
    meta = {"downgrade_if": ["the outlook is set under 10% (zzaa-2)"]}
    out = rules_verdict.align_thresholds(meta, FALS)
    assert ("your falsifier (zzaa-2): below 20% · app's downgrade line: under 10%"
            in out["downgrade_if"][0])


def test_other_years_other_events_and_falsifiers_without_a_number_are_left_alone():
    meta = {"downgrade_if": ["Q4 2030 revenue growth guided below 16%",
                             "gross margin below 60%", "operating cash flow guidance cut again"]}
    out = rules_verdict.align_thresholds(meta, FALS)
    assert out["downgrade_if"] == meta["downgrade_if"] and out["threshold_conflicts"] == []
    assert rules_verdict.align_thresholds(meta, None)["downgrade_if"] == meta["downgrade_if"]


# ─── 3. the owner line follows the Rules check ─────────────────────────────────

def _note(verdict="attractive"):
    return {"research_meta": {"verdict": verdict, "prompt_version": 6}}


def test_owned_and_blocked_says_adds_blocked_with_every_reason():
    acct = acct_with()
    out = run("ZZAA", state([holding("ZZAA", status="weakened")]),
              ctx(acct, 100.0, transactions=[buy("2026-12-02", "ZZBB", "EQUITY")]), now=DEC)
    line = research_quality.owner_line({**_note(), "rules_add": rules_verdict.rules_add(out)}, True)
    assert line == ("You own it: adds blocked — status: Weakened — hold, no adds; "
                    "purchase this month: Used on 2026-12-02 (ZZBB)")
    assert "room to add" not in line


def test_owned_and_every_check_passes_gives_dollars_and_shares():
    out = run("ZZAA", state([holding("ZZAA")]), ctx(acct_with(), 100.0), now=DEC)
    room = out["room_to_add"]
    assert room["amount_usd"] > 0 and room["shares"] >= 1
    line = research_quality.owner_line({**_note(), "rules_add": rules_verdict.rules_add(out)}, True)
    assert line == f"You own it: room to add — {row(out, 'room_to_add')['result']}"
    assert "$" in line and "shares" in line


def test_unknown_room_is_not_called_room_to_add():
    out = run("ZZAA", state([holding("ZZAA")]),
              ctx(None, 100.0, account_missing="no account connected"), now=DEC)
    line = research_quality.owner_line({**_note(), "rules_add": rules_verdict.rules_add(out)}, True)
    assert line.startswith("You own it: adds not checked against your rules — ")
    assert "no account connected" in line


def test_no_rules_file_and_other_verdicts():
    none = rules_verdict.rules_add({"status": "no_rules"})
    assert (research_quality.owner_line({**_note(), "rules_add": none}, True)
            == "You own it: room to add by the verdict — no rules set to check it against")
    blocked = {"status": "blocked", "reasons": ["status: Weakened — hold, no adds"]}
    assert (research_quality.owner_line({**_note("fair"), "rules_add": blocked}, True)
            == "You own it: hold")
    assert (research_quality.owner_line({**_note(), "rules_add": blocked}, False)
            == "Not owned: candidate to buy — your rules block a buy: status: Weakened — hold, no adds")
    assert research_quality.owner_line(_note(), True) == "You own it: room to add"   # not checked: old line


# ─── 4. the session's own band ─────────────────────────────────────────────────

def test_a_move_equal_to_the_band_edge_reads_at_the_edge():
    sigma_pct = 3.0
    rv = sigma_pct / 100 * (vol_bands.TRADING_DAYS ** 0.5) * 100
    half = vol_bands.BAND_Z * sigma_pct
    m = vol_bands.move_z_score(100.0, 100.0 * (1 - half / 100), rv)
    assert m["band_position"] == "edge" and m["outside_band"] is True
    assert m["band_half_width_pct"] == pytest.approx(half, abs=0.001)
    assert m["band_low"] == pytest.approx(100 - half, abs=0.01)
    assert m["band_high"] == pytest.approx(100 + half, abs=0.01)
    inside = vol_bands.move_z_score(100.0, 100.0 * (1 - 0.5 * half / 100), rv)
    assert inside["band_position"] == "inside" and inside["outside_band"] is False
    out = vol_bands.move_z_score(100.0, 100.0 * (1 + 1.5 * half / 100), rv)
    assert out["band_position"] == "outside"
    just_in = vol_bands.move_z_score(100.0, 100.0 * (1 - 0.985 * half / 100), rv)
    assert just_in["band_position"] == "edge" and just_in["outside_band"] is False


def test_the_sigma_line_names_the_band_it_was_judged_against():
    txt = vol_bands.band_statement({"z": -1.25, "band_position": "edge", "band_low": 47.60,
                                    "band_high": 52.40, "band_half_width_pct": 4.80},
                                   "2026-03-02", "today")
    assert txt == ("−1.25σ · at the edge of the 80% band set at the Mon Mar 2 close "
                   "($47.60 – $52.40, ±4.80%) (today)")
    txt = vol_bands.band_statement({"z": 0.4, "band_position": "inside", "band_low": 95.0,
                                    "band_high": 105.0, "band_half_width_pct": 5.0}, None, "today")
    assert txt == "+0.40σ · inside the 80% band for that session ($95.00 – $105.00, ±5.00%) (today)"
    # an older payload without the edges keeps the short form
    assert (vol_bands.band_statement({"z": 2.0, "outside_band": True}, None, "today")
            == "+2.00σ · outside the 80% band (today)")


# ─── through the composer: payload, HTML export and Markdown export ────────────

@pytest.fixture()
def owned_with_note(tmp_db, mock_mode, tmp_path, monkeypatch):
    """A fictional holding (ZZQX) with rules on file and a v6 research note
    whose downgrade line uses another number than the user's falsifier."""
    import json

    import config
    from analysis import composer
    from providers import mock
    from tests.test_report_md import SYM

    path = tmp_path / "rules.json"
    monkeypatch.setattr(config, "RULES_PATH", str(path))
    real = mock.fetch_account_positions

    def with_zz():
        acct = real()
        q = mock.fetch_quote(SYM)
        mv = round(40 * q["last"], 2)
        acct["positions"].append({
            "symbol": SYM, "description": q["name"], "asset_type": q["asset_type"],
            "qty": 40.0, "avg_cost": q["last"], "market_value": mv, "cost_basis": mv,
            "gain": 0.0, "gain_pct": 0.0, "day_pl": 0.0, "day_pl_pct": 0.0})
        acct["total_value"] = round(acct["total_value"] + mv, 2)
        return acct

    monkeypatch.setattr(mock, "fetch_account_positions", with_zz)
    now = dt.datetime.now().isoformat(timespec="seconds")
    meta = {"prompt_version": 6, "research_status": "complete", "move_cause": "none_found",
            "owned": "yes", "stance_confidence": "low", "verdict": "attractive",
            "value_grade": "cheap", "risk_grade": "clean", "value_basis": "fictional",
            "price_used": 50.0, "review_by": "2099-01-01",
            "upgrade_if": ["FY2031 revenue guidance at or above 20%"],
            "downgrade_if": ["the Q4 release guides FY2031 revenue growth below 16%"]}
    note = {"id": 1, "stance": "buy", "stance_horizon": "3-6mo", "stance_note": "fictional",
            "context_hash": "sha256:fictional", "created_ts": now, "research_meta": meta,
            "news_view": None, "news_note": None}
    monkeypatch.setattr(composer, "_discussion_rows", lambda *a, **k: [dict(note)])

    def write(status):
        path.write_text(json.dumps({"schema_version": 2, "groups": {}, "holdings": [{
            "symbol": SYM, "kind": "undecided", "reason": "Fictional thesis",
            "falsifiers": ["Net revenue retention below 105%", "2031 growth guidance below 20%"],
            "status": status, "next_review": "2099-01-01", "confirmed_by_user": True}]}))
        return composer.analyze(SYM)

    return write


def test_blocked_adds_and_both_thresholds_reach_the_page_and_both_exports(owned_with_note):
    from api.report import build_report_html
    from api.report_md import build_report_md

    a = owned_with_note("weakened")
    cs = a["claude_stance"]
    assert cs["owner_line"].startswith("You own it: adds blocked — status: Weakened")
    assert "room to add" not in cs["owner_line"]
    label = "your falsifier (zzqx-2): below 20% · app's downgrade line: below 16%"
    assert label in cs["research_meta"]["downgrade_if"][0]
    assert cs["research_meta"]["upgrade_if"] == ["FY2031 revenue guidance at or above 20%"]
    assert [c["falsifier_id"] for c in cs["threshold_conflicts"]] == ["zzqx-2"]
    f = a["report_view"]["fields"]["claude_stance"]
    assert f["owner_line"] == cs["owner_line"] and label in f["downgrade_if"][0]
    page = build_report_html(a, [], [])
    md = build_report_md(a, [], [], generated=dt.datetime.now().astimezone(), run_id="r")
    for out in (page.replace("&#x27;", "'"), md):
        assert "adds blocked — status: Weakened" in out and label in out
        assert "You own it: room to add" not in out


def test_room_to_add_is_said_with_dollars_and_shares_and_the_hash_ignores_the_rules(
        owned_with_note):
    blocked = owned_with_note("weakened")
    a = owned_with_note("intact")
    room = next(r for r in a["rules_check"]["rows"] if r["key"] == "room_to_add")
    line = a["claude_stance"]["owner_line"]
    if room["state"] == "ok":
        assert line == f"You own it: room to add — {room['result']}" and "shares" in line
    else:                                   # the mock month may already hold a purchase
        assert line.startswith("You own it: adds blocked — ")
    # the user's rules are not content of the analysis the hash stands for
    assert a["context_hash"] == blocked["context_hash"]
