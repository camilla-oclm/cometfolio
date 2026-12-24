// Sets the theme on <html> before anything paints, so there is no flash of the
// wrong one. Same logic as src/theme.ts (keep the two in step): the stored
// choice (system, light, dark), else the system setting. A file of its own:
// the app's content policy runs no inline script.
(function () {
  var d = document.documentElement, c = "system";
  try {
    var v = localStorage.getItem("portfolio-theme");
    if (v === "light" || v === "dark") c = v;
  } catch (e) {}
  var t = c;
  if (c === "system") {
    try { t = matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark"; }
    catch (e) { t = "dark"; }
  }
  d.setAttribute("data-theme", t);
  d.style.colorScheme = t;
  var m = document.querySelector('meta[name="theme-color"]');
  if (m) m.setAttribute("content", t === "light" ? "#ffffff" : "#131313");
})();
