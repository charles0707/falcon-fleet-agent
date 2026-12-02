/* Carte en direct de l'espace client Falcon Fleet : place les véhicules sur le fond de carte et relit
   leurs positions périodiquement. Aucune donnée n'est insérée comme HTML (textContent uniquement). */
(function () {
  "use strict";
  var box = document.getElementById("carte");
  if (!box || !window.L) { return; }
  var COLORS = { route: "#1f6fcf", arret: "#05728f", signal: "#dc6803", aucune: "#98a2b3" };
  var map = L.map(box, { zoomControl: true, attributionControl: true }).setView([5.345, -4.024], 11);
  var plan = L.tileLayer(box.dataset.tiles, { maxZoom: 19, attribution: box.dataset.attribution }).addTo(map);
  if (box.dataset.satellite) {
    var sat = L.tileLayer(box.dataset.satellite, { maxZoom: 19, attribution: box.dataset.satelliteAttribution });
    var satellite = box.dataset.satelliteLabels
      ? L.layerGroup([sat, L.tileLayer(box.dataset.satelliteLabels, { maxZoom: 19 })]) : sat;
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
  var markers = {};
  var fitted = false;

  function popup(v) {
    var el = document.createElement("div");
    el.className = "mpop";
    var b = document.createElement("b"); b.textContent = v.label; el.appendChild(b);
    [v.driver || "sans chauffeur attribué", v.state_text, v.at ? "Position du " + v.at : ""].forEach(function (t) {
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
      var style = { radius: v.state === "route" ? 9 : 8, color: "#fff", weight: 2, fillColor: COLORS[v.state] || COLORS.aucune, fillOpacity: 1 };
      var m = markers[v.id];
      if (!m) {
        m = L.circleMarker(ll, style).addTo(map);
        m.bindTooltip(v.label, { direction: "top", offset: [0, -8] });
        markers[v.id] = m;
      } else {
        m.setLatLng(ll); m.setStyle(style); m.setTooltipContent(v.label);
      }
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
