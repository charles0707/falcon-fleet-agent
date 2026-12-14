/* Page « Stations carburant » de l'espace client Falcon Fleet : place les pleins localisés sur la carte.
   Les points viennent de l'attribut data-points ; aucun texte n'est inséré comme HTML (textContent). */
(function () {
  "use strict";
  var box = document.getElementById("stations-map");
  if (!box || !window.L) { return; }
  var pts = [];
  try { pts = JSON.parse(box.dataset.points || "[]"); } catch (e) { pts = []; }
  var map = L.map(box, { zoomControl: true, attributionControl: true }).setView([5.345, -4.024], 11);
  var opts = { maxZoom: 19, referrerPolicy: "strict-origin-when-cross-origin" };
  var plan = L.tileLayer(box.dataset.tiles, Object.assign({ attribution: box.dataset.attribution }, opts)).addTo(map);
  if (box.dataset.satellite) {
    var sat = L.tileLayer(box.dataset.satellite, Object.assign({ attribution: box.dataset.satelliteAttribution }, opts));
    var satellite = box.dataset.satelliteLabels ? L.layerGroup([sat, L.tileLayer(box.dataset.satelliteLabels, opts)]) : sat;
    L.control.layers({ "Plan": plan, "Satellite": satellite }, null, { position: "topright" }).addTo(map);
  }
  function popup(p) {
    var el = document.createElement("div"); el.className = "vpop";
    var b = document.createElement("b"); b.textContent = p.name; el.appendChild(b);
    [p.place, p.vehicle + " · " + p.day, (p.liters ? String(p.liters).replace(".", ",") + " L" : ""),
     p.off ? "Hors réseau" : "", p.approx ? "Position approximative (reçu sans heure)" : ""].forEach(function (t) {
      if (t) { var s = document.createElement("span"); s.textContent = t; el.appendChild(s); }
    });
    return el;
  }
  var bounds = [];
  pts.forEach(function (p) {
    var ll = [p.lat, p.lon];
    bounds.push(ll);
    L.circleMarker(ll, { radius: 8, weight: 2, color: "#fff", fillOpacity: 0.95,
                         fillColor: p.off ? "#c0392b" : "#1d4f91", dashArray: p.approx ? "3 3" : null })
      .addTo(map).bindPopup(popup(p));
  });
  if (bounds.length === 1) { map.setView(bounds[0], 15); }
  else if (bounds.length > 1) { map.fitBounds(bounds, { padding: [30, 30], maxZoom: 15 }); }
})();
