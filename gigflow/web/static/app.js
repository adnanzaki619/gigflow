// Small helpers. The pages work without them.
(function () {
  "use strict";

  // The theme switch: System (nothing stored), Light or Dark. theme-init.js has applied a stored choice already.
  var themeSwitch = document.querySelector("[data-theme-switch]");
  if (themeSwitch) {
    var dark = window.matchMedia("(prefers-color-scheme: dark)");
    var systemLabel = themeSwitch.querySelector("[data-system-label]");
    var colours = { light: "#f9f9f9", dark: "#111111" };
    var stored = function () {
      try { return window.localStorage.getItem("theme"); } catch (e) { return null; }
    };
    var apply = function (theme) {
      var root = document.documentElement;
      if (theme === "light" || theme === "dark") root.setAttribute("data-theme", theme);
      else root.removeAttribute("data-theme");
      document.querySelectorAll('meta[name="theme-color"]').forEach(function (meta) {
        meta.setAttribute("content", colours[theme] || meta.getAttribute("data-system"));
      });
      var value = theme === "light" || theme === "dark" ? theme : "system";
      themeSwitch.querySelectorAll("input").forEach(function (input) { input.checked = input.value === value; });
      if (systemLabel) systemLabel.textContent = "System (" + (dark.matches ? "dark" : "light") + ")";
    };
    themeSwitch.hidden = false;
    apply(stored());
    themeSwitch.addEventListener("change", function (event) {
      var value = event.target.value;
      try {
        if (value === "light" || value === "dark") window.localStorage.setItem("theme", value);
        else window.localStorage.removeItem("theme");
      } catch (e) { /* private mode: the choice lasts for this page only */ }
      apply(value);
    });
    window.addEventListener("storage", function (event) { if (event.key === "theme") apply(event.newValue); });
    if (dark.addEventListener) dark.addEventListener("change", function () { apply(stored()); });
  }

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

  // The tab that pressed "Create audio" gets the focus on Play when the page is back.
  var asked = false;
  try {
    asked = window.sessionStorage.getItem("briefing-asked") === "1";
    window.sessionStorage.removeItem("briefing-asked");
  } catch (e) { /* private mode: no focus move */ }
  document.querySelectorAll('form[action="/briefing/audio"]').forEach(function (form) {
    form.addEventListener("submit", function () {
      try { window.sessionStorage.setItem("briefing-asked", "1"); } catch (e) { /* as above */ }
    });
  });

  // The briefing player: Play or Pause, Replay and the time, instead of the browser's own controls. Never plays by itself.
  document.querySelectorAll("[data-player]").forEach(function (player) {
    var audio = player.querySelector("audio");
    var play = player.querySelector("[data-play]");
    var replay = player.querySelector("[data-replay]");
    var icon = play.querySelector(".ico");
    var time = player.querySelector("[data-time]");
    var note = player.querySelector("[data-player-note]");
    function clock(s) { return Math.floor(s / 60) + ":" + ("0" + Math.floor(s % 60)).slice(-2); }
    function show() {
      var on = !audio.paused && !audio.ended;
      play.querySelector("[data-play-label]").textContent = on ? "Pause" : "Play";
      icon.classList.toggle("ico-pause", on);
      icon.classList.toggle("ico-play", !on);
      if (isFinite(audio.duration)) time.textContent = clock(audio.currentTime) + " / " + clock(audio.duration);
    }
    function failed() { note.textContent = "The audio cannot be played. Load the page again."; }
    function start() {
      note.textContent = "";
      var started = audio.play();
      if (started) started.catch(function (e) { if (e.name !== "AbortError") failed(); });  // AbortError: paused at once
    }
    audio.removeAttribute("controls");
    play.hidden = replay.hidden = false;
    play.addEventListener("click", function () { if (audio.paused || audio.ended) start(); else audio.pause(); });
    replay.addEventListener("click", function () { audio.currentTime = 0; start(); });
    ["play", "pause", "ended", "timeupdate", "loadedmetadata"].forEach(function (name) { audio.addEventListener(name, show); });
    audio.addEventListener("error", failed);
    show();
    if (asked) {  // after load: the browser clears the focus when it goes to #briefing
      window.addEventListener("load", function () {
        note.textContent = "The audio is ready.";
        play.focus({ preventScroll: true });
      });
    }
  });

  // Answer editors: long ones grow with their text; a counter "112 / 500" turns red past the limit.
  function grow(box) {
    box.style.height = "auto";
    box.style.height = (box.scrollHeight + 2) + "px";
  }
  document.querySelectorAll("[data-editor]").forEach(function (box) {
    var counter = document.querySelector('[data-counter="' + box.getAttribute("data-editor") + '"]');
    var limit = parseInt(box.getAttribute("data-limit"), 10) || 0;
    box.addEventListener("input", function () {
      if (box.hasAttribute("data-grow")) grow(box);
      if (counter && limit) {
        counter.textContent = box.value.length + " / " + limit;
        counter.classList.toggle("over", box.value.length > limit);
      }
    });
  });
  document.querySelectorAll("details.edit").forEach(function (d) {
    d.addEventListener("toggle", function () {
      var box = d.querySelector("[data-grow]");
      if (d.open && box) grow(box);
    });
    var box = d.querySelector("[data-grow]");
    if (d.open && box) grow(box);
  });

  // Arriving from a "Write the answer" link (or a link with #answer-N): open that editor and put the cursor in it.
  function openFromHash() {
    var m = /^#answer-(\d+)$/.exec(window.location.hash);
    if (!m) return;
    var article = document.getElementById("answer-" + m[1]);
    var details = article && article.querySelector("details.edit");
    if (!details) return;
    details.open = true;
    var box = details.querySelector("[data-editor]");
    if (box) {
      if (box.hasAttribute("data-grow")) grow(box);
      box.focus({ preventScroll: true });
      article.scrollIntoView({ block: "start" });
    }
  }
  window.addEventListener("hashchange", openFromHash);
  openFromHash();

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
            note.className = "callout info";
            form.insertAdjacentElement("beforebegin", note);
          }
        }
      }, 0);
    });
  });
})();
