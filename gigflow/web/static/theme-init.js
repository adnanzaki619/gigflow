// Runs before the page is drawn (loaded without defer): a theme chosen with the switch wins over the system's.
// Nothing stored means "System". Kept tiny on purpose; the switch itself is wired in app.js.
(function () {
  "use strict";
  var colours = { light: "#f9f9f9", dark: "#111111" };
  var theme = null;
  try { theme = window.localStorage.getItem("theme"); } catch (e) { theme = null; }
  if (theme !== "light" && theme !== "dark") return;
  document.documentElement.setAttribute("data-theme", theme);
  document.querySelectorAll('meta[name="theme-color"]').forEach(function (meta) {
    meta.setAttribute("content", colours[theme]);
  });
})();
