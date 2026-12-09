(function () {
  "use strict";
  // Theme toggle
  var btn = document.getElementById("theme-toggle");
  if (btn) {
    btn.addEventListener("click", function () {
      var cur = document.documentElement.getAttribute("data-theme");
      if (!cur) cur = window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
      var next = cur === "light" ? "dark" : "light";
      document.documentElement.setAttribute("data-theme", next);
      try { localStorage.setItem("theme", next); } catch (e) {}
    });
  }
  // Filter + sort for tables with class "filterable"
  document.querySelectorAll("table.filterable").forEach(function (table) {
    var body = table.tBodies[0];
    if (!body) return;
    var box = document.createElement("input");
    box.type = "search";
    box.placeholder = "Filter…";
    box.setAttribute("aria-label", "Filter de tabel");
    box.className = "table-filter";
    table.parentNode.insertBefore(box, table);
    box.addEventListener("input", function () {
      var q = box.value.toLowerCase();
      Array.prototype.forEach.call(body.rows, function (row) {
        row.hidden = q !== "" && row.textContent.toLowerCase().indexOf(q) === -1;
      });
    });
    var heads = table.tHead ? table.tHead.rows[0].cells : [];
    Array.prototype.forEach.call(heads, function (th, idx) {
      if (!th.textContent.trim()) return;
      th.tabIndex = 0;
      th.style.cursor = "pointer";
      th.setAttribute("title", "Sorteer");
      var asc = true;
      var sort = function () {
        var rows = Array.prototype.slice.call(body.rows);
        rows.sort(function (a, b) {
          var x = a.cells[idx].textContent.trim(), y = b.cells[idx].textContent.trim();
          var nx = parseFloat(x.replace(",", ".")), ny = parseFloat(y.replace(",", "."));
          var r = (!isNaN(nx) && !isNaN(ny) && /^[-\d.,]+$/.test(x) && /^[-\d.,]+$/.test(y))
            ? nx - ny : x.localeCompare(y, "nl");
          return asc ? r : -r;
        });
        asc = !asc;
        rows.forEach(function (r) { body.appendChild(r); });
      };
      th.addEventListener("click", sort);
      th.addEventListener("keydown", function (e) { if (e.key === "Enter") sort(); });
    });
  });
  // PWA service worker
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(function () {});
})();
