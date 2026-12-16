/* Sakura Reports: small enhancements. Every feature also works without this file:
   the theme follows the system, filters apply with the "Search" button,
   and each report row has a real link. On a report page every section and
   table is in the HTML; this file only opens the folded section a link points into. */
(function () {
  "use strict";
  var KEY = "sakura-theme";
  var ORDER = ["auto", "light", "dark"];
  var NAMES = { auto: "follows the system", light: "light", dark: "dark" };

  function saved() {
    try { var t = window.localStorage.getItem(KEY); return t === "light" || t === "dark" ? t : "auto"; }
    catch (e) { return "auto"; }
  }

  function apply(theme) {
    var root = document.documentElement;
    if (theme === "auto") root.removeAttribute("data-theme"); else root.setAttribute("data-theme", theme);
    try { if (theme === "auto") window.localStorage.removeItem(KEY); else window.localStorage.setItem(KEY, theme); }
    catch (e) { /* the choice lasts for this page only */ }
  }

  function showToggle(button, theme) {
    var next = ORDER[(ORDER.indexOf(theme) + 1) % ORDER.length];
    var label = "Theme: " + NAMES[theme] + ". Switch to " + (next === "auto" ? "the system theme" : next);
    button.setAttribute("aria-label", label);
    button.setAttribute("title", label);
    Array.prototype.forEach.call(button.querySelectorAll("[data-theme-icon]"), function (icon) {
      icon.hidden = icon.getAttribute("data-theme-icon") !== theme;
    });
  }

  function setupTheme() {
    var button = document.querySelector("[data-theme-toggle]");
    if (!button) return;
    var theme = saved();
    showToggle(button, theme);
    button.hidden = false;
    button.addEventListener("click", function () {
      theme = ORDER[(ORDER.indexOf(theme) + 1) % ORDER.length];
      apply(theme);
      showToggle(button, theme);
    });
  }

  function setupFilters() {
    var form = document.querySelector("[data-filters-form]");
    if (!form) return;
    // Lists change at once when a select changes; the search field still applies with Enter or the button.
    Array.prototype.forEach.call(document.querySelectorAll("select[form='filters'], #filters select"), function (select) {
      select.addEventListener("change", function () {
        if (form.requestSubmit) form.requestSubmit(); else form.submit();
      });
    });
    form.addEventListener("submit", function () {
      // Leave defaults out of the address so links stay short and shareable.
      Array.prototype.forEach.call(document.querySelectorAll("#filters [name], [form='filters'][name]"), function (field) {
        if (field.value === "" || (field.name === "order" && field.value === "newest")) field.disabled = true;
      });
    });
    window.addEventListener("pageshow", function () {
      // Back/forward cache: fields disabled by the last submit come back usable.
      Array.prototype.forEach.call(document.querySelectorAll("#filters [name], [form='filters'][name]"), function (field) {
        field.disabled = false;
      });
    });
    var details = document.querySelector("[data-filters]");
    if (details && window.matchMedia && window.matchMedia("(max-width: 720px)").matches
        && !details.hasAttribute("data-active")) {
      details.open = false;  // phones: the list first; filters one tap away
    }
  }

  function setupRows() {
    // A click anywhere on a report row opens the report, like its title link.
    // Selecting text or using a modifier key keeps the browser's own behaviour.
    var table = document.querySelector("table.reports");
    if (!table) return;
    table.addEventListener("click", function (event) {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      if (event.target.closest("a, button, input, select, label")) return;
      if (window.getSelection && String(window.getSelection())) return;
      var row = event.target.closest("tr[data-href]");
      var link = row && row.querySelector(".r-title a");
      if (link) link.click();
    });
  }

  function revealTarget() {
    // Report links point into folded sections (a finding to its measurement, a matrix
    // cell to its check). Open every closed disclosure around the target, then scroll.
    // Browsers that already expand <details> on fragment navigation do the same.
    var id = decodeURIComponent(window.location.hash.slice(1));
    var target = id && document.getElementById(id);
    if (!target) return;
    var opened = false;
    for (var node = target; node; node = node.parentElement) {
      if (node.tagName === "DETAILS" && !node.open) { node.open = true; opened = true; }
    }
    if (opened) target.scrollIntoView();
  }

  document.addEventListener("DOMContentLoaded", function () {
    setupTheme();
    setupFilters();
    setupRows();
    revealTarget();
    window.addEventListener("hashchange", revealTarget);
  });
})();
