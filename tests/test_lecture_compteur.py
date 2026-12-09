"""Compteur LCD à 7 segments lu de biais : zoom sur l'écran, puis confirmation du chauffeur par boutons
quand la lecture reste incertaine (plutôt que « photo illisible »)."""

import json
from io import BytesIO
from types import SimpleNamespace

from PIL import Image

from falcon_fleet.extraction import ZOOM_SCHEMA, Extractor, zoom_on
from test_agent import DRIVER_CHAT, REFERENT, FakeReader, make_agent, msg, world  # noqa: F401
from test_boutons_telegram import buttons_agent, press

DASHBOARD = {"kind": "tableau_de_bord", "date": None, "time": None, "receipt_number": None, "amount_fcfa": None,
             "liters": None, "odometer_km": None, "fuel_level_pct": None, "display_time": None, "vendor": None,
             "plate_seen": None, "warning_lights": [], "engine_running": True, "doc_type": None, "doc_number": None,
             "expires_on": None, "display_box": {"left": 0.39, "top": 0.38, "right": 0.56, "bottom": 0.52},
             "confidence": 0.4, "unreadable_fields": ["odometer_km", "fuel_level_pct"],
             "summary": "Tableau de bord, écran LCD orange"}


def photo() -> bytes:
    out = BytesIO()
    Image.new("RGB", (960, 1280), (40, 40, 40)).save(out, "JPEG")
    return out.getvalue()


class Scripted:
    """Faux client Anthropic : une réponse par appel, dans l'ordre."""

    def __init__(self, *payloads):
        self.calls, self.payloads = [], list(payloads)
        outer = self

        class Messages:
            def create(self, **kw):
                outer.calls.append(kw)
                usage = SimpleNamespace(input_tokens=1000, output_tokens=500, cache_creation_input_tokens=0,
                                        cache_read_input_tokens=0)
                return SimpleNamespace(stop_reason="end_turn", model="claude-opus-5-5", usage=usage,
                                       content=[SimpleNamespace(type="text", text=json.dumps(outer.payloads.pop(0)))])
        self.beta = SimpleNamespace(messages=Messages())


def test_agrandissement_de_lecran_du_compteur():
    zoomed = Image.open(BytesIO(zoom_on(photo(), (0.39, 0.38, 0.56, 0.52))))
    assert zoomed.width >= 1200 and zoomed.format == "PNG"
    assert zoom_on(b"pas une image", (0.1, 0.1, 0.2, 0.2)) is None


def test_lecture_incertaine_relue_sur_lagrandissement():
    fake = Scripted(DASHBOARD, {"odometer_km": 121411, "digits": "121411", "fuel_bars_lit": 2,
                                "fuel_bars_total": 8, "fuel_level_pct": None, "confidence": 0.93})
    ex = Extractor(client=fake).extract(photo(), "image/jpeg")
    assert len(fake.calls) == 2
    zoom = fake.calls[1]
    assert zoom["messages"][0]["content"][0]["source"]["media_type"] == "image/png"
    assert zoom["output_config"]["format"]["schema"] == ZOOM_SCHEMA and "7 segments" in zoom["system"]
    assert "température" in zoom["system"]   # la jauge H/C n'est pas celle du carburant
    assert (ex.odometer_km, ex.fuel_level_pct, ex.confidence, ex.zoomed) == (121411, 25, 0.93, True)
    assert ex.unreadable_fields == [] and ex.missing_required() == []
    assert ex.usage.input_tokens == 2000   # lecture + zoom : une seule consommation


def test_lecture_sure_sans_zoom():
    fake = Scripted({**DASHBOARD, "odometer_km": 121411, "fuel_level_pct": 25, "confidence": 0.95,
                     "unreadable_fields": []})
    ex = Extractor(client=fake).extract(photo(), "image/jpeg")
    assert len(fake.calls) == 1 and ex.odometer_km == 121411 and not ex.zoomed


def test_zoom_moins_sur_garde_la_premiere_lecture():
    fake = Scripted({**DASHBOARD, "odometer_km": 121411, "confidence": 0.8},
                    {"odometer_km": 127411, "digits": "127411", "fuel_bars_lit": None, "fuel_bars_total": None,
                     "fuel_level_pct": None, "confidence": 0.5})
    ex = Extractor(client=fake).extract(photo(), "image/jpeg")
    assert (ex.odometer_km, ex.confidence, ex.zoomed) == (121411, 0.8, False)


def test_consigne_7_segments():
    from falcon_fleet.extraction import SYSTEM
    assert "7 segments" in SYSTEM and "display_box" in SYSTEM and "pompe" in SYSTEM


def uncertain(**kw):
    return FakeReader(kind="tableau_de_bord", odometer_km=121_411.0, fuel_level_pct=25, confidence=0.7,
                      amount_fcfa=None, liters=None, **kw)


def test_kilometrage_incertain_propose_au_chauffeur(world):
    store, tenant, vehicle, _ = world
    vehicle.odometer_km = 121_000
    agent, tg = buttons_agent(world, uncertain())
    agent.handle(tenant, msg(photo="d1"))
    [(chat, text, buttons, _)] = tg.alerts
    assert chat == DRIVER_CHAT and "121 411 km" in text and "25 %" in text and "illisible" not in text
    assert [b[0] for b in buttons] == ["✅ Oui, c'est juste", "✏️ Non, je corrige"]
    assert vehicle.odometer_km == 121_000   # rien n'est enregistré avant la réponse
    agent.handle_callback(tenant, press(buttons[0][1], chat=DRIVER_CHAT))
    assert vehicle.odometer_km == 121_411
    assert "Relevé du" in tg.texts(DRIVER_CHAT)[-1] and "121 411 km" in tg.texts(DRIVER_CHAT)[-1]
    agent.handle_callback(tenant, press(buttons[0][1], chat=DRIVER_CHAT))   # second appui
    assert "déjà reçu une réponse" in tg.answers[-1]


def test_kilometrage_corrige_par_le_chauffeur(world):
    store, tenant, vehicle, _ = world
    vehicle.odometer_km = 121_000
    agent, tg = buttons_agent(world, uncertain())
    agent.handle(tenant, msg(1, photo="d1"))
    agent.handle_callback(tenant, press(tg.alerts[0][2][1][1], chat=DRIVER_CHAT))
    assert "Écrivez le kilométrage" in tg.answers[-1]
    agent.handle(tenant, msg(2, text="121 417"))
    assert vehicle.odometer_km == 121_417
    assert any("corrigé à la main" in t and "121 417 km" in t for t in tg.texts(REFERENT))


def test_sans_boutons_le_chauffeur_repond_oui(world):
    store, tenant, vehicle, driver = world
    driver.telegram_user_id = driver.telegram_chat_id = DRIVER_CHAT
    vehicle.odometer_km = 121_000
    agent, tg = make_agent(store, uncertain())
    agent.handle(tenant, msg(1, photo="d1"))
    assert "Répondez OUI" in tg.texts(DRIVER_CHAT)[0]
    agent.handle(tenant, msg(2, text="Oui"))
    assert vehicle.odometer_km == 121_411


def test_kilometrage_non_lu_redemande_une_photo(world):
    store, tenant, vehicle, _ = world
    agent, tg = buttons_agent(world, FakeReader(kind="tableau_de_bord", odometer_km=None, confidence=0.3,
                                                amount_fcfa=None, liters=None, unreadable_fields=["odometer_km"]))
    agent.handle(tenant, msg(photo="d1"))
    assert "le kilométrage" in tg.texts(DRIVER_CHAT)[0] and not tg.alerts
