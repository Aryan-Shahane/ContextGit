(function () {
  "use strict";
  var data = JSON.parse(document.getElementById("graph-data").textContent);
  var NS = "http://www.w3.org/2000/svg", svg = document.getElementById("g"), panel = document.getElementById("panel");
  var COLORS = {claude: "#b45309", codex: "#1d4ed8", gemini: "#7c3aed", human: "#0f766e"};
  var view = {x: 0, y: 0, k: 1}, root = document.createElementNS(NS, "g"); svg.appendChild(root);
  var byId = {}; data.nodes.forEach(function (n) { byId[n.id] = n; });
  function el(name, attrs, parent) {
    var e = document.createElementNS(NS, name);
    for (var k in attrs) e.setAttribute(k, attrs[k]);
    (parent || root).appendChild(e); return e;
  }
  function apply() { root.setAttribute("transform", "translate(" + view.x + "," + view.y + ") scale(" + view.k + ")"); }
  function render() {
    while (root.firstChild) root.removeChild(root.firstChild);
    var showH = document.getElementById("f-handoff").checked, showM = document.getElementById("f-mr").checked;
    var vis = function (n) { return !(n.type === "handoff" && !showH) && !(n.type === "mr" && !showM); };
    data.lanes.forEach(function (l) {
      el("line", {x1: -20, x2: 4000, y1: l.y, y2: l.y, stroke: "#e7e5e4", "stroke-width": 1});
      el("text", {x: 4, y: l.y + 28, "class": "gl"}).textContent = l.name;
    });
    data.edges.forEach(function (e) {
      var a = byId[e.from], b = byId[e.to];
      if (!a || !b || !vis(a) || !vis(b)) return;
      var dash = e.kind === "merge" ? "5 3" : e.kind === "handoff" || e.kind === "request" ? "2 3" : e.kind === "mr" ? "6 3" : "";
      var col = e.kind === "merge" ? "#92400e" : e.kind === "request" ? "#7c3aed" : "#78716c";
      el("line", {x1: a.x, y1: a.y, x2: b.x, y2: b.y, stroke: col, "stroke-width": 2, "stroke-dasharray": dash});
    });
    data.nodes.forEach(function (n) {
      if (!vis(n)) return;
      var g = el("g", {"class": "gn", tabindex: 0, role: "button", "aria-label": n.type + " " + n.label + " " + n.status});
      var fill = COLORS[n.agent] || (n.type === "commit" ? "#1c1917" : "#57534e");
      var common = {fill: fill, stroke: "#fff", "stroke-width": 2, "class": "shape " + n.status};
      var s;
      if (n.type === "handoff") s = el("polygon", Object.assign({points: [n.x, n.y - 12, n.x + 12, n.y, n.x, n.y + 12, n.x - 12, n.y].join(" ")}, common), g);
      else if (n.type === "mr") s = el("rect", Object.assign({x: n.x - 10, y: n.y - 10, width: 20, height: 20}, common), g);
      else if (n.type === "branch") s = el("rect", Object.assign({x: n.x - 4 * n.label.length / 2 - 6, y: n.y - 9, width: 4 * n.label.length + 12, height: 18, rx: 4, fill: "#fff", stroke: "#0f766e", "stroke-width": 1.5, "class": "shape"}), g);
      else s = el("circle", Object.assign({cx: n.x, cy: n.y, r: n.status === "merge" ? 9 : 7}, common), g);
      var t = el("text", {x: n.x, y: n.type === "commit" ? n.y + 22 : n.y + 4, "text-anchor": "middle", "class": "gl"}, g);
      t.textContent = n.label;
      var open = function () { select(n); };
      g.addEventListener("click", open);
      g.addEventListener("keydown", function (ev) { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); open(); } });
    });
    apply();
  }
  function select(n) {
    panel.textContent = "";
    var h = document.createElement("strong"); h.textContent = n.label; panel.appendChild(h);
    [["Type", n.type], ["Status", n.status], ["Agent", n.agent || "—"], ["Detail", n.title]].forEach(function (r) {
      var p = document.createElement("p"); p.textContent = r[0] + ": " + r[1]; panel.appendChild(p);
    });
    var a = document.createElement("a"); a.className = "btn"; a.textContent = "Open"; a.href = n.url; panel.appendChild(a);
  }
  function zoom(f) { view.k = Math.min(3, Math.max(0.3, view.k * f)); apply(); }
  function fit() {
    var xs = data.nodes.map(function (n) { return n.x; }), ys = data.nodes.map(function (n) { return n.y; });
    if (!xs.length) return;
    var w = svg.clientWidth || 800, hgt = svg.clientHeight || 500, maxX = Math.max.apply(null, xs) + 80, maxY = Math.max.apply(null, ys) + 60;
    view.k = Math.min(1.2, w / maxX, hgt / maxY); view.x = 10; view.y = 10; apply();
  }
  var drag = null;
  svg.addEventListener("pointerdown", function (e) { if (e.target === svg || e.target.tagName === "line") { drag = {x: e.clientX - view.x, y: e.clientY - view.y}; svg.setPointerCapture(e.pointerId); } });
  svg.addEventListener("pointermove", function (e) { if (drag) { view.x = e.clientX - drag.x; view.y = e.clientY - drag.y; apply(); } });
  svg.addEventListener("pointerup", function () { drag = null; });
  svg.addEventListener("wheel", function (e) { e.preventDefault(); zoom(e.deltaY < 0 ? 1.1 : 0.9); }, {passive: false});
  svg.addEventListener("keydown", function (e) {
    var step = 40, m = {ArrowLeft: [step, 0], ArrowRight: [-step, 0], ArrowUp: [0, step], ArrowDown: [0, -step]}[e.key];
    if (m) { e.preventDefault(); view.x += m[0]; view.y += m[1]; apply(); }
    else if (e.key === "+" || e.key === "=") zoom(1.2); else if (e.key === "-") zoom(0.8);
  });
  document.getElementById("z-in").onclick = function () { zoom(1.2); };
  document.getElementById("z-out").onclick = function () { zoom(0.8); };
  document.getElementById("z-fit").onclick = fit;
  document.getElementById("f-handoff").onchange = render;
  document.getElementById("f-mr").onchange = render;
  render(); fit();
})();
