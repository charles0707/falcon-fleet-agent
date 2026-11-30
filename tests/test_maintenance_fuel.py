import pytest

from datetime import date

from falcon_fleet.fuel import Fill, detect_gaps, fill_without_movement, full_to_full_intervals
from falcon_fleet.maintenance import MaintenanceStatus, add_months, maintenance_due

TODAY = date(2026, 12, 1)


def test_add_months_like_excel_edate():
    assert add_months(date(2026, 8, 31), 6) == date(2027, 2, 28)
    assert add_months(date(2026, 11, 15), 2) == date(2027, 1, 15)


def due(**kw):
    base = dict(interval_km=10_000, interval_months=6, last_done_km=None, last_done_on=None,
                current_km=None, today=TODAY)
    base.update(kw)
    return maintenance_due(**base)


def test_maintenance_statuses_match_register():
    assert due().status is MaintenanceStatus.A_SAISIR
    # Cas du registre : L200 vidangé à 112 000 km le 01/08/2026, compteur 121 123 km
    d = due(last_done_km=112_000, last_done_on=date(2026, 8, 1), current_km=121_123)
    assert d.due_km == 122_000 and d.km_left == 877 and d.status is MaintenanceStatus.A_PLANIFIER
    assert due(last_done_km=200_000, current_km=210_765).status is MaintenanceStatus.EN_RETARD
    assert due(last_done_on=date(2026, 5, 1)).status is MaintenanceStatus.EN_RETARD
    assert due(last_done_km=160_000, last_done_on=date(2026, 10, 1), current_km=161_000).status is MaintenanceStatus.OK


def test_full_to_full_counts_top_ups():
    fills = [
        Fill(date(2026, 11, 1), 10_000, 40),
        Fill(date(2026, 11, 5), 10_200, 10, full_tank=False),
        Fill(date(2026, 11, 9), 10_500, 25),
    ]
    [interval] = full_to_full_intervals(fills)
    assert interval.distance_km == 500 and interval.liters == 35
    assert interval.l_per_100km == pytest.approx(7.0)


def test_gap_detection_uses_tenant_threshold():
    fills = [Fill(date(2026, 11, 1), 0, 40), Fill(date(2026, 11, 8), 400, 52)]
    intervals = full_to_full_intervals(fills)  # 13 L/100 km
    [gap] = detect_gaps(intervals, reference_l_100km=7.0)
    assert round(gap.ratio, 2) == 0.86
    assert detect_gaps(intervals, reference_l_100km=12.0) == []
    assert detect_gaps(intervals, reference_l_100km=None) == []


def test_interval_without_distance_is_ignored():
    fills = [Fill(date(2026, 11, 1), 1000, 40), Fill(date(2026, 11, 1), 1000, 30)]
    assert full_to_full_intervals(fills) == []
    assert fill_without_movement(0.4, 30) and not fill_without_movement(120, 30)


def test_plan_au_km_sans_compteur_actuel_est_a_saisir():
    due = maintenance_due(interval_km=10_000, interval_months=None, last_done_km=150_000,
                          last_done_on=None, current_km=None, today=date(2026, 12, 1))
    assert due.status == MaintenanceStatus.A_SAISIR
