/* Carte en direct de l'espace client Falcon Fleet : place les véhicules sur le fond de carte et relit
   leurs positions périodiquement. Aucune donnée n'est insérée comme HTML (textContent uniquement). */
(function () {
  "use strict";
  var box = document.getElementById("carte");
  if (!box || !window.L) { return; }
  var map = L.map(box, { zoomControl: true, attributionControl: true }).setView([5.345, -4.024], 11);
  var plan = L.tileLayer(box.dataset.tiles, { maxZoom: 19, attribution: box.dataset.attribution, referrerPolicy: "strict-origin-when-cross-origin" }).addTo(map);
  if (box.dataset.satellite) {
    var sat = L.tileLayer(box.dataset.satellite, { maxZoom: 19, attribution: box.dataset.satelliteAttribution, referrerPolicy: "strict-origin-when-cross-origin" });
    var satellite = box.dataset.satelliteLabels
      ? L.layerGroup([sat, L.tileLayer(box.dataset.satelliteLabels, { maxZoom: 19, referrerPolicy: "strict-origin-when-cross-origin" })]) : sat;
    var Switch = L.Control.extend({
      options: { position: "topright" },
      onAdd: function () {
        var seg = L.DomUtil.create("div", "seg mapseg");
        [["Plan", plan], ["Satellite", satellite]].forEach(function (pair, i) {
          var btn = L.DomUtil.create("button", i === 0 ? "on" : "", seg);
          btn.type = "button"; btn.textContent = pair[0];
          L.DomEvent.on(btn, "click", function (e) {
            L.DomEvent.stop(e);
            map.removeLayer(pair[1] === plan ? satellite : plan);
            pair[1].addTo(map);
            Array.prototype.forEach.call(seg.children, function (c) { c.className = c === btn ? "on" : ""; });
          });
        });
        L.DomEvent.disableClickPropagation(seg);
        return seg;
      }
    });
    new Switch().addTo(map);
  }
  // Plein écran : la carte et sa légende occupent tout l'écran (API Fullscreen) ; sur les téléphones
  // qui ne l'offrent pas (iPhone), la section passe en position fixe sur toute la fenêtre. Échap quitte.
  var section = box.closest(".mapbox") || box;
  var Full = L.Control.extend({
    options: { position: "topright" },
    onAdd: function () {
      var seg = L.DomUtil.create("div", "seg mapseg mapfull");
      var btn = L.DomUtil.create("button", "", seg);
      btn.type = "button";
      var native = !!(section.requestFullscreen && document.exitFullscreen && document.fullscreenEnabled !== false);
      function isFull() { return native ? document.fullscreenElement === section : section.classList.contains("full"); }
      function render() {
        var on = isFull();
        btn.innerHTML = on
          ? '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5"/></svg>'
          : '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/></svg>';
        btn.appendChild(document.createTextNode(on ? "Quitter" : "Plein écran"));
        btn.setAttribute("aria-pressed", on ? "true" : "false");
        btn.title = on ? "Quitter le plein écran (Échap)" : "Afficher la carte en plein écran";
        setTimeout(function () { map.invalidateSize(); }, 60);
      }
      function setPseudo(on) {
        section.classList.toggle("full", on);
        document.documentElement.classList.toggle("map-full", on);
        render();
      }
      L.DomEvent.on(btn, "click", function (e) {
        L.DomEvent.stop(e);
        if (native) {
          if (isFull()) { document.exitFullscreen(); }
          else { section.requestFullscreen().catch(function () { native = false; setPseudo(true); }); }
        } else {
          setPseudo(!isFull());
        }
      });
      document.addEventListener("fullscreenchange", render);
      document.addEventListener("keydown", function (e) {
        if (e.key === "Escape" && !native && isFull()) { setPseudo(false); }
      });
      render();
      L.DomEvent.disableClickPropagation(seg);
      return seg;
    }
  });
  new Full().addTo(map);

  var markers = {};
  var fitted = false;

  // Icône du véhicule : flèche tournée selon son cap (0° = nord) quand il roule, « P » à l'arrêt,
  // « ! » sans signal. Seuls des nombres et des constantes entrent dans le HTML de l'icône.
  function icon(v) {
    var html;
    if (v.state === "route") {
      var deg = (parseInt(v.course, 10) || 0) % 360;
      html = '<span class="vm route" style="transform:rotate(' + deg + 'deg)"><svg viewBox="0 0 24 24" aria-hidden="true">' +
             '<path d="M12 2.5l7.5 18-7.5-4.2-7.5 4.2z"/></svg></span>';
    } else if (v.state === "arret") {
      html = '<span class="vm arret">P</span>';
    } else {
      html = '<span class="vm signal">!</span>';
    }
    return L.divIcon({ className: "vmark", html: html, iconSize: [32, 32], iconAnchor: [16, 16] });
  }

  function heading(c) {
    var names = ["nord", "nord-est", "est", "sud-est", "sud", "sud-ouest", "ouest", "nord-ouest"];
    return names[Math.round(((parseInt(c, 10) || 0) % 360) / 45) % 8];
  }

  function popup(v) {
    var el = document.createElement("div");
    el.className = "mpop";
    var b = document.createElement("b"); b.textContent = v.label; el.appendChild(b);
    [v.driver || "sans chauffeur attribué", v.state_text, v.state === "route" ? "Cap : " + heading(v.course) : "",
     v.km ? "Kilométrage : " + v.km : "", v.fuel ? "Carburant : " + v.fuel : "",
     v.at ? "Position du " + v.at : ""].forEach(function (t) {
      if (!t) { return; }
      var s = document.createElement("span"); s.textContent = t; el.appendChild(s);
    });
    return el;
  }

  function draw(data) {
    var seen = {};
    var points = [];
    (data.vehicles || []).forEach(function (v) {
      if (v.lat === null || v.lon === null) { return; }
      seen[v.id] = true;
      var ll = [v.lat, v.lon];
      points.push(ll);
      var m = markers[v.id];
      if (!m) {
        m = L.marker(ll, { icon: icon(v), keyboard: false, riseOnHover: true }).addTo(map);
        m.bindTooltip(v.label, { direction: "top", offset: [0, -16] });
        markers[v.id] = m;
      } else {
        m.setLatLng(ll); m.setIcon(icon(v)); m.setTooltipContent(v.label);
      }
      m.setZIndexOffset(v.state === "route" ? 1000 : 0);
      m.bindPopup(popup(v));
    });
    Object.keys(markers).forEach(function (id) {
      if (!seen[id]) { map.removeLayer(markers[id]); delete markers[id]; }
    });
    if (!fitted && points.length) {
      if (points.length === 1) { map.setView(points[0], 14); } else { map.fitBounds(points, { padding: [40, 40], maxZoom: 15 }); }
      fitted = true;
    }
    var counts = data.counts || {};
    ["route", "arret", "signal"].forEach(function (k) {
      var el = document.getElementById("n-" + k);
      if (el && counts[k] !== undefined) { el.textContent = counts[k]; }
    });
    var stamp = document.getElementById("carte-stamp");
    if (stamp && data.fetched) { stamp.textContent = "Positions de " + data.fetched; }
    var list = document.getElementById("carte-list");
    if (list) {
      (data.vehicles || []).forEach(function (v) {
        var li = list.querySelector('li[data-id="' + v.id + '"]');
        if (!li) { return; }
        li.querySelector(".dot").className = "dot " + v.state;
        var chip = li.querySelector(".vstate .chip");
        chip.className = "chip " + v.chip; chip.textContent = v.state_text;
        li.querySelector(".vstate small").textContent = v.when || "aucune position";
        var meta = li.querySelector(".vmeta");
        if (meta) { meta.textContent = v.meta || ""; }
      });
    }
  }

  if (document.getElementById("carte-list")) {
    document.getElementById("carte-list").addEventListener("click", function (e) {
      var li = e.target.closest("li[data-id]");
      var m = li && markers[li.dataset.id];
      if (m) { map.setView(m.getLatLng(), Math.max(map.getZoom(), 14)); m.openPopup(); }
    });
  }

  function load() {
    fetch(box.dataset.feed, { credentials: "same-origin", cache: "no-store" })
      .then(function (r) { if (!r.ok) { throw new Error(r.status); } return r.json(); })
      .then(draw)
      .catch(function () { /* nouvelle tentative au prochain cycle */ });
  }
  load();
  setInterval(load, (parseInt(box.dataset.refresh, 10) || 30) * 1000);
}());
