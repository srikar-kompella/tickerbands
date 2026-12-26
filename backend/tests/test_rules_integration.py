"""
My rules — wiring: the `falsifier_watch` frontmatter key, the transactions
capability (Schwab normalizer + mock), `rules_check` on the analysis payload
(numbers equal to the report's own position fields), the "my_rules" report
group, the HTML export section, and GET /api/rules/overview.
Fictional ZZ tickers in rules; the mock account's symbols come from mock.py.
"""
import json

import pytest

import config
from analysis import composer, research_quality, rules_check
from discussions_svc.parser import parse_discussion_file
from providers import mock, registry, schwab
from tests.conftest import write_md


@pytest.fixture()
def rules_path(tmp_path, monkeypatch):
    p = tmp_path / "rules.json"
    monkeypatch.setattr(config, "RULES_PATH", str(p))
    return p


# ─── parser: falsifier_watch ───────────────────────────────────────────────────

def test_parser_reads_falsifier_watch(tmp_path):
    path = write_md(tmp_path, "ZZAA", "2026-11-20T10-00-00.md", [
        "ticker: ZZAA", "created_ts: 2026-11-20T10:00:00", "summary: s",
        "falsifier_watch:",
        "  - id: zzaa-1",
        "    state: Not Triggered",
        "    fact: margin 64% in the quarter",
        "    source: 10-Q filed 2026-11-05",
        "    date: 2026-11-05",
        "  - id: zzaa-2",
        "    state: triggered",
        "    fact: top customer left",
        "  - id: zzaa-3",
        "    state: maybe",
        "  - just a string",
    ])
    rm = json.loads(parse_discussion_file(path)["research_meta"])
    fw = rm["falsifier_watch"]
    assert fw[0] == {"id": "zzaa-1", "state": "not_triggered",
                     "fact": "margin 64% in the quarter",
                     "source": "10-Q filed 2026-11-05", "date": "2026-11-05"}
    assert fw[1]["state"] == "triggered" and fw[1]["source"] is None
    assert [e["id"] for e in fw] == ["zzaa-1", "zzaa-2"]
    assert "falsifier_watch" in rm["unreadable"]
    assert "maybe" in rm["unreadable"]["falsifier_watch"]


def test_triggered_without_source_is_flagged():
    row = {"stance": "hold", "created_ts": "2026-11-20T10:00:00",
           "research_meta": {"falsifier_watch": [
               {"id": "zzaa-2", "state": "triggered", "fact": "x", "source": None,
                "date": None}]}}
    flags = research_quality.falsifier_watch_flags(row)
    assert flags and "zzaa-2" in flags[0] and "without a source" in flags[0]
    assert any("without a source" in f for f in research_quality.stance_flags(row))


def test_standing_watch_skips_invalid_and_superseded_notes():
    notes = [  # newest first
        {"id": 3, "created_ts": "2026-11-22T10:00:00",
         "research_meta": {"falsifier_watch": [{"id": "a", "state": "triggered",
                                                "fact": "", "source": "s", "date": None}]}},
        {"id": 2, "created_ts": "2026-11-21T10:00:00", "research_meta": {}},
        {"id": 1, "created_ts": "2026-11-20T10:00:00",
         "research_meta": {"falsifier_watch": [{"id": "a", "state": "not_triggered",
                                                "fact": "ok", "source": "s", "date": None}]}},
    ]
    st = [{"status": "INVALID"}, {"status": "OK"}, {"status": "STALE"}]
    w = research_quality.standing_falsifier_watch(notes, st)
    assert w["note_id"] == 1 and w["entries"][0]["state"] == "not_triggered"
    assert research_quality.standing_falsifier_watch(notes, [{"status": "INVALID"}] * 3) is None


# ─── transactions capability ───────────────────────────────────────────────────

SCHWAB_TXS = [
    {"activityId": 1, "time": "2026-12-01T03:00:00+0000", "type": "TRADE",
     "netAmount": -1000.0,
     "transferItems": [
         {"instrument": {"assetType": "CURRENCY", "symbol": "CURRENCY_USD"},
          "amount": 0.0, "cost": 0.0, "feeType": "COMMISSION"},
         {"instrument": {"assetType": "EQUITY", "symbol": "ZZAA"}, "amount": 10.0,
          "cost": -1000.0, "price": 100.0, "positionEffect": "OPENING"}]},
    {"activityId": 2, "time": "2026-11-20T15:00:00+0000", "type": "TRADE",
     "netAmount": 550.0,
     "transferItems": [
         {"instrument": {"assetType": "EQUITY", "symbol": "ZZBB"}, "amount": -5.0,
          "cost": 500.0, "price": 110.0, "positionEffect": "CLOSING"}]},
    {"activityId": 3, "time": "2026-11-02T12:00:00Z", "type": "ACH_RECEIPT",
     "netAmount": 5000.0, "transferItems": []},
    {"activityId": 4, "time": "2026-11-03T12:00:00+0000", "type": "WIRE_OUT",
     "netAmount": -200.0},
    {"activityId": 5, "time": "2026-11-04T12:00:00+0000", "type": "DIVIDEND_OR_INTEREST",
     "netAmount": 12.5, "transferItems": [{"instrument": {"symbol": "ZZBB"}}]},
    {"activityId": 6, "time": "2026-11-05T12:00:00+0000", "type": "RECEIVE_AND_DELIVER",
     "netAmount": 0.0, "description": "ACAT IN",
     "transferItems": [{"instrument": {"assetType": "EQUITY", "symbol": "ZZCC"},
                        "amount": 20.0}]},
    {"activityId": 7, "time": "2026-11-06T12:00:00+0000", "type": "JOURNAL",
     "netAmount": -50.0},
]


def test_schwab_transaction_normalizer():
    out = schwab.normalize_transactions(SCHWAB_TXS)
    by = {t["id"]: t for t in out}
    assert by[1] == {"id": 1, "date": "2026-11-30", "type": "buy", "symbol": "ZZAA",
                     "qty": 10.0, "price": 100.0, "amount": -1000.0, "description": "",
                     "asset_type": "EQUITY"}
    assert by[2]["type"] == "sell" and by[2]["qty"] == 5.0 and by[2]["price"] == 110.0
    assert by[3]["type"] == "deposit" and by[3]["amount"] == 5000.0
    assert by[4]["type"] == "withdrawal"
    assert by[5]["type"] == "dividend" and by[5]["symbol"] == "ZZBB"
    assert by[6]["type"] == "transfer_in" and by[6]["qty"] == 20.0 and by[6]["price"] is None
    assert by[7]["type"] == "withdrawal"
    assert [t["date"] for t in out] == sorted(t["date"] for t in out)


def test_schwab_transactions_never_touch_orders():
    import inspect
    src = inspect.getsource(schwab.fetch_transactions)
    for word in ("place_order", "replace_order", "cancel_order"):
        assert word not in src


def test_registry_and_mock_transactions(mock_mode):
    assert registry.resolve("transactions") is mock.fetch_transactions
    tx = mock.fetch_transactions()
    assert tx["available"] and tx["from"] <= tx["to"]
    kinds = {t["type"] for t in tx["transactions"]}
    assert {"buy", "deposit", "dividend", "transfer_in"} <= kinds
    acct = mock.fetch_account_positions()
    # the mock buys and transfers explain every mock share
    for p in acct["positions"]:
        lots = rules_check.rebuild_lots(p["symbol"], tx["transactions"], p["qty"])
        assert lots["unexplained_qty"] == 0, p["symbol"]


# ─── composer + report ─────────────────────────────────────────────────────────

def _write_rules(path, holdings, groups=None):
    path.write_text(json.dumps({"schema_version": 2, "holdings": holdings,
                                "groups": groups or {}}))


def test_analysis_without_rules_is_no_rules(tmp_db, mock_mode, rules_path):
    a = composer.analyze("MSFT")
    assert a["rules_check"]["status"] == "no_rules"
    assert not any(f.get("group") == "my_rules" for f in a["report_view"]["fields"].values())


def test_rules_check_numbers_match_the_report(tmp_db, mock_mode, rules_path):
    _write_rules(rules_path, [{"symbol": "MSFT", "reason": "Fictional thesis",
                               "falsifiers": ["a business fact", "another fact"],
                               "status": "intact", "next_review": "2099-01-01",
                               "confirmed_by_user": True}],
                 {"zzgroup": ["MSFT", "GOOGL"]})
    a = composer.analyze("MSFT")
    rc = a["rules_check"]
    assert rc["status"] == "ok", rc
    F = a["report_view"]["fields"]
    ps = next(r for r in rc["rows"] if r["key"] == "position_size")
    assert ps["inputs"]["position_value"] == pytest.approx(F["position_value"]["value"])
    assert ps["value"] == pytest.approx(F["position_weight"]["value"])
    mine = [f for f in F.values() if f.get("group") == "my_rules"]
    assert {f["key"] for f in mine} >= {"my_rules_position_size", "my_rules_room_to_add"}
    assert "my_rules" in a["report_view"]["groups"]
    assert "rules_check" not in json.dumps({"x": 1})   # sanity
    # rules_check is clock-dependent: it is not part of the context hash
    h1 = a["context_hash"]
    rules_path.write_text(rules_path.read_text().replace("2099-01-01", "2098-01-01"))
    assert composer.analyze("MSFT")["context_hash"] == h1


def test_html_export_has_my_rules_above_discussions(tmp_db, mock_mode, rules_path):
    from api.report import build_report_html
    _write_rules(rules_path, [{"symbol": "MSFT", "reason": "Fictional thesis",
                               "falsifiers": ["a", "b"], "status": "weakened",
                               "confirmed_by_user": True}])
    a = composer.analyze("MSFT")
    disc = [{"summary": "s", "created_ts": "2026-11-20T10:00:00", "tags": [],
             "response_markdown": "body text", "research_meta": {}}]
    html = build_report_html(a, disc, [])
    assert "My rules" in html and "Weakened — hold, no adds" in html
    assert html.index("My rules") < html.index("Claude research discussions")


def test_html_export_without_rules_says_so(tmp_db, mock_mode, rules_path):
    from api.report import build_report_html
    html = build_report_html(composer.analyze("MSFT"), [], [])
    assert "No rules set — add them on the Rules page" in html


@pytest.fixture()
def api(tmp_db, mock_mode, rules_path):
    from fastapi.testclient import TestClient
    from app import app
    with TestClient(app) as c:
        yield c


def test_overview_route(api, rules_path):
    r = api.get("/api/rules/overview").json()
    assert r["status"] == "no_rules"
    _write_rules(rules_path, [{"symbol": "MSFT", "reason": "Fictional thesis",
                               "falsifiers": ["a", "b"], "status": "intact",
                               "next_review": "2099-01-01", "confirmed_by_user": True},
                              {"symbol": "ZZNOTHELD", "reason": "r", "status": "unproven"}],
                 {"zzgroup": ["MSFT", "GOOGL"]})
    r = api.get("/api/rules/overview").json()
    assert r["status"] == "ok"
    syms = [h["symbol"] for h in r["holdings"]]
    assert "MSFT" in syms
    msft = next(h for h in r["holdings"] if h["symbol"] == "MSFT")
    assert set(("status", "weight_pct", "weight_state", "groups", "room_to_add",
                "review", "tax", "written_reason")) <= set(msft)
    assert "GOOGL" in r["no_rules_entry"]
    assert "ZZNOTHELD" in r["not_held"]
    assert r["cash"]["floor"] == 3000
    assert r["groups"][0]["name"] == "zzgroup"
    assert "result" in r["purchase_this_month"]
    sb = r["scoreboard"]
    assert sb["benchmark"] == "SPY" and len(sb["periods"]) >= 2


# ─── end to end: store → analysis payload → research prompt ───────────────────

def test_prompt_carries_the_users_entry_falsifier_ids_and_limits(tmp_db, mock_mode, rules_path):
    """The prompt's <my_rules> block needs the holding entry itself (reason,
    falsifiers with ids, status) and the limits, not only the computed rows —
    without them the session cannot check a falsifier or write falsifier_watch."""
    from api.research_prompt import build_claude_prompt
    _write_rules(rules_path, [{"symbol": "MSFT", "reason": "Fictional thesis for the test",
                               "falsifiers": [{"id": "msft-1", "text": "Cloud growth below 10%",
                                               "check_by": "2099-01-01"},
                                              {"id": "msft-2", "text": "Guidance cut"}],
                               "status": "weakened", "next_review": "2099-01-01",
                               "confirmed_by_user": True}],
                 {"zzgroup": ["MSFT", "GOOGL"]})
    a = composer.analyze("MSFT")
    mr = a["my_rules"]
    assert mr["holding"]["status"] == "weakened"
    assert [f["id"] for f in mr["holding"]["falsifiers"]] == ["msft-1", "msft-2"]
    assert mr["limits"]["single_stock_cap_pct"] == 10 and "zzgroup" in mr["groups"]
    p = build_claude_prompt(a)
    block = p[p.index("<my_rules>"):p.index("</my_rules>")]
    assert "Fictional thesis for the test" in block
    assert "msft-1" in block and "msft-2" in block and "Cloud growth below 10%" in block
    # the falsifier_watch template lists both ids for the session to fill in
    tmpl = p[p.index("falsifier_watch:"):]
    assert "msft-1" in tmpl and "msft-2" in tmpl
    # no rules file → no excerpt and no block
    rules_path.unlink()
    a2 = composer.analyze("MSFT")
    assert a2["my_rules"] is None and "<my_rules>" not in build_claude_prompt(a2)
