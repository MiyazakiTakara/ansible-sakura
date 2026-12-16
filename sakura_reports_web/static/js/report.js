/* Sakura Reports: report page tools (issue #41, stage 9).
 *
 * The page is complete without this file: every finding, check and chart
 * group is a <details> element, and the full report ID is printed. The tools
 * below are rendered hidden and shown only here, so no control is ever dead:
 * Copy ID, the findings filter, Expand all / Collapse all, and a full printout.
 */
(function () {
  "use strict";

  function each(list, fn) { Array.prototype.forEach.call(list, fn); }
  function plural(n, one, many) { return n + " " + (n === 1 ? one : many || one + "s"); }

  /* One polite live region for short confirmations. */
  var status = null;
  function announce(text) {
    if (!status) {
      status = document.createElement("p");
      status.className = "visually-hidden";
      status.setAttribute("role", "status");
      document.body.appendChild(status);
    }
    status.textContent = "";
    window.setTimeout(function () { status.textContent = text; }, 30);
  }

  function setupCopy() {
    each(document.querySelectorAll("button[data-copy]"), function (button) {
      var source = document.getElementById(button.getAttribute("data-copy"));
      if (!source) return;
      var label = button.textContent;
      button.hidden = false;
      button.addEventListener("click", function () {
        var text = source.textContent.trim();
        function done(ok) {
          button.textContent = ok ? "Copied" : "Copy failed";
          announce(ok ? "Full report ID copied." : "Copy failed. Select the report ID to copy it by hand.");
          window.setTimeout(function () { button.textContent = label; }, 2000);
          if (!ok) {  // leave the ID selected, so a keyboard copy works
            var range = document.createRange();
            range.selectNodeContents(source);
            var sel = window.getSelection();
            sel.removeAllRanges();
            sel.addRange(range);
          }
        }
        if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(function () { done(true); }, function () { done(false); });
        else done(false);
      });
    });
  }

  function setupExpand() {
    each(document.querySelectorAll("[data-expand-group]"), function (group) {
      group.hidden = false;
      group.addEventListener("click", function (e) {
        var button = e.target.closest("button[data-expand]");
        if (!button) return;
        var open = button.getAttribute("data-open") === "1";
        var items = document.querySelectorAll(button.getAttribute("data-expand"));
        var n = 0;
        each(items, function (d) {
          if (d.hidden || d.closest("[hidden]")) return;  // filtered out: stays as it is
          if (d.open !== open) { d.open = open; n += 1; }
        });
        announce((open ? "Opened " : "Closed ") + plural(n, "section") + ".");
      });
    });
  }

  function setupFindingFilter() {
    var box = document.querySelector("[data-finding-filters]");
    if (!box) return;
    var count = document.querySelector("[data-findings-count]");
    var findings = document.querySelectorAll("#attention details.finding");
    var host = box.querySelector("[data-finding-host]");
    var total = findings.length;
    function apply() {
      var levels = {};
      each(box.querySelectorAll("input[data-sev]"), function (i) { if (i.checked) levels[i.value] = true; });
      var h = host ? host.value : "";
      var shown = 0;
      each(findings, function (d) {
        var hosts = (d.getAttribute("data-hosts") || "").split(" ");
        var ok = levels[d.getAttribute("data-level")] && (!h || hosts.indexOf(h) !== -1);
        d.hidden = !ok;
        if (ok) shown += 1;
      });
      each(document.querySelectorAll("#attention .quiet-findings"), function (head) {
        var list = head.nextElementSibling;
        var any = list && Array.prototype.some.call(list.querySelectorAll("details.finding"), function (d) { return !d.hidden; });
        head.hidden = !any;
        if (list) list.hidden = !any;
      });
      var text = shown === total ? plural(total, "finding group") + ". Open a group for its hosts and recorded values."
        : "Showing " + shown + " of " + plural(total, "finding group") + (h ? " on " + h : "") + "."
          + (shown ? "" : " No finding group matches. Select more severities or All hosts.");
      if (count) count.textContent = text;
      return text;
    }
    box.addEventListener("change", function () { announce(apply()); });
    box.hidden = false;
  }

  /* Printing gives the whole report: every closed group, check, folded host and data table opens, and
     findings or table rows hidden by a filter come back. All of it is put back as it was afterwards. */
  function setupPrint() {
    var opened = [], shown = [];
    window.addEventListener("beforeprint", function () {
      each(document.querySelectorAll("main details:not([open])"), function (d) { d.open = true; opened.push(d); });
      each(document.querySelectorAll("#attention details.finding[hidden], #attention .quiet-findings[hidden], "
        + "#attention .quiet-findings + [hidden], #summary table.data tbody tr[hidden]"), function (n) { n.hidden = false; shown.push(n); });
    });
    window.addEventListener("afterprint", function () {
      opened.forEach(function (d) { d.open = false; });
      shown.forEach(function (n) { n.hidden = true; });
      opened = [];
      shown = [];
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    setupPrint();
    setupCopy();
    setupExpand();
    setupFindingFilter();
  });
})();
