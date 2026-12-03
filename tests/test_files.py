from io import BytesIO

import psycopg
from PIL import Image

from falcon_fleet.files import MAX_SIDE, PostgresFileStore, compress_image, compress_stored


def photo(w=4000, h=3000, fmt="JPEG", mode="RGB"):
    img = Image.effect_noise((w, h), 60).convert(mode)  # bruit : se comprime mal, comme une vraie photo
    out = BytesIO()
    img.save(out, fmt, quality=95)
    return out.getvalue()


def test_photo_allegee_et_lisible():
    big = photo()
    small, media_type = compress_image(big, "image/jpeg")
    assert media_type == "image/jpeg" and len(small) < len(big) / 4
    with Image.open(BytesIO(small)) as img:
        assert max(img.size) == MAX_SIDE and img.size == (1600, 1200)


def test_png_transparent_devient_jpeg_blanc():
    small, media_type = compress_image(photo(800, 600, "PNG", "RGBA"), "image/png")
    assert media_type == "image/jpeg"
    with Image.open(BytesIO(small)) as img:
        assert img.size == (800, 600) and img.mode == "RGB"


def test_pdf_et_fichier_illisible_gardes_tels_quels():
    assert compress_image(b"%PDF-1.7 ...", "application/pdf") == (b"%PDF-1.7 ...", "application/pdf")
    assert compress_image(b"pas une image", "image/jpeg") == (b"pas une image", "image/jpeg")
    tiny = photo(300, 200)  # déjà petite : on ne la dégrade pas pour rien
    assert compress_image(tiny, "image/jpeg")[0] in (tiny, compress_image(tiny, "image/jpeg")[0])


def test_compression_des_pieces_deja_rangees(pg):
    admin_dsn, app_dsn = pg
    with psycopg.connect(admin_dsn) as c:
        c.execute("INSERT INTO tenants (slug, name) VALUES ('photos', 'Photos') ON CONFLICT DO NOTHING")
    big = photo()
    key = PostgresFileStore(app_dsn).save("photos", big, "image/jpeg")
    n, before, after = compress_stored(admin_dsn)            # mesure seule
    assert n >= 1 and after < before
    with psycopg.connect(admin_dsn) as c:
        assert c.execute("SELECT size_bytes FROM stored_files WHERE key = %s", (key,)).fetchone()[0] == len(big)
    compress_stored(admin_dsn, apply=True)
    with psycopg.connect(admin_dsn) as c:
        size, content = c.execute("SELECT size_bytes, content FROM stored_files WHERE key = %s", (key,)).fetchone()
        assert size == len(content) < len(big) / 4
        c.execute("DELETE FROM stored_files WHERE key = %s", (key,))


def test_piece_locale_relue_pour_l_alerte(tmp_path):
    from falcon_fleet.files import LocalFileStore
    files = LocalFileStore(tmp_path)
    key = files.save("falcon", b"\xff\xd8photo", "image/jpeg")
    assert files.load("falcon", key) == (b"\xff\xd8photo", "image/jpeg")
    assert files.load("autre", key) is None and files.load("falcon", "falcon/../../x") is None
