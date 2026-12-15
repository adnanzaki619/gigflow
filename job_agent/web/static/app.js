// Small helpers. The pages work without them.
(function () {
  "use strict";

  // Tick all / untick all, and the count on the "Approve ticked" button.
  var selected = document.getElementById("approve-selected");
  function boxes() { return document.querySelectorAll('input[name="change"]'); }
  function count() {
    if (!selected) return;
    var n = 0;
    boxes().forEach(function (b) { if (b.checked) n += 1; });
    selected.textContent = "Approve ticked (" + n + ")";
    selected.disabled = n === 0;
  }
  document.querySelectorAll("[data-check]").forEach(function (button) {
    button.addEventListener("click", function () {
      var on = button.getAttribute("data-check") === "all";
      boxes().forEach(function (b) { b.checked = on; });
      count();
    });
  });
  boxes().forEach(function (b) { b.addEventListener("change", count); });
  count();

  // Ask before a form that says so; show that a slow action is running and stop double taps.
  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      var question = form.getAttribute("data-confirm");
      if (question && !window.confirm(question)) {
        event.preventDefault();
        return;
      }
      var busy = form.getAttribute("data-busy");
      var id = form.getAttribute("id");
      setTimeout(function () {  // after the browser has read the clicked button
        var all = id ? document.querySelectorAll('button[form="' + id + '"]') : form.querySelectorAll("button");
        all.forEach(function (b) { b.disabled = true; });
        if (busy) {
          var note = document.createElement("div");
          note.className = "flash info";
          note.setAttribute("role", "status");
          note.textContent = busy;
          var bar = document.querySelector(".bar");
          (bar || form).insertAdjacentElement("beforebegin", note);
        }
      }, 0);
    });
  });
})();
