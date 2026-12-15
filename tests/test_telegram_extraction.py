import json
from datetime import date
from types import SimpleNamespace

import httpx
import pytest

from falcon_fleet.extraction import Extraction, ExtractionRefused, Extractor
from falcon_fleet.telegram import TelegramClient, TelegramError, parse_update


def update(**msg):
    base = {"message_id": 7, "date": 1764500000, "chat": {"id": 42, "type": "private"},
            "from": {"id": 42, "first_name": "Bruno"}}
    base.update(msg)
    return {"update_id": 1, "message": base}


def test_parse_text_and_largest_photo():
    m = parse_update(update(text="bonjour"))
    assert m.text == "bonjour" and m.photo_file_id is None and m.chat_id == 42
    m = parse_update(update(photo=[{"file_id": "s", "file_size": 10}, {"file_id": "L", "file_size": 900}],
                            caption="plein"))
    assert m.photo_file_id == "L" and m.text == "plein"


def test_parse_ignores_groups_and_non_messages():
    assert parse_update({"update_id": 2, "edited_message": {}}) is None
    assert parse_update(update(chat={"id": -5, "type": "group"}, text="x")) is None


def test_parse_accepts_image_documents_only():
    m = parse_update(update(document={"file_id": "d", "mime_type": "image/png"}))
    assert m.document_file_id == "d"
    m = parse_update(update(document={"file_id": "z", "mime_type": "application/zip"}))
    assert m.document_file_id is None


def test_telegram_error_never_leaks_token():
    def handler(request):
        return httpx.Response(200, json={"ok": False, "description": "Unauthorized"})
    client = TelegramClient("SECRET-TOKEN", http=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(TelegramError) as err:
        client.get_me()
    assert "SECRET-TOKEN" not in str(err.value)


class FakeAnthropic:
    def __init__(self, payload=None, stop_reason="end_turn"):
        self.calls = []
        text = json.dumps(payload) if payload is not None else None
        content = [SimpleNamespace(type="text", text=text)] if text else []
        response = SimpleNamespace(stop_reason=stop_reason, content=content)
        outer = self

        class Messages:
            def create(self, **kw):
                outer.calls.append(kw)
                return response
        self.beta = SimpleNamespace(messages=Messages())


RECEIPT = {"kind": "recu_carburant", "date": "2026-11-28", "amount_fcfa": 25000, "liters": 32.5,
           "odometer_km": None, "vendor": "Total Marcory", "plate_seen": "4868 LL 01", "warning_lights": [],
           "doc_type": None, "doc_number": None, "expires_on": None, "confidence": 0.95,
           "unreadable_fields": [], "summary": "Plein de gasoil"}


def test_extractor_sends_image_with_schema_and_fallback():
    fake = FakeAnthropic(RECEIPT)
    ex = Extractor(client=fake).extract(b"jpegbytes", "image/jpeg", "Véhicule : DOKKER")
    assert ex.amount_fcfa == 25000 and ex.liters == 32.5 and ex.missing_required() == []
    call = fake.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["output_config"]["format"]["type"] == "json_schema"
    assert call["fallbacks"] == "default"
    assert call["messages"][0]["content"][0]["type"] == "image"


def test_extractor_handles_pdf_and_refusal():
    fake = FakeAnthropic(RECEIPT)
    Extractor(client=fake).extract(b"%PDF", "application/pdf")
    assert fake.calls[0]["messages"][0]["content"][0]["type"] == "document"
    with pytest.raises(ExtractionRefused):
        Extractor(client=FakeAnthropic(None, stop_reason="refusal")).extract(b"x", "image/jpeg")


def test_reflexion_longue_ne_tronque_pas_la_reponse():
    # Opus 5.5 réfléchit toujours ; un reçu manuscrit épuisait l'ancien plafond de 4 000 jetons.
    fake = FakeAnthropic(RECEIPT)
    Extractor(client=fake).extract(b"x", "image/jpeg")
    assert fake.calls[0]["max_tokens"] >= 16000
    assert "manuscrit" in fake.calls[0]["system"]
    with pytest.raises(ExtractionRefused, match="tronquée"):
        Extractor(client=FakeAnthropic(None, stop_reason="max_tokens")).extract(b"x", "image/jpeg")


def test_dates_ivoiriennes_ecrites_a_la_main():
    assert Extraction.from_json({**RECEIPT, "date": "29/11/26"}).date == date(2026, 11, 29)
    assert Extraction.from_json({**RECEIPT, "date": "29/11/2026"}).date == date(2026, 11, 29)
    assert Extraction.from_json({**RECEIPT, "date": "31/02/26"}).date is None


def test_extraction_is_defensive():
    ex = Extraction.from_json({**RECEIPT, "kind": "inconnu", "date": "le 28 novembre", "confidence": 3})
    assert ex.kind == "autre" and ex.date is None and ex.confidence == 1.0
    assert Extraction.from_json({**RECEIPT, "liters": None}).missing_required() == ["liters"]


def _with_usage(fake, model="claude-opus-5-5", **tokens):
    usage = SimpleNamespace(input_tokens=tokens.get("i", 4000), output_tokens=tokens.get("o", 2000),
                            cache_creation_input_tokens=tokens.get("w", 0), cache_read_input_tokens=tokens.get("r", 0))
    create = fake.beta.messages.create

    class Messages:
        def create(self, **kw):
            r = create(**kw)
            return SimpleNamespace(**vars(r), usage=usage, model=model)
    fake.beta = SimpleNamespace(messages=Messages())
    return fake


def test_jetons_et_cout_de_chaque_lecture():
    ex = Extractor(client=_with_usage(FakeAnthropic(RECEIPT))).extract(b"x", "image/jpeg")
    u = ex.usage
    assert (u.model, u.input_tokens, u.output_tokens, u.fallback) == ("claude-opus-5-5", 4000, 2000, False)
    assert u.total_tokens == 6000
    assert u.cost_usd == pytest.approx(4000 * 4 / 1e6 + 2000 * 20 / 1e6)   # 0,056 $
    # Modèle de secours : facturé à son propre prix, et signalé.
    u = Extractor(client=_with_usage(FakeAnthropic(RECEIPT), model="claude-opus-4-8")).extract(b"x", "image/jpeg").usage
    assert u.fallback and u.cost_usd == pytest.approx(4000 * 5 / 1e6 + 2000 * 25 / 1e6)


def test_une_lecture_refusee_est_comptee_quand_meme():
    with pytest.raises(ExtractionRefused) as err:
        Extractor(client=_with_usage(FakeAnthropic(None, stop_reason="max_tokens"), o=16000)).extract(b"x", "image/jpeg")
    assert err.value.usage.output_tokens == 16000


def test_schemas_de_lecture_acceptes_par_l_api():
    """15/12 : l'API refusait toute lecture de photo (« 17 parameters with type arrays or anyOf », limite 16)
    depuis l'ajout des champs station du reçu. Chaque schéma de sortie reste sous la limite."""
    from falcon_fleet.extraction import MAX_UNION_FIELDS, SCHEMA, ZOOM_SCHEMA, union_fields
    assert union_fields(SCHEMA) <= MAX_UNION_FIELDS - 3   # marge pour de futurs champs
    assert union_fields(ZOOM_SCHEMA) <= MAX_UNION_FIELDS
    assert set(SCHEMA["required"]) == set(SCHEMA["properties"])


def test_textes_vides_lus_comme_absents():
    from falcon_fleet.extraction import Extraction
    ex = Extraction.from_json({"kind": "recu_carburant", "confidence": 0.9, "summary": "", "vendor": " ",
                               "receipt_number": "", "plate_seen": "", "doc_number": "", "station_brand": "",
                               "station_place": "", "warning_lights": [], "unreadable_fields": []})
    assert (ex.vendor, ex.receipt_number, ex.plate_seen, ex.doc_number, ex.station_brand) == (None,) * 5
    assert Extraction.from_json({"kind": "recu_carburant", "confidence": 0.9, "summary": "",
                                 "plate_seen": "2196 HU 01"}).plate_seen == "2196 HU 01"
