// Progressive-enhancement place picker. Turns any [data-place-picker] into a
// debounced type-ahead over /places/search that fills the hidden lat/lon/
// granularity/place_name/label fields on pick. Requires a pick: editing the text
// after choosing clears the hidden fields, so the point always matches the text.
(function () {
  "use strict";

  var DEBOUNCE_MS = 500; // one user's pause; the shared budget is enforced server-side
  var MIN_CHARS = 3;

  function initPicker(root) {
    var prefix = root.dataset.prefix;
    var endpoint = root.dataset.endpoint;
    var allowAddresses = root.dataset.allowAddresses === "1";
    var input = root.querySelector(".place-search");
    var results = root.querySelector(".place-results");
    var status = root.querySelector(".place-status");
    var hint = root.querySelector(".place-hint");
    var hidden = {};
    ["lat", "lon", "granularity", "place_name", "display_name", "label"].forEach(function (k) {
      hidden[k] = root.querySelector('input[name="' + prefix + "_" + k + '"]');
    });

    var memo = {}; // query -> places[]; backspacing/retyping never re-fires
    var timer = null;
    var active = -1; // highlighted row for keyboard nav
    var current = []; // places currently rendered

    function setStatus(msg) {
      if (!msg) { status.hidden = true; return; }
      status.textContent = msg;
      status.hidden = false;
    }

    function clearPick() {
      Object.keys(hidden).forEach(function (k) { hidden[k].value = ""; });
      hint.hidden = true;
    }

    function closeList() {
      results.hidden = true;
      results.innerHTML = "";
      active = -1;
      current = [];
    }

    function choose(place) {
      hidden.lat.value = place.lat;
      hidden.lon.value = place.lon;
      hidden.granularity.value = place.granularity;
      hidden.place_name.value = place.place_name;
      hidden.display_name.value = place.display_name;
      hidden.label.value = place.coarse_label;
      input.value = place.display_name;
      closeList();
      // Non-blocking nudge when the pick is coarser than a neighborhood.
      if (place.granularity !== "neighborhood") {
        hint.textContent = "That's a broad area — pick a neighborhood for closer matches.";
        hint.hidden = false;
      } else {
        hint.hidden = true;
      }
    }

    function render(places) {
      current = places;
      active = -1;
      results.innerHTML = "";
      if (!places.length) {
        setStatus("No matching places.");
        results.hidden = true;
        return;
      }
      setStatus("");
      places.forEach(function (place, i) {
        var li = document.createElement("li");
        li.className = "place-result";
        li.textContent = place.display_name; // textContent → no HTML injection
        li.addEventListener("mousedown", function (e) {
          e.preventDefault(); // beat the input blur
          choose(place);
        });
        results.appendChild(li);
      });
      results.hidden = false;
    }

    function highlight(next) {
      var items = results.querySelectorAll(".place-result");
      if (!items.length) return;
      if (active >= 0) items[active].classList.remove("active");
      active = (next + items.length) % items.length;
      items[active].classList.add("active");
    }

    function fetchPlaces(q) {
      if (memo[q]) { render(memo[q]); return; }
      setStatus("Searching…");
      var url = endpoint + "?q=" + encodeURIComponent(q) + (allowAddresses ? "&addresses=1" : "");
      fetch(url, { headers: { "X-Requested-With": "XMLHttpRequest" } })
        .then(function (resp) {
          if (!resp.ok) throw new Error("unavailable");
          return resp.json();
        })
        .then(function (data) {
          memo[q] = data.places;
          render(data.places);
        })
        .catch(function () {
          setStatus("Suggestions unavailable — try again in a moment.");
          closeList();
        });
    }

    input.addEventListener("input", function () {
      clearPick(); // the text changed, so any prior pick is stale
      var q = input.value.trim();
      window.clearTimeout(timer);
      if (q.length < MIN_CHARS) { setStatus(""); closeList(); return; }
      timer = window.setTimeout(function () { fetchPlaces(q); }, DEBOUNCE_MS);
    });

    input.addEventListener("keydown", function (e) {
      if (results.hidden) return;
      if (e.key === "ArrowDown") { e.preventDefault(); highlight(active + 1); }
      else if (e.key === "ArrowUp") { e.preventDefault(); highlight(active - 1); }
      else if (e.key === "Enter" && active >= 0) { e.preventDefault(); choose(current[active]); }
      else if (e.key === "Escape") { closeList(); }
    });

    input.addEventListener("blur", function () {
      window.setTimeout(closeList, 150); // allow a click to register first
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-place-picker]").forEach(initPicker);
  });
})();
