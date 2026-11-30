from datetime import date, time

from falcon_fleet.deadlines import DocStatus, document_alert_text, document_status, next_document_alert
from falcon_fleet.rules import Rules

TODAY = date(2026, 12, 1)


def test_status_matches_register_thresholds():
    assert document_status(None, TODAY) is DocStatus.A_SAISIR
    assert document_status(date(2026, 11, 30), TODAY) is DocStatus.EXPIRE
    assert document_status(date(2026, 12, 8), TODAY) is DocStatus.J7
    assert document_status(date(2026, 12, 16), TODAY) is DocStatus.J15
    assert document_status(date(2026, 12, 31), TODAY) is DocStatus.J30
    assert document_status(date(2027, 1, 1), TODAY) is DocStatus.OK


def test_no_alert_before_thirty_days():
    assert next_document_alert(date(2027, 1, 1), TODAY, set()) is None


def test_each_stage_sent_once():
    exp = date(2026, 12, 31)
    first = next_document_alert(exp, TODAY, set())
    assert first.stage == "J-30" and not first.escalate
    assert next_document_alert(exp, TODAY, {"J-30"}) is None


def test_late_entry_sends_only_most_urgent_stage():
    decision = next_document_alert(date(2026, 12, 5), TODAY, set())
    assert decision.stage == "J-7"
    assert decision.escalate


def test_expired_document_alerts_every_day():
    exp = date(2026, 11, 20)
    d1 = next_document_alert(exp, TODAY, set())
    assert d1.stage == "expire:2026-12-01" and d1.escalate
    assert next_document_alert(exp, TODAY, {d1.stage}) is None
    assert next_document_alert(exp, date(2026, 12, 2), {d1.stage}).stage == "expire:2026-12-02"


def test_alert_text_is_french_and_dated():
    text = document_alert_text("assurance", "4868 LL 01 · DOKKER", date(2026, 12, 16), TODAY)
    assert "assurance expire dans 15 jours, le 16/12/2026" in text
    assert "expirée depuis 11 jours" in document_alert_text("vignette", "X", date(2026, 11, 20), TODAY)


def test_rules_overrides_per_tenant():
    rules = Rules.from_settings({"rules": {"document_alert_days": [7, 45, 15], "fuel_gap_ratio": 0.2,
                                           "driver_contact_start": "06:30", "nouvelle_regle": 1}})
    assert rules.document_alert_days == (45, 15, 7)
    assert rules.fuel_gap_ratio == 0.2
    assert rules.driver_contact_start == time(6, 30)
    assert rules.extra == {"nouvelle_regle": 1}
    assert Rules.from_settings(None).document_alert_days == (30, 15, 7)
    assert rules.oil_change_km("PL") == 15_000 and rules.oil_change_km("VL") == 10_000
