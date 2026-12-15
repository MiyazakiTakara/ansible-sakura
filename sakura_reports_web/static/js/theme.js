/* Sakura Reports: apply the saved theme before the page paints.
   "light" or "dark" is the person's choice, kept in this browser only.
   No saved choice: the system setting applies through CSS (tokens.css). */
(function () {
  document.documentElement.classList.add("js");
  try {
    var t = window.localStorage.getItem("sakura-theme");
    if (t === "light" || t === "dark") document.documentElement.setAttribute("data-theme", t);
  } catch (e) { /* storage blocked: the system theme applies */ }
})();
