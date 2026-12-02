"""Graphiques du tableau de bord, dessinés côté serveur en SVG (aucun JavaScript, compatible CSP stricte).

Chaque fonction renvoie un fragment SVG prêt à insérer dans la page. Les couleurs viennent des variables
CSS du thème (`var(--s-carburant)`, `var(--accent)`…), les libellés sont échappés.
"""
from __future__ import annotations

from html import escape
from math import cos, pi, sin

from markupsafe import Markup

from .dashboard import number

FONT = 'font-family="inherit" font-size="12"'


def short(x: float) -> str:
    """Montant court pour les axes et étiquettes : 711 600 → « 712 k », 1 250 000 → « 1,25 M »."""
    if abs(x) >= 1_000_000:
        return f"{number(x / 1_000_000, 2).rstrip('0').rstrip(',')} M"
    if abs(x) >= 1_000:
        return f"{number(x / 1_000)} k"
    return number(x)


def nice_max(x: float) -> float:
    if x <= 0:
        return 1
    p = 10 ** (len(str(int(x))) - 1)
    for m in (1, 1.2, 1.6, 2, 2.4, 3, 4, 5, 6, 8, 10):
        if x <= m * p:
            return m * p
    return 10 * p


def _svg(width: int, height: int, label: str, body: str) -> Markup:
    return Markup(f'<svg class="chart" viewBox="0 0 {width} {height}" role="img" aria-label="{escape(label)}" '
                  f'preserveAspectRatio="xMidYMid meet">{body}</svg>')


def columns(points: list[tuple[str, dict[str, float]]], series: list[tuple[str, str]], *, label: str,
            highlight_last: bool = True) -> Markup:
    """Colonnes empilées par mois. points : [(libellé du mois, {clé de série: montant})] ;
    series : [(clé, libellé)] dans l'ordre d'empilement (la clé donne la couleur var(--s-<clé>))."""
    W, H, left, right, top, bottom = 640, 240, 44, 8, 22, 26
    totals = [sum(v.get(k, 0) for k, _ in series) for _, v in points]
    vmax = nice_max(max(totals, default=0))
    ph, pw = H - top - bottom, W - left - right
    out = []
    for i in range(5):                                         # quadrillage et axe des montants
        y = top + ph - ph * i / 4
        out.append(f'<line x1="{left}" x2="{W - right}" y1="{y:.1f}" y2="{y:.1f}" stroke="var(--grid)"/>')
        out.append(f'<text x="{left - 6}" y="{y + 4:.1f}" text-anchor="end" {FONT} fill="var(--muted)">'
                   f'{escape(short(vmax * i / 4))}</text>')
    n = max(len(points), 1)
    slot = pw / n
    bw = min(46, slot * 0.56)
    for i, ((name, values), total) in enumerate(zip(points, totals)):
        x = left + slot * i + (slot - bw) / 2
        y = top + ph
        last = highlight_last and i == len(points) - 1
        for key, title in series:
            amount = values.get(key, 0)
            if amount <= 0:
                continue
            h = ph * amount / vmax
            y -= h
            out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw:.1f}" height="{h:.1f}" '
                       f'style="fill:var(--s-{key})" opacity="{1 if last else 0.78}">'
                       f'<title>{escape(name)} · {escape(title)} : {escape(short(amount))} F</title></rect>')
        if total:
            out.append(f'<text x="{x + bw / 2:.1f}" y="{y - 6:.1f}" text-anchor="middle" {FONT} '
                       f'font-weight="{700 if last else 500}" fill="var(--ink)">{escape(short(total))}</text>')
        out.append(f'<text x="{x + bw / 2:.1f}" y="{H - 8}" text-anchor="middle" {FONT} '
                   f'font-weight="{700 if last else 400}" fill="{"var(--ink)" if last else "var(--muted)"}">'
                   f'{escape(name)}</text>')
    return _svg(W, H, label, "".join(out))


def line(points: list[tuple[str, float | None]], *, label: str, unit: str = "", reference: float | None = None,
         digits: int = 1) -> Markup:
    """Courbe d'une valeur par mois ; un mois sans valeur coupe la courbe. reference : ligne pointillée."""
    W, H, left, right, top, bottom = 640, 240, 16, 16, 26, 28
    values = [v for _, v in points if v is not None]
    hi = max(values + ([reference] if reference else []), default=0)
    lo = min(values + ([reference] if reference else []), default=0)
    span = (hi - lo) or max(hi, 1)
    lo, hi = max(0.0, lo - span * 0.35), hi + span * 0.35
    ph, pw = H - top - bottom, W - left - right
    n = max(len(points), 1)
    slot = pw / n

    def y_of(v: float) -> float:
        return top + ph - ph * (v - lo) / ((hi - lo) or 1)

    out = []
    for i in range(4):
        v = lo + (hi - lo) * i / 3
        y = y_of(v)
        out.append(f'<line x1="{left}" x2="{W - right}" y1="{y:.1f}" y2="{y:.1f}" stroke="var(--grid)"/>')
    if reference:
        y = y_of(reference)
        out.append(f'<line x1="{left}" x2="{W - right}" y1="{y:.1f}" y2="{y:.1f}" stroke="var(--muted)" '
                   f'stroke-dasharray="4 4"/><text x="{W - right}" y="{y - 5:.1f}" text-anchor="end" {FONT} '
                   f'fill="var(--muted)">référence {escape(number(reference, digits))}</text>')
    xs = [left + slot * i + slot / 2 for i in range(len(points))]
    segment: list[str] = []
    segments = []
    for x, (_, v) in zip(xs, points):
        if v is None:
            if segment:
                segments.append(segment)
            segment = []
        else:
            segment.append(f"{x:.1f},{y_of(v):.1f}")
    if segment:
        segments.append(segment)
    for seg in segments:
        if len(seg) > 1:
            first_x, last_x = seg[0].split(",")[0], seg[-1].split(",")[0]
            area = " ".join(seg) + f" {last_x},{top + ph} {first_x},{top + ph}"
            out.append(f'<polygon points="{area}" fill="var(--accent)" opacity="0.08"/>')
            out.append(f'<polyline points="{" ".join(seg)}" fill="none" stroke="var(--accent)" stroke-width="2.5" '
                       f'stroke-linejoin="round" stroke-linecap="round"/>')
    for i, (x, (name, v)) in enumerate(zip(xs, points)):
        last = i == len(points) - 1
        if v is not None:
            y = y_of(v)
            out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{4.5 if last else 3.5}" fill="var(--surface)" '
                       f'stroke="var(--accent)" stroke-width="2"><title>{escape(name)} : '
                       f'{escape(number(v, digits))} {escape(unit)}</title></circle>')
            out.append(f'<text x="{x:.1f}" y="{y - 9:.1f}" text-anchor="middle" {FONT} '
                       f'font-weight="{700 if last else 500}" fill="var(--ink)">{escape(number(v, digits))}</text>')
        out.append(f'<text x="{x:.1f}" y="{H - 8}" text-anchor="middle" {FONT} font-weight="{700 if last else 400}" '
                   f'fill="{"var(--ink)" if last else "var(--muted)"}">{escape(name)}</text>')
    return _svg(W, H, label, "".join(out))


def donut(parts: list[tuple[str, str, float]], *, label: str, center: str, caption: str) -> Markup:
    """Anneau de répartition. parts : [(clé couleur, libellé, montant)]."""
    S, r, w = 180, 66, 22
    c = S / 2
    total = sum(a for _, _, a in parts)
    out = [f'<circle cx="{c}" cy="{c}" r="{r}" fill="none" stroke="var(--grid)" stroke-width="{w}"/>']
    if total > 0:
        start = -pi / 2
        for key, name, amount in parts:
            if amount <= 0:
                continue
            frac = amount / total
            end = start + 2 * pi * frac
            if frac >= 0.9999:
                out.append(f'<circle cx="{c}" cy="{c}" r="{r}" fill="none" style="stroke:var(--s-{key})" '
                           f'stroke-width="{w}"><title>{escape(name)} : 100 %</title></circle>')
            else:
                x1, y1 = c + r * cos(start), c + r * sin(start)
                x2, y2 = c + r * cos(end), c + r * sin(end)
                large = 1 if end - start > pi else 0
                out.append(f'<path d="M{x1:.2f},{y1:.2f} A{r},{r} 0 {large} 1 {x2:.2f},{y2:.2f}" fill="none" '
                           f'style="stroke:var(--s-{key})" stroke-width="{w}"><title>{escape(name)} : '
                           f'{round(100 * frac)} %</title></path>')
            start = end
    out.append(f'<text x="{c}" y="{c + 2}" text-anchor="middle" font-family="inherit" font-size="20" '
               f'font-weight="700" fill="var(--ink)">{escape(center)}</text>')
    out.append(f'<text x="{c}" y="{c + 20}" text-anchor="middle" {FONT} fill="var(--muted)">{escape(caption)}</text>')
    return _svg(S, S, label, "".join(out))


def hbars(rows: list[tuple[str, float | None, float | None, bool]], *, label: str, unit: str = "L/100",
          width: int = 640) -> Markup:
    """Barres horizontales valeur / référence. rows : [(véhicule, valeur, référence, au-dessus du seuil)]."""
    rows = [r for r in rows if r[1] is not None]
    W, left, right, row_h, top = width, 170, 56, 30, 6
    H = top * 2 + row_h * max(len(rows), 1)
    vmax = nice_max(max([v for _, v, _, _ in rows] + [ref or 0 for _, _, ref, _ in rows], default=0))
    pw = W - left - right
    out = []
    for i, (name, v, ref, over) in enumerate(rows):
        y = top + row_h * i
        text = name if len(name) <= 24 else name[:23] + "…"
        out.append(f'<text x="{left - 10}" y="{y + 19}" text-anchor="end" {FONT} fill="var(--ink-2)">'
                   f'{escape(text)}<title>{escape(name)}</title></text>')
        out.append(f'<rect x="{left}" y="{y + 8}" width="{pw}" height="14" rx="3" fill="var(--surface-2)"/>')
        w = pw * v / vmax
        color = "var(--critical)" if over else "var(--accent)"
        out.append(f'<rect x="{left}" y="{y + 8}" width="{w:.1f}" height="14" rx="3" fill="{color}">'
                   f'<title>{escape(name)} : {escape(number(v, 1))} {escape(unit)}</title></rect>')
        if ref:
            xr = left + pw * ref / vmax
            out.append(f'<line x1="{xr:.1f}" x2="{xr:.1f}" y1="{y + 4}" y2="{y + 26}" stroke="var(--ink)" '
                       f'stroke-width="2"><title>Référence : {escape(number(ref, 1))}</title></line>')
        out.append(f'<text x="{left + w + 6:.1f}" y="{y + 19}" {FONT} font-weight="600" '
                   f'fill="{color}">{escape(number(v, 1))}</text>')
    return _svg(W, H, label, "".join(out))
