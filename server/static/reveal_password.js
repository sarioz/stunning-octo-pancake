// Progressive enhancement: give every <input type="password" data-reveal> a Show/Hide button
// so people can check what they typed. Without JS the field just stays masked.
(function () {
  "use strict";
  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("input[type=password][data-reveal]").forEach(function (input) {
      var wrap = document.createElement("span");
      wrap.className = "reveal-wrap";
      input.parentNode.insertBefore(wrap, input);
      wrap.appendChild(input);

      var btn = document.createElement("button");
      btn.type = "button"; // never submits the form
      btn.className = "reveal-btn";
      btn.setAttribute("aria-controls", input.id);
      function sync() {
        var shown = input.type === "text";
        btn.textContent = shown ? "Hide" : "Show";
        btn.setAttribute("aria-pressed", shown ? "true" : "false");
        btn.setAttribute("aria-label", shown ? "Hide password" : "Show password");
      }
      btn.addEventListener("click", function () {
        input.type = input.type === "password" ? "text" : "password";
        sync();
        input.focus();
      });
      sync();
      wrap.appendChild(btn);
    });
  });
})();
