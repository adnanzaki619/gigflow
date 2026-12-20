// Small helpers. The pages work without them.
(function () {
  "use strict";

  // The approve button says what it will do: "Approve 2 changes", "Approve 1 of 2 changes", "Approve without changes".
  var approve = document.getElementById("approve-button");
  function boxes() { return document.querySelectorAll('input[name="change"]'); }
  function label() {
    if (!approve) return;
    var total = parseInt(approve.getAttribute("data-total"), 10) || 0;
    var n = 0;
    boxes().forEach(function (b) { if (b.checked) n += 1; });
    var text;
    if (n === 0) text = "Approve without changes";
    else if (n === total) text = n === 1 ? "Approve 1 change" : "Approve " + n + " changes";
    else text = "Approve " + n + " of " + total + " changes";
    approve.textContent = text;
  }
  document.querySelectorAll("[data-check]").forEach(function (button) {
    button.addEventListener("click", function () {
      var on = button.getAttribute("data-check") === "all";
      boxes().forEach(function (b) { b.checked = on; });
      label();
    });
  });
  boxes().forEach(function (b) { b.addEventListener("change", label); });
  label();

  // "Copy command": shown only where the clipboard can be written (a secure page or this computer).
  if (navigator.clipboard && window.isSecureContext) {
    document.querySelectorAll("[data-copy]").forEach(function (button) {
      button.hidden = false;
      button.addEventListener("click", function () {
        navigator.clipboard.writeText(button.getAttribute("data-copy")).then(function () {
          button.textContent = "Copied";
          setTimeout(function () { button.textContent = "Copy command"; }, 1600);
        });
      });
    });
  }

  // Answers typed but not saved: each answer is its own form, so its text would be lost on approve or on leaving.
  function unsaved() {
    var out = [];
    document.querySelectorAll("[data-editor]").forEach(function (box) {
      if (box.value !== box.defaultValue) out.push(box.getAttribute("data-editor"));
    });
    return out;
  }
  var leaving = false;
  window.addEventListener("beforeunload", function (event) {
    if (!leaving && unsaved().length) {
      event.preventDefault();
      event.returnValue = "";
    }
  });

  // Ask before a form that says so; show that a slow action is running and stop double taps.
  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      var questions = [];
      var own = form.querySelector("[data-editor]");
      var lost = unsaved().filter(function (n) { return !own || own.getAttribute("data-editor") !== n; });
      if (lost.length) {
        questions.push((lost.length === 1 ? "Answer " + lost[0] + " has" : "Answers " + lost.join(", ") + " have") +
          " changes that are not saved and will be lost.");
      }
      var question = form.getAttribute("data-confirm");
      if (question) questions.push(question);
      if (questions.length && !window.confirm(questions.join("\n\n") + (question ? "" : " Go on?"))) {
        event.preventDefault();
        return;
      }
      leaving = true;
      var busy = form.getAttribute("data-busy");
      var id = form.getAttribute("id");
      setTimeout(function () {  // after the browser has read the clicked button
        var all = id ? document.querySelectorAll('button[form="' + id + '"]') : form.querySelectorAll("button");
        all.forEach(function (b) { b.disabled = true; });
        if (busy) {  // inside the bottom bar, where the eye is after the tap
          var note = document.createElement("div");
          note.setAttribute("role", "status");
          note.textContent = busy;
          var bar = document.querySelector(".bar");
          if (bar) {
            note.className = "bar-busy";
            bar.insertAdjacentElement("afterbegin", note);
          } else {
            note.className = "flash info";
            form.insertAdjacentElement("beforebegin", note);
          }
        }
      }, 0);
    });
  });
})();
