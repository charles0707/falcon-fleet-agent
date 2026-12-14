"""Charte graphique commune de l'espace client et de l'administration.

Mise en page d'application professionnelle : menu latéral sombre, en-tête de page avec fil d'Ariane,
cartes et tableaux denses. Aucune ressource externe (polices système, icônes SVG en ligne), clair et
sombre suivant le réglage de l'appareil.
"""

from __future__ import annotations

from markupsafe import Markup, escape

# Icônes au trait (24×24), dessinées pour cette interface.
_PATHS = {
    "overview": '<rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/>'
                '<rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/>',
    "receipt": '<path d="M6 3h12v18l-3-2-3 2-3-2-3 2z"/><path d="M9 8h6M9 12h6"/>',
    "fuel": '<path d="M4 21V5a2 2 0 0 1 2-2h6a2 2 0 0 1 2 2v16M3 21h12M6 9h6"/>'
            '<path d="M14 11h2a2 2 0 0 1 2 2v4a1.5 1.5 0 0 0 3 0V8l-3-3"/>',
    "fleet": '<path d="M3 16V9l2-4h9l3 4h3a1 1 0 0 1 1 1v6"/><circle cx="7" cy="17" r="2"/><circle cx="17" cy="17" r="2"/>'
             '<path d="M9 17h6"/>',
    "user": '<circle cx="12" cy="8" r="4"/><path d="M4 21c1.5-4 4.5-6 8-6s6.5 2 8 6"/>',
    "clients": '<path d="M4 21V7l8-4 8 4v14"/><path d="M9 21v-5h6v5M8 10h2M14 10h2"/>',
    "settings": '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9l2.1 2.1M17 17l2.1 2.1'
                'M4.9 19.1L7 17M17 7l2.1-2.1"/>',
    "logout": '<path d="M15 4h4v16h-4M10 8l-4 4 4 4M6 12h10"/>',
    "back": '<path d="M15 6l-6 6 6 6"/>',
    "doc": '<path d="M7 3h7l4 4v14H7z"/><path d="M14 3v4h4M10 12h5M10 16h5"/>',
    "garage": '<path d="M3 21V9l9-5 9 5v12"/><path d="M7 21v-8h10v8M7 17h10"/>',
    "wrench": '<path d="M14.5 6.5a4 4 0 0 0 5 5L12 19a2.1 2.1 0 0 1-3-3l7.5-7.5a4 4 0 0 0-2-2z"/>',
    "driver": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2"/><path d="M12 14v7M10 12H3.5M14 12h6.5"/>',
    "cash": '<rect x="3" y="6" width="18" height="12" rx="2"/><circle cx="12" cy="12" r="2.5"/><path d="M6 9v.01M18 15v.01"/>',
    "alert": '<path d="M12 3l9.5 17h-19z"/><path d="M12 10v4M12 17.5v.01"/>',
    "team": '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c1-3.5 3.5-5 6.5-5s5.5 1.5 6.5 5"/><path d="M16 4.5a3.5 3.5 0 0 1 0 7M18 15c2 .6 3 2.3 3.5 5"/>',
    "lock": '<rect x="5" y="10" width="14" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/>',
    "list": '<path d="M9 6h11M9 12h11M9 18h11M4 6h.01M4 12h.01M4 18h.01"/>',
    "gauge": '<path d="M4 17a8 8 0 1 1 16 0"/><path d="M12 17l4-5"/><circle cx="12" cy="17" r="1.2"/>',
    "map": '<path d="M9 4L3 6v14l6-2 6 2 6-2V4l-6 2z"/><path d="M9 4v14M15 6v14"/>',
    "folder": '<path d="M3 6.5A1.5 1.5 0 0 1 4.5 5H9l2 2h8.5A1.5 1.5 0 0 1 21 8.5v9a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 17.5z"/>'
              '<path d="M3 10h18"/>',
}


def viewer(url: str, key: str | None, ident, label: str = "Voir", title: str = "") -> Markup:
    """Bouton « Voir » d'une pièce. Une photo s'ouvre par-dessus la page (sans script : ancre :target,
    image chargée seulement à l'ouverture) ; un PDF, qu'on ne peut pas intégrer, s'ouvre dans un onglet."""
    url, label, title = escape(url), escape(label), escape(title or "Pièce")
    if (key or "").lower().endswith(".pdf"):
        return Markup(f'<a class="btn" href="{url}" target="_blank" rel="noopener">{label}</a>')
    vid = f"voir-{escape(str(ident))}"
    return Markup(
        f'<a class="btn" href="#{vid}">{label}</a><div class="viewer" id="{vid}" role="dialog" aria-label="{title}">'
        f'<a class="viewer-bg" href="#_" aria-label="Fermer"></a><figure><img src="{url}" loading="lazy" alt="{title}">'
        f'<figcaption><span>{title}</span><a href="{url}" target="_blank" rel="noopener">Ouvrir à part</a>'
        f'<a class="btn" href="#_">Fermer</a></figcaption></figure></div>')


def icon(name: str) -> Markup:
    return Markup('<svg class="ico" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" '
                  f'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">{_PATHS[name]}</svg>')


CSS = """
:root{--bg:#f3f6fa;--surface:#fff;--surface-2:#f7f8fa;--ink:#101828;--ink-2:#344054;--muted:#667085;--line:#e4e7ec;--grid:#eef0f3;
--side:#ffffff;--side-2:#f2f4f7;--side-ink:#344054;--side-muted:#667085;--side-on:#101828;
--accent:#1f6fcf;--accent-hover:#1858ad;--on-accent:#fff;--accent-soft:#eaf2fd;--focus:#2e90fa;
--brand:#005a72;--brand-soft:#e3f0f4;--brand-ink:#0b2f4a;
--data:#1d4f91;--s-carburant:#2b7de9;--s-entretien:#f47230;--s-autres:#8cc8e8;
--critical:#b42318;--critical-soft:#fef3f2;--warning:#93370d;--warning-soft:#fffaeb;--good:#05728f;--good-soft:#e3f3f7;
--info:#175cd3;--info-soft:#eff8ff;--shadow:0 1px 2px rgba(16,24,40,.06);color-scheme:light}
@media (prefers-color-scheme:dark){:root{--bg:#0c111d;--surface:#161b26;--surface-2:#1b2230;--ink:#f5f5f6;--ink-2:#cecfd2;--muted:#94969c;--line:#2a313f;--grid:#222937;
--side:#121826;--side-2:#1b2433;--side-ink:#cecfd2;--side-muted:#94969c;--side-on:#f5f5f6;
--accent:#4fb3cc;--accent-hover:#74c6da;--on-accent:#04222b;--accent-soft:#0f2a33;--focus:#53b1fd;
--s-carburant:#338ced;--s-entretien:#e76624;--s-autres:#8fd0ec;
--critical:#f97066;--critical-soft:#3a1714;--warning:#fdb022;--warning-soft:#33240c;--good:#74c6da;--good-soft:#0f2a33;
--info:#84caff;--info-soft:#102a4c;--shadow:none;color-scheme:dark}}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 Inter,"Segoe UI",system-ui,-apple-system,Roboto,"Helvetica Neue",sans-serif;-webkit-font-smoothing:antialiased}
a{color:var(--accent);text-underline-offset:2px}
.ico{width:18px;height:18px;flex:none}

/* -- structure ------------------------------------------------------------------------------- */
.app{display:grid;grid-template-columns:248px minmax(0,1fr);min-height:100vh;background:linear-gradient(to right,var(--side) 248px,transparent 248px)}
.side{background:var(--side);color:var(--side-ink);display:flex;flex-direction:column;position:sticky;top:0;height:100vh;padding:18px 12px}
.logo{display:flex;align-items:center;gap:10px;padding:2px 8px 18px;color:var(--side-on);text-decoration:none}
.logo b{width:30px;height:30px;border-radius:8px;background:var(--accent);display:grid;place-items:center;font-size:15px;color:var(--on-accent)}
.logo span{display:flex;flex-direction:column;line-height:1.2}.logo strong{font-size:15px;letter-spacing:.01em}.logo small{font-size:11px;color:var(--side-muted)}
.org{margin:0 4px 16px;padding:10px 12px;border-radius:8px;background:var(--side-2);font-size:13px}
.org small{display:block;color:var(--side-muted);font-size:11px;text-transform:uppercase;letter-spacing:.06em}
.org strong{color:var(--side-on);display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.org form{display:flex;gap:6px;margin-top:8px}
.org select{flex:1;min-width:0;font:inherit;font-size:12px;color:var(--side-on);background:var(--side);border:1px solid #2b3a52;border-radius:6px;padding:5px 6px}
.org button{font:inherit;font-size:12px;border:1px solid #2b3a52;background:transparent;color:var(--side-ink);border-radius:6px;padding:4px 8px;cursor:pointer}
.navlabel{font-size:11px;text-transform:uppercase;letter-spacing:.08em;color:var(--side-muted);padding:12px 12px 6px}
.side nav{display:flex;flex-direction:column;gap:2px}
.side nav a{display:flex;align-items:center;gap:10px;padding:8px 12px;border-radius:6px;color:var(--side-ink);text-decoration:none;font-weight:500}
.side nav a:hover{background:var(--side-2);color:var(--side-on)}
.side nav a.on{background:var(--side-2);color:var(--side-on);box-shadow:inset 3px 0 0 var(--accent)}
.side .me{margin-top:auto;border-top:1px solid #22314a;padding:14px 8px 0;display:flex;align-items:center;gap:10px}
.avatar{width:32px;height:32px;border-radius:50%;background:var(--side-2);color:var(--side-on);display:grid;place-items:center;font-weight:600;font-size:12px;flex:none}
.me div{min-width:0;flex:1;line-height:1.3}.me strong{display:block;color:var(--side-on);font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.me small{color:var(--side-muted);font-size:11px}
.me form{margin:0}.me button{background:transparent;border:0;color:var(--side-muted);cursor:pointer;padding:6px;border-radius:6px;display:grid}
.me button:hover{color:var(--side-on);background:var(--side-2)}
.main{min-width:0;display:flex;flex-direction:column}
.content{width:100%;max-width:1680px;margin:0 auto;padding:24px 32px 56px;display:flex;flex-direction:column;gap:20px}
.crumbs{font-size:13px;color:var(--muted);display:flex;gap:6px;flex-wrap:wrap}.crumbs a{color:var(--muted);text-decoration:none}.crumbs a:hover{color:var(--ink)}
.pagehead{display:flex;flex-wrap:wrap;align-items:flex-end;justify-content:space-between;gap:12px 24px;padding-bottom:4px}
.pagehead h1{font-size:24px;line-height:1.25;font-weight:650;margin:2px 0 0;letter-spacing:-.01em}
.pagehead p{margin:4px 0 0;color:var(--muted)}
.months,.actions{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.stamp{font-size:12px;color:var(--muted)}
h2{font-size:15px;font-weight:600;margin:0}
.single{min-height:100vh;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:12px;padding:24px 16px;background:var(--bg)}.single>.flash{max-width:420px;width:100%}

/* -- cartes, indicateurs -------------------------------------------------------------------- */
.panel{background:var(--surface);border:1px solid var(--line);border-radius:10px;box-shadow:var(--shadow);padding:0;display:flex;flex-direction:column;min-width:0;scroll-margin-top:16px}
section.panel>*,div.panel>*{margin-left:20px;margin-right:20px}section.panel>:last-child,div.panel>:last-child{margin-bottom:18px}
section.panel>.panel-head,div.panel>.panel-head{margin:0 0 14px;padding:14px 20px;border-bottom:1px solid var(--line);display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:4px 12px}
section.panel>.tablewrap,div.panel>.tablewrap{margin-left:0;margin-right:0}
section.panel>* + *{margin-top:12px}section.panel>.panel-head + *{margin-top:0}
section.panel>:first-child:not(.panel-head){margin-top:18px}
.panel-head span{color:var(--muted);font-size:13px}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,440px),1fr));gap:20px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:16px}
.kpi{background:var(--surface);border:1px solid var(--line);border-radius:10px;box-shadow:var(--shadow);padding:16px 18px;display:flex;flex-direction:column;gap:4px}
.kpi .label{font-size:13px;color:var(--muted);font-weight:500}
.kpi .value{font-size:26px;line-height:1.2;font-weight:650;font-variant-numeric:tabular-nums;letter-spacing:-.01em}
.kpi .sub{font-size:12px;color:var(--muted)}
a.kpi{color:inherit;text-decoration:none;position:relative;padding-right:26px;transition:border-color .15s,box-shadow .15s}
a.kpi:hover{border-color:var(--accent);box-shadow:0 4px 14px rgba(31,111,207,.14)}
a.kpi::after{content:"›";position:absolute;top:12px;right:14px;color:var(--muted);font-size:18px;line-height:1}
a.kpi:hover::after{color:var(--accent)}
.kpi.critical{box-shadow:inset 0 3px 0 var(--critical),var(--shadow)}.kpi.warning{box-shadow:inset 0 3px 0 #f79009,var(--shadow)}
.kpi.good{box-shadow:inset 0 3px 0 var(--good),var(--shadow)}
.kpi.critical .value{color:var(--critical)}
.kpi .delta{align-self:flex-start;margin-top:2px;font-size:11.5px;font-weight:600;padding:1px 8px;border-radius:999px;background:var(--surface-2);color:var(--muted)}
.kpi .delta.warning{background:var(--warning-soft);color:var(--warning)}.kpi .delta.good{background:var(--good-soft);color:var(--good)}
.subnav.sticky{position:sticky;top:0;z-index:5;background:var(--bg);padding-top:4px}
.subnav .n{display:inline-block;min-width:18px;padding:0 6px;margin-left:4px;border-radius:999px;font-size:11px;font-weight:600;text-align:center;background:var(--surface-2);color:var(--muted)}
.subnav .n.critical{background:var(--critical-soft);color:var(--critical)}.subnav .n.warning{background:var(--warning-soft);color:var(--warning)}
.kpis.compact .value{font-size:22px}
.kpi.on{border-color:var(--accent);outline:1px solid var(--accent);outline-offset:-1px}
.kpi.on .label{color:var(--accent);font-weight:600}
form.validate{display:inline-flex;gap:6px;align-items:center}form.validate select{font:inherit;font-size:12.5px;max-width:170px;padding:4px 6px;border:1px solid var(--line);border-radius:6px;background:var(--surface)}
.grid21{display:grid;grid-template-columns:minmax(0,2fr) minmax(0,1fr);gap:20px}
@media (max-width:1100px){.grid21{grid-template-columns:minmax(0,1fr)}}
.chartbox svg.chart{display:block;width:100%;height:auto;max-height:300px}
.chartbox.narrow svg.chart{max-width:720px}
.donutbox{display:flex;flex-direction:column;align-items:center;gap:14px}
.donutbox svg.chart{width:170px;height:170px}
.dlegend{list-style:none;margin:0;padding:0;width:100%;display:flex;flex-direction:column;gap:8px}
.dlegend li{display:grid;grid-template-columns:12px 1fr auto;grid-template-rows:auto auto;column-gap:8px;align-items:center;font-size:13px}
.dlegend i{width:10px;height:10px;border-radius:3px;grid-row:1}
.dlegend b{font-variant-numeric:tabular-nums}.dlegend small{grid-column:2/4;color:var(--muted);font-size:12px}
[id]{scroll-margin-top:52px}
.narrow{max-width:420px;width:100%}
.narrow.panel{padding:0}

/* -- à traiter ------------------------------------------------------------------------------- */
.queue{list-style:none;margin-left:0!important;margin-right:0!important;padding:0;display:flex;flex-direction:column}
.queue li{display:grid;grid-template-columns:84px minmax(0,1fr) auto;gap:4px 14px;align-items:center;padding:8px 20px;border-top:1px solid var(--grid);position:relative}
.queue li:first-child{border-top:0}
.queue li::before{content:"";position:absolute;left:0;top:8px;bottom:8px;width:3px;border-radius:0 3px 3px 0;background:var(--line)}
.queue li.critical::before{background:var(--critical)}.queue li.warning::before{background:var(--warning)}.queue li.info::before{background:var(--info)}
.queue li .chip{justify-self:start}
.queue .txt{min-width:0}.queue .txt b{display:block;font-weight:600;color:var(--ink)}.queue .txt small{display:block;color:var(--muted);font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.queue .btns{gap:6px}.queue .btn{padding:4px 10px;font-size:12.5px}
details.more{margin:0!important;border-top:1px solid var(--grid)}
details.more>summary{padding:10px 20px;font-size:13px;list-style-position:inside}
details.more>.queue{border-top:1px solid var(--grid)}
section.panel:has(.queue)>details.more:last-child{margin-bottom:0!important}
section.panel:has(.queue)>.queue:last-child{margin-bottom:0}
.empty{color:var(--muted);margin:0}

/* -- badges, boutons ------------------------------------------------------------------------- */
.chip{font-size:11px;font-weight:600;letter-spacing:.02em;padding:2px 8px;border-radius:999px;white-space:nowrap;display:inline-flex;align-items:center;gap:4px;line-height:18px;border:1px solid transparent}
.chip::before{content:"";width:6px;height:6px;border-radius:50%;background:currentColor;opacity:.9}
.chip.critical{background:var(--critical-soft);color:var(--critical);border-color:color-mix(in srgb,var(--critical) 25%,transparent)}
.chip.warning{background:var(--warning-soft);color:var(--warning);border-color:color-mix(in srgb,var(--warning) 25%,transparent)}
.chip.info{background:var(--info-soft);color:var(--info);border-color:color-mix(in srgb,var(--info) 25%,transparent)}
.chip.good{background:var(--good-soft);color:var(--good);border-color:color-mix(in srgb,var(--good) 25%,transparent)}
.chip.muted{background:var(--surface-2);color:var(--muted);border-color:var(--line)}
.btns{display:flex;gap:8px;flex-wrap:wrap;justify-content:flex-end}.btns form{margin:0}
.btn,button.big{font:500 13px/20px inherit;font-family:inherit;border-radius:6px;padding:5px 12px;cursor:pointer;border:1px solid var(--line);background:var(--surface);color:var(--ink-2);text-decoration:none;display:inline-flex;align-items:center;gap:6px;box-shadow:var(--shadow);white-space:nowrap}
.btn:hover{background:var(--surface-2);color:var(--ink)}
.btn.primary,button.big{background:var(--accent);border-color:var(--accent);color:var(--on-accent)}
.btn.primary:hover,button.big:hover{background:var(--accent-hover);border-color:var(--accent-hover)}
button.big{padding:9px 16px;justify-content:center;font-weight:600}
.btn:focus-visible,button:focus-visible,a:focus-visible,input:focus-visible,select:focus-visible{outline:2px solid var(--focus);outline-offset:2px}

/* -- tableaux --------------------------------------------------------------------------------- */
.tablewrap{overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:10px 12px;border-bottom:1px solid var(--grid);white-space:nowrap;vertical-align:middle}
thead th{background:var(--surface-2);font-size:12px;color:var(--muted);font-weight:500;border-bottom:1px solid var(--line)}
tbody tr:hover td{background:var(--surface-2)}
.grid2 th,.grid2 td{padding:9px 8px}.grid2 th:first-child,.grid2 td:first-child{padding-left:16px}.grid2 th:last-child,.grid2 td:last-child{padding-right:16px}
tbody tr:last-child td{border-bottom:0}
td:first-child,th:first-child{padding-left:20px}td:last-child,th:last-child{padding-right:20px}
td.wrap-text{white-space:normal;min-width:220px}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}
tfoot td{font-weight:600;border-top:1px solid var(--line);border-bottom:0;background:var(--surface-2)}
small.m,.m{color:var(--muted)}
td b{font-weight:600}

/* -- graphiques -------------------------------------------------------------------------------- */
.legend{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:12px;color:var(--muted)}
.legend span{display:inline-flex;align-items:center;gap:6px}.legend i{width:10px;height:10px;border-radius:3px;display:inline-block}
.meter{height:12px;border-radius:999px;background:var(--surface-2);border:1px solid var(--line);overflow:hidden}
.meter span{display:block;height:100%;background:var(--data);border-radius:999px}
.meter span.warning{background:#d4922a}.meter span.critical{background:var(--critical)}
.quota{display:flex;align-items:center;gap:18px;flex-wrap:wrap}.quota .meter{flex:1 1 240px}.quota p{margin:0}
.bars{display:flex;flex-direction:column;gap:10px}
.bar{display:grid;grid-template-columns:minmax(90px,170px) 1fr;gap:12px;align-items:center}
.bar .name{font-size:12px;text-align:right;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ink-2)}
.bar .track{display:flex;align-items:center;gap:8px;min-width:0}
.bar .fill{display:flex;gap:2px;height:16px;flex:none}
.bar .fill span{height:100%;min-width:2px}.bar .fill span:first-child{border-radius:3px 0 0 3px}.bar .fill span:last-child{border-radius:0 3px 3px 0}
.bar .fill span:only-child{border-radius:3px}
.bar .total{font-size:12px;font-weight:600;font-variant-numeric:tabular-nums;white-space:nowrap}
.axis{display:grid;grid-template-columns:minmax(90px,170px) 1fr;gap:12px;font-size:11px;color:var(--muted)}
.axis div{display:flex;justify-content:space-between;border-top:1px solid var(--grid);padding-top:4px}
.timeline{list-style:none;margin-left:0!important;margin-right:0!important;padding:0}
.timeline li{display:grid;grid-template-columns:96px 1fr auto;gap:12px;align-items:center;padding:10px 20px;border-top:1px solid var(--grid)}
.timeline li:first-child{border-top:0}
.timeline .d{font-variant-numeric:tabular-nums;font-weight:600}
section.panel:has(.timeline)>.timeline:last-child{margin-bottom:0}
.report{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}
.report div{background:var(--surface-2);border:1px solid var(--grid);border-radius:8px;padding:12px 14px}
.report b{display:block;font-size:18px;font-weight:650;font-variant-numeric:tabular-nums;margin:2px 0}
.report small{color:var(--muted);font-size:12px}
.note{font-size:12px;color:var(--muted);margin:0}
.options{border:1px solid var(--line);border-radius:8px;padding:10px 14px;margin:12px 0;display:grid;gap:8px}
.options legend{font-weight:600;padding:0 4px}
.options label.check{display:flex;gap:8px;align-items:flex-start;font-weight:400}

/* -- formulaires, messages -------------------------------------------------------------------- */
.flash{padding:10px 14px;border-radius:8px;border:1px solid var(--line);background:var(--surface);font-weight:500;box-shadow:var(--shadow)}
.flash.ok{color:var(--good);background:var(--good-soft);border-color:color-mix(in srgb,var(--good) 30%,transparent)}
.flash.err{color:var(--critical);background:var(--critical-soft);border-color:color-mix(in srgb,var(--critical) 30%,transparent)}
form.stack{display:flex;flex-direction:column;gap:14px}
label{display:block;font-size:13px;font-weight:500;color:var(--ink-2)}
input,select{font:inherit;color:var(--ink);background:var(--surface);border:1px solid var(--line);border-radius:6px;padding:7px 10px;box-shadow:var(--shadow);max-width:100%}
label input,label select,form.stack input{display:block;width:100%;margin-top:6px}
input[type=checkbox]{width:16px;height:16px;padding:0;box-shadow:none;accent-color:var(--accent)}
.subnav{display:flex;gap:4px;flex-wrap:wrap;border-bottom:1px solid var(--line)}
.subnav a{font-size:13px;font-weight:500;text-decoration:none;padding:8px 12px;color:var(--muted);border-bottom:2px solid transparent;margin-bottom:-1px}
.subnav a:hover{color:var(--ink);border-bottom-color:var(--line)}
.formrow{display:flex;flex-wrap:wrap;gap:12px;align-items:end}.formrow label{flex:1 1 170px}
td input,td select,form.inline input{margin:0;display:inline-block;width:auto;padding:5px 8px}
td input.km,form.inline input.km{width:160px}td input.s{width:84px}td select{max-width:190px}
form.inline{display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin:0}
details summary{cursor:pointer;color:var(--accent);font-weight:500}details[open] summary{margin-bottom:12px}
.viewer{display:none;position:fixed;inset:0;z-index:1000;align-items:center;justify-content:center;padding:24px}
.viewer:target{display:flex}.viewer-bg{position:absolute;inset:0;background:rgba(16,24,40,.78)}
.viewer figure{position:relative;margin:0;max-width:min(1100px,100%);max-height:100%;display:flex;flex-direction:column;gap:10px;background:#fff;border-radius:12px;padding:12px;box-shadow:0 20px 50px rgba(0,0,0,.35)}
.viewer img{display:block;max-width:100%;max-height:calc(100vh - 140px);object-fit:contain;margin:0 auto;border-radius:6px;background:#f2f4f7}
.viewer figcaption{display:flex;align-items:center;gap:16px;font-size:13px;color:var(--ink-2)}.viewer figcaption span{flex:1;font-weight:600}
ul.plain{margin:0;padding-left:16px;font-size:13px;line-height:1.6}td details[open] summary{margin-bottom:4px}
.callout{background:var(--surface-2);border:1px solid var(--grid);border-radius:8px;padding:12px 16px}.callout p{margin:4px 0 8px}
code{font:12px/1.4 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;word-break:break-all;white-space:normal;background:var(--surface-2);border:1px solid var(--grid);border-radius:4px;padding:1px 5px}
.single>*{width:100%}.single .narrow{margin:0 auto}
.login-head{text-align:center;padding:28px 20px 8px!important;margin:0!important}.login-head h1{font-size:20px;margin:12px 0 2px}.login-head p{margin:0}
.logo-mark{width:40px;height:40px;border-radius:10px;background:var(--accent);color:var(--on-accent);display:inline-grid;place-items:center;font-weight:700;font-size:18px}
.powered{text-align:center;margin-top:16px}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}

/* -- écrans étroits : le menu latéral passe en haut ------------------------------------------- */
@media (max-width:900px){
.app{grid-template-columns:minmax(0,1fr);background:none}.side{min-width:0}
.side{position:static;height:auto;padding:12px 12px 8px}
.logo{padding:0 4px 10px}.org{margin:0 0 8px}.navlabel{display:none}
.side nav{flex-direction:row;overflow-x:auto;gap:4px;padding-bottom:4px}
.side nav a{white-space:nowrap;padding:6px 10px}.side nav a.on{box-shadow:inset 0 -2px 0 var(--accent)}
.side .me{margin-top:8px;padding-top:10px}
.content{padding:16px 16px 48px;gap:16px}
}
@media (max-width:560px){
.chartbox{overflow-x:auto}.chartbox svg.chart{min-width:500px}.subnav.sticky{flex-wrap:nowrap;overflow-x:auto}.subnav.sticky a{white-space:nowrap}.queue li{grid-template-columns:1fr}.queue .txt small{white-space:normal}details.more>summary{padding:10px 16px}.btns{justify-content:flex-start}
.timeline li{grid-template-columns:80px 1fr}.timeline li .chip{grid-column:2;justify-self:start}
section.panel>*{margin-left:16px;margin-right:16px}section.panel>.panel-head{padding:12px 16px}.queue li,.timeline li{padding:12px 16px}
}

/* -- menu clair aux couleurs du logo ------------------------------------------------------------ */
.side{border-right:1px solid var(--line)}
.logo strong{color:var(--brand)}.logo b,.logo-mark{background:var(--brand)}
.org{background:var(--surface);border:1px solid color-mix(in srgb,var(--accent) 28%,transparent);border-left:3px solid var(--accent);box-shadow:none}
.org small{color:var(--accent)}.org strong{color:var(--brand-ink);font-size:14px}
.org select{background:var(--surface);color:var(--ink);border-color:var(--line)}
.org button{border-color:var(--line);color:var(--ink-2)}.org button:hover{background:var(--accent-soft)}
.side nav a:hover{background:var(--side-2);color:var(--ink)}
.side nav a.on,.side nav a.on:hover{background:var(--accent);color:#fff;box-shadow:0 2px 6px rgba(31,111,207,.28)}
.side nav a:hover{background:var(--accent-soft);color:var(--accent)}
.side .me{border-top-color:var(--line)}
.avatar{background:var(--brand);color:#fff}
.me button:hover{background:var(--accent-soft);color:var(--accent)}
.panel-head h2{color:var(--brand-ink)}.pagehead h1{color:var(--brand-ink)}
section.panel{border-color:#e1e7ef}.kpi{border-color:#e1e7ef}thead th{background:#f1f5fa!important;color:#475467}
@media (max-width:900px){.side{border-right:0;border-bottom:1px solid var(--line)}.side nav a.on{box-shadow:none}}
/* sous-rubriques du tableau de bord : retrait sous « Tableau de bord », trait de rappel à gauche */
.subitems{display:flex;flex-direction:column;gap:1px;margin:2px 0 6px 22px;padding-left:8px;border-left:1px solid var(--line)}
.side nav a.sub{padding:5px 10px;font-size:13px;font-weight:500;color:var(--ink-2)}
.side nav a.sub.on,.side nav a.sub.on:hover{background:var(--accent-soft);color:var(--accent);font-weight:600;box-shadow:inset 3px 0 0 var(--accent)}
.queue.mini li{grid-template-columns:84px minmax(0,1fr);padding:7px 20px}
/* cartes de rubrique (synthèse de la gestion) */
.hub{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:12px;padding:0 0 20px}
a.hubcard{display:grid;grid-template-columns:40px minmax(0,1fr);grid-template-rows:auto auto;gap:4px 12px;padding:14px 16px;border:1px solid var(--line);border-radius:10px;background:var(--surface);color:var(--ink);text-decoration:none;transition:border-color .15s,box-shadow .15s}
a.hubcard:hover{border-color:var(--accent);box-shadow:0 4px 14px rgba(31,111,207,.12)}
a.hubcard .ico{grid-row:1/3;width:40px;height:40px;padding:9px;border-radius:10px;background:var(--accent-soft);color:var(--accent)}
a.hubcard b{display:block;font-size:15px;color:var(--brand-ink)}a.hubcard small{display:block;color:var(--muted);font-size:12.5px;line-height:1.45}
a.hubcard em{grid-column:2;justify-self:start;font-style:normal;font-size:12px;font-weight:600;padding:2px 8px;border-radius:999px;background:var(--surface-2);color:var(--ink-2)}
a.hubcard em.critical{background:var(--critical-soft);color:var(--critical)}a.hubcard em.warning{background:var(--warning-soft);color:var(--warning)}a.hubcard em.good{background:var(--good-soft);color:var(--good)}
/* carte en direct */
.mapbox{padding:0;overflow:hidden}section.panel.mapbox>#carte{margin:0!important}#carte{height:580px;min-height:420px;background:#e8eef5}
.leaflet-container{font:inherit}.seg{display:inline-flex;border:1px solid var(--line);border-radius:8px;background:var(--surface);padding:2px;gap:2px}.seg a{padding:5px 12px;border-radius:6px;color:var(--ink-2);text-decoration:none;font-weight:500;font-size:13px}.seg a:hover{background:var(--accent-soft);color:var(--accent)}.seg a.on{background:var(--accent);color:#fff}
.seg button{font:inherit;font-size:13px;font-weight:500;border:0;background:none;padding:5px 12px;border-radius:6px;color:var(--ink-2);cursor:pointer}.seg button:hover{background:var(--accent-soft);color:var(--accent)}.seg button.on{background:var(--accent);color:#fff}.topbar{display:flex;align-items:center;justify-content:space-between;gap:12px}
.topbar .logout{margin:0}.topbar .logout .btn{display:inline-flex;align-items:center;gap:6px;white-space:nowrap}
.topbar .logout .ico{width:15px;height:15px}
.topbar .logout .btn{color:var(--critical);border-color:color-mix(in srgb,var(--critical) 35%,transparent);background:var(--surface)}
.topbar .logout .btn:hover{background:var(--critical);border-color:var(--critical);color:#fff}
.me button{color:var(--side-muted)}.me button:hover{background:var(--critical-soft);color:var(--critical)}
.period{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.stepper{display:inline-flex;align-items:stretch;border:1px solid var(--line);border-radius:8px;background:var(--surface);overflow:hidden}
.stepper a,.stepper .off{display:grid;place-items:center;width:34px;font-size:18px;line-height:1;color:var(--ink-2);text-decoration:none}
.stepper a:hover{background:var(--accent-soft);color:var(--accent)}.stepper .off{color:var(--line)}
.stepper .cur{padding:6px 14px;min-width:150px;text-align:center;font-weight:600;font-size:13.5px;color:var(--brand-ink);border-left:1px solid var(--line);border-right:1px solid var(--line);white-space:nowrap}
@media (max-width:560px){.period{width:100%}.period .seg{flex:none}.stepper{flex:1 1 160px;min-width:0}.stepper .cur{flex:1;min-width:0;padding:6px 6px;overflow:hidden;text-overflow:ellipsis}}
.mapseg{box-shadow:0 2px 8px rgba(16,24,40,.16)}
.mapfull button{display:inline-flex;align-items:center;gap:6px}
.mapfull svg{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.mapbox:fullscreen,.mapbox.full{border-radius:0;border:0;background:var(--surface);display:flex;flex-direction:column}
.mapbox.full{position:fixed;inset:0;z-index:1000}
.mapbox:fullscreen>#carte,.mapbox.full>#carte{flex:1 1 auto;height:auto!important;min-height:0}
.mapbox:fullscreen>.maplegend,.mapbox.full>.maplegend{margin:0!important}
html.map-full,html.map-full body{overflow:hidden}.mpop{display:flex;flex-direction:column;gap:2px;font-size:13px}.mpop b{color:var(--brand-ink)}.mpop span{color:var(--ink-2)}
.vlist{list-style:none;margin:0!important;padding:0;max-height:560px;overflow:auto}
.vlist li{display:grid;grid-template-columns:12px minmax(0,1fr) auto;gap:12px;align-items:center;padding:10px 20px;border-top:1px solid var(--grid);cursor:pointer}
.vlist li:first-child{border-top:0}.vlist li:hover{background:var(--accent-soft)}
.vlist b{display:block;font-weight:600}.vlist small{display:block;color:var(--muted);font-size:12px}.vlist .vmeta{color:var(--ink);font-variant-numeric:tabular-nums}.vlist .vmeta:empty{display:none}.vstate{text-align:right}
.dot{width:12px;height:12px;border-radius:50%;background:#98a2b3;box-shadow:0 0 0 3px #fff,0 0 0 4px var(--line)}
.dot.route{background:#1f6fcf}.dot.arret{background:#05728f}.dot.signal{background:#dc6803}
.stamp{color:var(--muted);font-size:13px}
.vmark{background:none;border:0}.vm{display:grid;place-items:center;width:32px;height:32px;border-radius:50%;font:700 15px/1 Inter,system-ui,sans-serif;color:#fff;box-shadow:0 1px 4px rgba(16,24,40,.35)}
.vm.route{background:#1f6fcf;border:2px solid #fff}.vm.route svg{width:18px;height:18px;fill:#fff;margin-top:-2px}
.vm.arret{width:26px;height:26px;border-radius:7px;background:#05728f;border:2px solid #fff;margin:3px}.vm.signal{width:26px;height:26px;background:#dc6803;border:2px solid #fff;margin:3px}
.maplegend{display:flex;flex-wrap:wrap;gap:6px 18px;padding:10px 16px;border-top:1px solid var(--line);font-size:12.5px;color:var(--ink-2)}
.maplegend span{display:inline-flex;align-items:center;gap:6px}.maplegend i{display:inline-grid;place-items:center;width:18px;height:18px;border-radius:5px;font:700 11px/1 Inter,system-ui,sans-serif;font-style:normal;color:#fff}
.maplegend i.arret{background:#05728f}.maplegend i.signal{background:#dc6803;border-radius:50%}.maplegend svg{width:18px;height:18px;padding:3px;border-radius:50%;background:#1f6fcf;fill:#fff;transform:rotate(45deg)}
#stations-map{height:460px;min-height:360px;background:#e8eef5}section.panel.mapbox>#stations-map{margin:0!important}
.maplegend i.ok{background:#1d4f91;border-radius:50%}.maplegend i.off{background:#c0392b;border-radius:50%}
@media (max-width:560px){#carte{height:420px}#stations-map{height:360px}.vlist li{padding:10px 16px}}
.profile{display:grid;grid-template-columns:auto minmax(0,1fr);gap:16px;align-items:center;padding:20px}
.profile .avatar{width:56px;height:56px;font-size:18px}.profile dl{display:grid;grid-template-columns:140px minmax(0,1fr);gap:6px 12px;margin:0}.profile dt{color:var(--muted)}.profile dd{margin:0;font-weight:500}
@media (max-width:560px){.hub{padding:0 0 16px;grid-template-columns:1fr}.profile dl{grid-template-columns:1fr}}
@media (max-width:900px){.subitems{display:contents}.side nav a.sub{font-size:13px}.side nav a.sub.on,.side nav a.sub.on:hover{box-shadow:inset 0 -2px 0 var(--accent)}}
/* Bande du haut en bleu plein : logo (menu) et fil d'Ariane + déconnexion (page) sur la même hauteur. */
.topbar{display:flex;align-items:center;justify-content:space-between;gap:12px;height:64px;padding:0 32px;background:var(--accent);color:#fff;position:sticky;top:0;z-index:500;box-shadow:0 1px 0 rgba(11,47,74,.25)}
.topbar .crumbs,.topbar .crumbs a{color:rgba(255,255,255,.82)}.topbar .crumbs a:hover{color:#fff}
.topbar .crumbs span:last-child{color:#fff;font-weight:600}
.topbar .logout .btn{background:transparent;border-color:rgba(255,255,255,.55);color:#fff;font-weight:500}
.topbar .logout .btn:hover{background:var(--critical);border-color:var(--critical);color:#fff}
.side .logo{margin:-18px -12px 16px;padding:0 20px;height:64px;background:var(--accent);color:#fff}
.side .logo strong{color:#fff}.side .logo small{color:rgba(255,255,255,.78)}
.side .logo b{background:#fff;color:var(--accent)}
@media (max-width:900px){.app{position:relative}.side .logo{margin:-12px -12px 10px;height:56px;padding:0 16px}
.topbar{position:absolute;top:0;right:0;height:56px;padding:0 16px;background:transparent;box-shadow:none}
.topbar .crumbs{display:none}.topbar .logout .btn{padding:5px 10px}}
/* == Charte FALCON (v2) ============================================================================
   Couche finale : elle remplace les réglages précédents sans toucher aux gabarits.
   Principes : une police dessinée pour les données (IBM Plex Sans, servie par le service), une seule
   couleur d'action, aucun dégradé ni ombre décorative, filets fins, chiffres alignés, densité métier. */
@font-face{font-family:"Plex";src:url(/fonts/plex-sans-400.woff2) format("woff2");font-weight:400;font-display:swap}
@font-face{font-family:"Plex";src:url(/fonts/plex-sans-500.woff2) format("woff2");font-weight:500;font-display:swap}
@font-face{font-family:"Plex";src:url(/fonts/plex-sans-600.woff2) format("woff2");font-weight:600 700;font-display:swap}
:root{--bg:#f4f6f9;--surface:#fff;--surface-2:#f7f9fb;--ink:#101a2b;--ink-2:#36435a;--muted:#647089;--line:#e0e5ec;--grid:#edf0f4;
--chrome:#0b2545;--chrome-2:#14325a;--chrome-ink:#c3cfdf;
--brand:#123c6e;--brand-soft:#e9eff7;--brand-ink:#0b2545;--accent:#1d4f91;--accent-hover:#163f75;--accent-soft:#eaf0f8;
--data:#1d4f91;--s-carburant:#1d4f91;--s-entretien:#d4922a;--s-autres:#a7b8cc;
--critical:#b42318;--critical-soft:#fdf1f0;--warning:#8a5300;--warning-soft:#fdf6e8;--good:#123c6e;--good-soft:#e9eff7;
--info:#3d5a80;--info-soft:#eef2f7;--shadow:none;--r:6px}
body{font-family:"Plex","IBM Plex Sans",system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;font-size:13.5px;line-height:1.5;background:var(--bg);color:var(--ink);font-feature-settings:"kern"}
.value,.num,td.num,.total,.d,.report b,.stepper .cur,.dlegend b,.vmeta{font-variant-numeric:tabular-nums lining-nums}

/* bande du haut : bleu foncé FALCON, couleur dominante de la marque */
.topbar{height:56px;padding:0 28px;background:var(--chrome);box-shadow:none;border-bottom:1px solid var(--chrome)}
.topbar .crumbs{font-size:13px}.topbar .crumbs,.topbar .crumbs a{color:var(--chrome-ink)}.topbar .crumbs span:last-child{color:#fff;font-weight:500}
.topbar .logout .btn{height:30px;padding:0 10px;border:1px solid rgba(255,255,255,.18);background:transparent;color:var(--chrome-ink);font-weight:500;font-size:12.5px}
.topbar .logout .btn:hover{background:rgba(255,255,255,.08);border-color:rgba(255,255,255,.3);color:#fff}
.side .logo{height:56px;margin:-16px -12px 12px;padding:0 18px;background:var(--chrome);gap:10px}
.side .logo b,.logo-mark{width:28px;height:28px;border-radius:5px;background:#fff;color:var(--brand);font-weight:700;font-size:14px}
.logo-mark{background:var(--brand);color:#fff}
.side .logo img{display:block;height:28px;width:auto}
.side .logo span{padding-left:10px;border-left:1px solid rgba(255,255,255,.22)}
.side .logo strong{color:#fff;font-size:13px;font-weight:600;letter-spacing:.02em}.side .logo small{color:var(--chrome-ink);font-size:10.5px}
.login-head .logo-full{display:block;margin:0 auto 6px;height:44px;width:auto}

/* menu latéral blanc, sélection sobre */
.app{grid-template-columns:232px minmax(0,1fr);background:linear-gradient(to right,var(--surface) 231px,var(--line) 231px,var(--line) 232px,transparent 232px)}
.side{padding:16px 10px;background:var(--surface);border-right:1px solid var(--line)}
.org{margin:0 6px 8px;padding:6px 8px 12px;background:none;border:0;border-bottom:1px solid var(--line);border-radius:0}
.org small{color:var(--muted);font-size:10.5px;font-weight:500;letter-spacing:.07em}.org strong{color:var(--ink);font-size:13.5px;font-weight:600}
.navlabel{font-size:10.5px;font-weight:500;letter-spacing:.07em;color:var(--muted);padding:12px 10px 4px}
.side nav{gap:1px}
.side nav a{padding:7px 10px;border-radius:var(--r);font-size:13.5px;font-weight:500;color:var(--ink-2);gap:10px}
.side nav a .ico{width:17px;height:17px;color:var(--muted)}
.side nav a:hover{background:var(--surface-2);color:var(--ink)}
.side nav a.on,.side nav a.on:hover{background:#edf1f7;color:var(--ink);font-weight:600;box-shadow:inset 2px 0 0 var(--brand)}
.side nav a.on .ico{color:var(--brand)}
.subitems{margin:2px 0 6px 18px;padding-left:10px;border-left:1px solid var(--line)}
.side nav a.sub{padding:5px 10px;font-size:13px;font-weight:400;color:var(--muted)}
.side nav a.sub:hover{background:none;color:var(--ink)}
.side nav a.sub.on,.side nav a.sub.on:hover{background:none;color:var(--brand);font-weight:600;box-shadow:inset 2px 0 0 var(--brand)}
.side .me{border-top:1px solid var(--line);padding:12px 6px 0}.side .me form{display:none}
.avatar{width:30px;height:30px;background:#e7edf6;color:var(--brand);font-size:11.5px}
.me strong{font-size:13px;font-weight:600}.me small{font-size:11.5px}

/* page */
.content{padding:24px 28px 56px;gap:16px;max-width:1560px}
.pagehead{padding-bottom:0;align-items:center}
.pagehead h1{font-size:20px;font-weight:600;letter-spacing:-.01em;color:var(--ink);margin:0}
.pagehead p{font-size:13px;margin-top:2px}
h2,.panel-head h2{font-size:13.5px;font-weight:600;color:var(--ink);letter-spacing:0}

/* indicateurs : une seule bande, cellules séparées par des filets */
.kpis{gap:0;background:var(--surface);border:1px solid var(--line);border-radius:8px;overflow:hidden;grid-template-columns:repeat(auto-fit,minmax(170px,1fr))}
.kpi,.kpi.critical,.kpi.warning,.kpi.good{border:0;border-radius:0;box-shadow:1px 0 0 var(--line),0 1px 0 var(--line);padding:14px 16px 13px;gap:2px;background:var(--surface)}
.kpi .label{font-size:12px;font-weight:500;color:var(--muted);display:flex;align-items:center;gap:6px}
.kpi.critical .label::before,.kpi.warning .label::before{content:"";width:6px;height:6px;border-radius:50%;background:var(--critical)}
.kpi.warning .label::before{background:#d4922a}
.kpi .value{font-size:22px;font-weight:600;letter-spacing:-.015em;color:var(--ink);line-height:1.25}
.kpi.critical .value{color:var(--critical)}
.kpis.compact .value{font-size:20px}
.kpi .sub{font-size:12px;color:var(--muted);line-height:1.4}
.kpi .delta{font-size:11.5px;font-weight:500;padding:0;background:none!important;border-radius:0;color:var(--muted)}
.kpi .delta.warning{color:var(--warning)}.kpi .delta.good{color:var(--good)}
a.kpi{padding-right:16px}a.kpi::after{content:none}
a.kpi:hover{background:var(--surface-2);box-shadow:1px 0 0 var(--line),0 1px 0 var(--line);border:0}
a.kpi:hover .label{color:var(--accent)}
.kpi.on{outline:0;background:var(--accent-soft)}.kpi.on .label{color:var(--accent)}

/* cartes */
.panel,section.panel{border:1px solid var(--line);border-radius:8px;box-shadow:none}
section.panel>.panel-head,div.panel>.panel-head{min-height:46px;padding:10px 16px;margin-bottom:12px}
section.panel>*,div.panel>*{margin-left:16px;margin-right:16px}section.panel>:last-child,div.panel>:last-child{margin-bottom:16px}
section.panel>.tablewrap,div.panel>.tablewrap,section.panel>.queue,section.panel>.timeline,section.panel>.vlist{margin-left:0;margin-right:0}
.panel-head span{font-size:12px}
.panel-head a{font-size:12.5px;font-weight:500;text-decoration:none}.panel-head a:hover{text-decoration:underline}
.grid2,.grid21{gap:16px}
a{text-decoration:none}a:hover{text-decoration:underline}

/* tableaux denses */
table{font-size:13px}
th,td{padding:8px 12px}td:first-child,th:first-child{padding-left:16px}td:last-child,th:last-child{padding-right:16px}
thead th,thead th[class]{background:var(--surface-2)!important;color:var(--muted)!important;font-size:11px;font-weight:500;text-transform:uppercase;letter-spacing:.05em;border-bottom:1px solid var(--line);padding-top:7px;padding-bottom:7px}
tbody tr:hover td{background:#fafbfc}
tfoot td{background:var(--surface-2)}

/* étiquettes d'état : rectangles sobres, sans pastille */
.chip{border-radius:4px;font-size:11.5px;font-weight:500;letter-spacing:0;padding:0 6px;line-height:20px;border:1px solid transparent}
.chip::before{content:none}
.chip.critical{background:var(--critical-soft);color:var(--critical);border-color:#f3d3cf}
.chip.warning{background:var(--warning-soft);color:var(--warning);border-color:#f0dcbf}
.chip.info{background:var(--info-soft);color:var(--info);border-color:#d3e2f4}
.chip.good{background:var(--good-soft);color:var(--good);border-color:#cdd9ea}
.chip.muted{background:var(--surface-2);color:var(--muted);border-color:var(--line)}

/* boutons et champs */
.btn,button.big{height:32px;padding:0 12px;font:500 13px/1 inherit;font-family:inherit;border-radius:var(--r);box-shadow:none;border:1px solid #d5d9de;color:var(--ink-2)}
.btn:hover{background:var(--surface-2);border-color:#c4c9cf;color:var(--ink)}
.btn.primary,button.big{background:var(--accent);border-color:var(--accent);color:#fff}
.btn.primary:hover,button.big:hover{background:var(--accent-hover);border-color:var(--accent-hover)}
button.big{height:38px;font-weight:600}
.queue .btn{height:28px;padding:0 10px;font-size:12.5px}
input,select{border-radius:var(--r);border-color:#d5d9de;box-shadow:none;padding:6px 10px;font-size:13px}
input:focus,select:focus{outline:2px solid color-mix(in srgb,var(--accent) 35%,transparent);outline-offset:0;border-color:var(--accent)}
label{font-size:12.5px;color:var(--ink-2)}
.flash{border-radius:var(--r);box-shadow:none;font-size:13px}

/* sélecteur de période */
.seg{background:var(--surface-2);border-color:var(--line);border-radius:7px}
.seg a,.seg button{padding:4px 12px;border-radius:5px;font-size:12.5px;color:var(--muted)}
.seg a:hover,.seg button:hover{background:none;color:var(--ink)}
.seg a.on,.seg button.on{background:var(--surface);color:var(--ink);font-weight:600;box-shadow:0 0 0 1px var(--line),0 1px 2px rgba(16,24,40,.06)}
.stepper{border-radius:7px;border-color:var(--line)}.stepper a:hover{background:var(--surface-2);color:var(--ink)}
.stepper .cur{font-size:13px;font-weight:600;color:var(--ink);min-width:140px;padding:5px 12px}

/* listes d'alertes */
.queue li{grid-template-columns:92px minmax(0,1fr) auto;padding:9px 16px}
.queue li::before{width:2px;top:0;bottom:0;border-radius:0}
.queue .txt b{font-weight:500}
.timeline li{padding:9px 16px}

/* rubriques de gestion */
.hub{gap:10px}
a.hubcard{border-radius:8px;padding:14px;transition:border-color .12s,background .12s}
a.hubcard:hover{border-color:#c4ccd4;background:var(--surface-2);box-shadow:none;text-decoration:none}
a.hubcard .ico{width:34px;height:34px;padding:8px;border-radius:6px;background:#edf1f7;color:var(--brand)}
a.hubcard b{font-size:14px;font-weight:600;color:var(--ink)}
a.hubcard em{border-radius:4px;font-weight:500;padding:0 6px;line-height:20px}

/* graphiques */
.legend{font-size:12px}.legend i{width:8px;height:8px;border-radius:2px}
.dlegend i{width:8px;height:8px;border-radius:2px}
.bar .fill{height:14px}.bar .fill span:first-child{border-radius:2px 0 0 2px}.bar .fill span:last-child{border-radius:0 2px 2px 0}.bar .fill span:only-child{border-radius:2px}
.report div{border-radius:6px;background:var(--surface-2);border-color:var(--grid)}
.report b{font-size:17px;font-weight:600}

/* connexion */
.single{background:var(--bg)}
.login-head h1{font-size:18px;font-weight:600}
.narrow.panel{border-radius:10px}

/* formulaires dans les tableaux : une ligne par enregistrement, boutons toujours visibles */
td form.formrow,td form.inline{flex-wrap:nowrap}
td .btns{justify-content:flex-end;flex-wrap:wrap;width:max-content;max-width:196px;margin-left:auto;gap:6px}
td form.validate{flex-wrap:wrap;justify-content:flex-end;gap:6px;width:180px}td form.validate select{max-width:100%;flex:1 1 100%}
td input.m{width:128px;color:var(--ink)}td input.s{width:62px}td select{max-width:150px}
th,td{padding-left:10px;padding-right:10px}
td.wrap-text{min-width:150px;max-width:240px}
section.panel>.maplegend{margin:0}#entretiens td:nth-child(7){white-space:normal;min-width:150px}#entretiens td input.m{width:110px}#entretiens td form.formrow{flex-direction:column;align-items:stretch;gap:4px}
td.two small{display:block;color:var(--muted);font-size:12px;line-height:1.35}
td.wrap-text small{font-size:12px;line-height:1.4;display:block}
td .btn{height:28px;padding:0 10px;font-size:12.5px}
/* cases à cocher avec libellé */
label.check{display:flex!important;align-items:flex-start;gap:10px;font-weight:400;color:var(--ink)}
label.check input[type=checkbox],label input[type=checkbox]{display:inline-block;width:16px;height:16px;margin:2px 0 0;flex:none}
.options{border-color:var(--line);border-radius:8px;padding:12px 16px}
.options legend{font-size:13px;color:var(--ink)}
.fgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:12px;align-items:end}

/* carte : véhicules à l'arrêt en bleu FALCON (plus de bleu-vert) */
.dot.arret,.vm.arret,.maplegend i.arret{background:var(--brand)}
.dot.signal,.vm.signal,.maplegend i.signal{background:#d4922a}

@media (max-width:900px){
.app{grid-template-columns:minmax(0,1fr);background:none}
.side{border-right:0;border-bottom:1px solid var(--line);padding:12px 12px 8px}
.side .logo{margin:-12px -12px 10px;height:52px;padding:0 16px}
.topbar{height:52px;padding:0 12px;background:transparent;border:0}
.topbar .logout .btn{height:28px}
.org{border-bottom:0;padding:4px 6px 6px}
.side nav a.on,.side nav a.on:hover{box-shadow:inset 0 -2px 0 var(--brand)}
.content{padding:16px 16px 48px}
}

"""


def initials(name: str) -> str:
    parts = [p for p in (name or "").replace("·", " ").split() if p[:1].isalpha()]
    return "".join(p[0] for p in parts[:2]).upper() or "?"



# Thème clair uniquement (même si le système est en mode sombre), pour l'espace client et l'administration.
_DARK_START = CSS.index("@media (prefers-color-scheme:dark){:root{")
_DARK_END = CSS.index("color-scheme:dark}}", _DARK_START) + len("color-scheme:dark}}")
# Affectations (chronologie par véhicule) et utilisation (taux en barre).
PLANNING_CSS = """
.gantt{display:grid;gap:6px;padding:4px 0 2px}
.gantt .row{display:grid;grid-template-columns:minmax(120px,190px) 1fr;gap:12px;align-items:center}
.gantt .row>b{font-size:12.5px;font-weight:600;color:var(--ink);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.gantt .lane{position:relative;height:26px;background:var(--surface-2);border:1px solid var(--line);border-radius:4px;overflow:hidden}
.gantt .lane .seg{position:absolute;top:2px;bottom:2px;border-radius:3px;font-size:11.5px;font-weight:500;line-height:20px;
 padding:0 6px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#fff;text-decoration:none;min-width:3px}
.gantt .lane .seg:hover{filter:brightness(1.08);text-decoration:none}
.gantt .lane .seg.garage{background:repeating-linear-gradient(135deg,#fdf1f0 0 6px,#f6d9d5 6px 12px);color:var(--critical);border:1px solid #f3d3cf}
.gantt .lane .seg.badge{top:auto;bottom:1px;height:4px;padding:0;border-radius:2px;background:#0b2545;opacity:.85;z-index:2}
.badge-key{display:inline-block;width:18px;height:4px;border-radius:2px;background:#0b2545;vertical-align:middle;margin-right:4px}
.gantt .lane .future{position:absolute;top:0;bottom:0;right:0;background:repeating-linear-gradient(135deg,transparent 0 5px,#e9edf2 5px 6px)}
.gantt .scale{display:grid;grid-template-columns:minmax(120px,190px) 1fr;gap:12px;font-size:11px;color:var(--muted)}
.gantt .scale div{display:flex;justify-content:space-between}
.c0{background:#1d4f91}.c1{background:#d4922a}.c2{background:#4a7fc1}.c3{background:#123c6e}.c4{background:#a86d12}.c5{background:#6b8db5}
.rate{display:flex;align-items:center;gap:8px;min-width:150px}.rate .meter{flex:1;height:8px}.rate b{font-variant-numeric:tabular-nums;min-width:40px;text-align:right}
.muted{color:var(--muted)}
.btn.danger{color:var(--critical);border-color:color-mix(in srgb,var(--critical) 35%,transparent)}
details.confirm{display:inline-flex;gap:6px;align-items:center}details.confirm>summary{list-style:none;cursor:pointer}
details.confirm>summary::-webkit-details-marker{display:none}details.confirm[open]>summary{display:none}
#chauffeurs td input.name,#equipe td input.name{min-width:180px}
.tablewrap.long{max-height:62vh;overflow:auto}.tablewrap.long thead th{position:sticky;top:0;z-index:1}
details.folded{margin-top:12px}details.folded>summary{cursor:pointer;color:var(--muted);font-size:13px;padding:6px 0}
form.search{margin-bottom:10px}form.search label{flex:0 1 380px}
#chauffeurs td,#equipe td{padding-top:6px;padding-bottom:6px}
#chauffeurs td form.btns,#equipe td form.btns{flex-wrap:nowrap;justify-content:flex-end}
#chauffeurs td .btn,#equipe td .btn{padding:5px 10px;font-size:13px;white-space:nowrap}
.monthbars{display:grid;grid-template-columns:repeat(12,1fr);gap:10px;padding:8px 0 0}
.monthbars .mb i{display:flex;align-items:flex-end;justify-content:center;width:100%;height:96px}
.monthbars .mb{display:flex;flex-direction:column;justify-content:flex-end;align-items:center;gap:4px;min-width:0}
.monthbars .mb span{display:block;width:min(36px,80%);background:#1d4f91;border-radius:3px 3px 0 0;min-height:1px}
.monthbars .mb b{font-size:12px;font-weight:600;color:var(--ink)}.monthbars .mb small{font-size:11px;color:var(--muted)}
section.panel>form.filters{margin-top:14px}
@media (max-width:600px){.gantt .row,.gantt .scale{grid-template-columns:92px 1fr;gap:8px}.gantt .row>b{font-size:11.5px}}
@media (min-width:900px){.kpis:has(>.kpi:nth-child(8):last-child){grid-template-columns:repeat(4,1fr)}
.kpis:has(>.kpi:nth-child(9):last-child),.kpis:has(>.kpi:nth-child(6):last-child){grid-template-columns:repeat(3,1fr)}}
/* relecture : graphiques lisibles, reçus à vérifier, alertes sur téléphone */
.chartbox.narrow{max-width:none}
td .btns.review{max-width:240px}
td .btns.review form.validate{flex-wrap:nowrap;width:auto;flex:1 1 100%;justify-content:flex-end}
td .btns.review form.validate select{flex:0 1 150px;max-width:150px;min-width:0}
.pagehead .asof{font-size:12.5px;color:var(--muted);background:var(--surface);border:1px solid var(--line);border-radius:8px;padding:7px 12px;white-space:nowrap}
@media (max-width:700px){.queue li{grid-template-columns:auto minmax(0,1fr);gap:6px 10px;align-items:start}
.queue li .btns{grid-column:1/-1;justify-content:flex-start;flex-wrap:wrap}.queue .txt small{white-space:normal}}
"""
LIGHT_CSS = CSS[:_DARK_START] + CSS[_DARK_END:] + "thead th{background:#f0f5f7}" + PLANNING_CSS
