from datetime import date, datetime, timezone
from types import SimpleNamespace as NS
from uuid import uuid4

import pytest

from falcon_fleet.assistant import FleetAssistant, FleetTools, ToolError
from falcon_fleet.controls import AdvanceBalance
from falcon_fleet.models import VehicleDocument
from falcon_fleet.wialon import Position

from test_agent import REFERENT, FakeReader, make_agent, msg, world  # noqa: F401  (fixture world)

TODAY = date(2026, 12, 3)
V1, V2, D1, D2 = uuid4(), uuid4(), uuid4(), uuid4()


def fill(day, km, liters, driver, amount=40000, status="enregistre", vehicle=V1):
    return {"spent_on": date(2026, 12, day), "created_at": datetime(2026, 12, day), "category": "carburant",
            "amount_fcfa": amount, "liters": liters, "odometer_km": km, "status": status, "vehicle_id": vehicle,
            "driver_id": driver, "vehicle_label": "4868 LL 01 · DOKKER" if vehicle == V1 else "SUZUKI",
            "driver_name": "Bruno" if driver == D1 else "Serge"}


class FakeSource:
    def __init__(self):
        self.expenses = [fill(1, 10000, 40, D1), fill(5, 10500, 40, D2), fill(9, 11000, 60, D1),
                         fill(2, 5000, 30, D2, amount=99000, status="rejete", vehicle=V2),
                         dict(fill(3, None, None, D1, amount=5000), category="peage")]

    def vehicle_rows(self, tenant_id):
        return [{"id": V1, "label": "4868 LL 01 · DOKKER", "plate": "4868 LL 01", "active": True, "odometer_km": 11000,
                 "fuel_reference_l_100km": 9.0, "wialon_unit_id": 1001},
                {"id": V2, "label": "SUZUKI", "plate": None, "active": True, "odometer_km": 72000,
                 "fuel_reference_l_100km": None, "wialon_unit_id": None}]

    def driver_rows(self, tenant_id):
        return [{"id": D1, "full_name": "Bruno", "vehicle_id": V1, "active": True},
                {"id": D2, "full_name": "Serge", "vehicle_id": V1, "active": True}]

    def expenses_between(self, tenant_id, start, end):
        return [e for e in self.expenses if start <= e["spent_on"] <= end]

    def current_documents(self, tenant_id, vehicle_id=None):
        return [VehicleDocument(uuid4(), V1, "4868 LL 01 · DOKKER", "assurance", date(2026, 12, 10)),
                VehicleDocument(uuid4(), V2, "SUZUKI", "visite_technique", date(2027, 6, 1))]

    def maintenance_rows(self, tenant_id):
        return [{"label": "SUZUKI", "operation": "Vidange", "interval_km": 10000, "interval_months": None,
                 "last_done_km": 61900, "last_done_on": None, "odometer_km": 72000}]

    def balances(self, tenant_id):
        return {D1: AdvanceBalance(100000, 40000, [(NS(given_on=date(2026, 11, 20)), 60000)])}

    def open_incidents(self, tenant_id):
        return [{"vehicle_id": V2, "kind": "panne", "description": "Batterie à plat", "occurred_at": None,
                 "created_at": datetime(2026, 12, 1), "status": "ouvert"}]


class FakeTelemetry:
    def positions(self, units):
        return {1001: Position(5.35, -4.01, 42.0, 90, datetime(2026, 12, 3, 9, 30, tzinfo=timezone.utc))}

    def samples(self, unit_id, start, end):
        from falcon_fleet.controls import Sample
        return [Sample(at=datetime(2026, 12, 2, 8, tzinfo=timezone.utc), mileage_km=100.0, engine_on=True, speed_kmh=40),
                Sample(at=datetime(2026, 12, 2, 8, 5, tzinfo=timezone.utc), mileage_km=104.0, engine_on=True, speed_kmh=0)]


@pytest.fixture
def tools(world):  # noqa: F811
    _, tenant, *_ = world
    return FleetTools(FakeSource(), tenant, TODAY, FakeTelemetry())


def test_outils_de_lecture(tools):
    f = tools.run("flotte", {})
    dokker = f["vehicules"][0]
    assert dokker["chauffeurs"] == ["Bruno", "Serge"] and dokker["position"]["vitesse_kmh"] == 42
    assert f["vehicules"][1]["position"] is None

    d = tools.run("depenses", {"debut": "2026-12-01", "fin": "2026-12-31"})
    assert d["total_fcfa"] == 125000 and d["recus_rejetes"] == 1          # le reçu rejeté n'est pas compté
    assert d["par_categorie_fcfa"] == {"carburant": 120000, "peage": 5000} and d["litres_carburant"] == 140
    assert tools.run("depenses", {"debut": "2026-12-01", "fin": "2026-12-31", "vehicule": "suzuki"})["total_fcfa"] == 0

    c = tools.run("consommation", {"debut": "2026-12-01", "fin": "2026-12-31"})["vehicules"][0]
    assert c["l_100km"] == 10.0 and c["ecart_pct"] == 11                  # 100 L sur 1 000 km, référence 9
    assert {r["chauffeur"] for r in c["par_chauffeur"]} == {"Bruno", "Serge"}

    e = tools.run("echeances", {"jours": 30})
    assert [x["document"] for x in e["documents"]] == ["assurance"] and e["documents"][0]["jours_restants"] == 7
    assert e["entretiens"][0]["statut"] == "EN RETARD" or e["entretiens"][0]["km_restants"] < 0

    assert tools.run("avances", {})["chauffeurs"][0]["reste_a_justifier_fcfa"] == 60000
    assert tools.run("incidents", {})["incidents"][0]["vehicule"] == "SUZUKI"
    t = tools.run("trajets", {"debut": "2026-12-02", "fin": "2026-12-02", "vehicule": "4868"})
    assert t["vehicules"][0]["km"] == 4


def test_outils_refusent_les_demandes_hors_limites(tools):
    with pytest.raises(ToolError):
        tools.run("depenses", {"debut": "2026-01-01", "fin": "2026-12-31"})   # plus de 92 jours
    with pytest.raises(ToolError):
        tools.run("depenses", {"debut": "hier", "fin": "2026-12-31"})
    with pytest.raises(ToolError):
        tools.run("depenses", {"debut": "2026-12-01", "fin": "2026-12-02", "vehicule": "camion"})
    with pytest.raises(ToolError):
        tools.run("supprimer", {})
    tools.telemetry = None
    with pytest.raises(ToolError):
        tools.run("trajets", {"debut": "2026-12-01", "fin": "2026-12-02"})


def usage(i=1000, o=200):
    return NS(input_tokens=i, output_tokens=o, cache_creation_input_tokens=0, cache_read_input_tokens=0)


class FakeClaude:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []
        self.beta = NS(messages=NS(create=self.create))

    def create(self, **kw):
        self.calls.append({**kw, "messages": list(kw["messages"])})
        return self.responses.pop(0)


def tool_call(name, args):
    return NS(stop_reason="tool_use", model="claude-opus-5-5", usage=usage(),
              content=[NS(type="tool_use", id="t1", name=name, input=args)])


def text(t):
    return NS(stop_reason="end_turn", model="claude-opus-5-5", usage=usage(), content=[NS(type="text", text=t)])


def test_boucle_question_reponse(world):  # noqa: F811
    _, tenant, *_ = world
    claude = FakeClaude([tool_call("depenses", {"debut": "2026-12-01", "fin": "2026-12-03"}),
                         text("125 000 FCFA ce mois-ci."), text("Le mois dernier : 0 FCFA.")])
    a = FleetAssistant(FakeSource(), client=claude)
    ans = a.ask(tenant, REFERENT, "Combien avons-nous dépensé ce mois-ci ?", today=TODAY)
    assert ans.text == "125 000 FCFA ce mois-ci." and ans.tools_used == ["depenses"]
    assert ans.usage.input_tokens == 2000 and ans.usage.output_tokens == 400     # deux appels cumulés
    result = claude.calls[1]["messages"][-1]["content"][0]
    assert result["type"] == "tool_result" and '"total_fcfa": 45000' in result["content"]
    assert "jeudi 03/12/2026" in claude.calls[0]["messages"][0]["content"]
    # question suivante : le fil des échanges précédents (en texte) est repris
    a.ask(tenant, REFERENT, "Et le mois dernier ?", today=TODAY)
    sent = claude.calls[2]["messages"]
    assert len(sent) == 3 and sent[1] == {"role": "assistant", "content": "125 000 FCFA ce mois-ci."}


def test_erreur_d_outil_renvoyee_au_modele(world):  # noqa: F811
    _, tenant, *_ = world
    claude = FakeClaude([tool_call("depenses", {"debut": "2025-01-01", "fin": "2026-12-03"}), text("Période trop longue.")])
    FleetAssistant(FakeSource(), client=claude).ask(tenant, REFERENT, "Dépenses depuis 2025 ?", today=TODAY)
    result = claude.calls[1]["messages"][-1]["content"][0]
    assert result["is_error"] is True and "92 jours" in result["content"]


class FakeAssistant:
    def __init__(self):
        self.asked = []

    def ask(self, tenant, chat_id, question, telemetry=None):
        self.asked.append((chat_id, question))
        return NS(text="Réponse de l'assistant", usage=None, tools_used=["flotte"])


def test_reserve_a_la_direction_et_aux_referents(world):  # noqa: F811
    store, tenant, vehicle, driver = world
    driver.telegram_user_id = driver.telegram_chat_id = 42
    agent, tg = make_agent(store, FakeReader())
    agent.assistant = FakeAssistant()
    agent.handle(tenant, msg(1, text="Où est le DOKKER ?", user=REFERENT))
    assert agent.assistant.asked == [(REFERENT, "Où est le DOKKER ?")]
    assert tg.texts(REFERENT)[-1] == "Réponse de l'assistant"
    agent.handle(tenant, msg(2, text="Quel véhicule consomme le plus ?", user=901))      # direction
    assert agent.assistant.asked[-1] == (901, "Quel véhicule consomme le plus ?")
    agent.handle(tenant, msg(3, text="Combien a dépensé la flotte ?", user=42))          # chauffeur
    assert len(agent.assistant.asked) == 2
    agent.handle(tenant, msg(4, text="/q", user=REFERENT))
    assert "Écrivez votre question" in tg.texts(REFERENT)[-1]
    assert any(a["action"] == "question_direction" for a in store.audit_log)
