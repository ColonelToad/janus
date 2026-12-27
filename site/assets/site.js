/* JANUS — Handoff replay instrument and certificate tamper replay.
   Vanilla JS, no dependencies. All numbers come from:
   - programs/role_handoff.timing.yaml + janus-certificate/v4 ISS witness
   - test/test_role_handoff.py RTL write-port assertions for the second pass
*/
(function () {
  "use strict";

  var STORES = [
    { index: 0, address: "0x100", offset: 0, frac: 0, cycle: 15929, p1ctx: 1, value: "0x05", marker: "05" },
    { index: 1, address: "0x104", offset: 10, frac: 0.140845, cycle: 15939, p1ctx: 1, value: "0x05", marker: "05" },
    { index: 2, address: "0x108", offset: 20, frac: 0.281690, cycle: 15949, p1ctx: 1, value: "0x01", marker: "01" },
    { index: 3, address: "0x10C", offset: 30, frac: 0.422535, cycle: 15959, p1ctx: 1, value: "0x01", marker: "01" },
    { index: 4, address: "0x110", offset: 41, frac: 0.577465, cycle: 15970, p1ctx: 0, value: "0x05", marker: "05" },
    { index: 5, address: "0x114", offset: 51, frac: 0.718310, cycle: 15980, p1ctx: 0, value: "0x05", marker: "05" },
    { index: 6, address: "0x118", offset: 61, frac: 0.859155, cycle: 15990, p1ctx: 0, value: "0x01", marker: "01" },
    { index: 7, address: "0x11C", offset: 71, frac: 1, cycle: 16000, p1ctx: 0, value: "0x01", marker: "01" }
  ];
  var PASS_CONTEXTS = {
    1: [1, 1, 1, 1, 0, 0, 0, 0],
    2: [0, 0, 0, 0, 1, 1, 1, 1]
  };
  var PASS_PC = { 1: { 1: 229, 0: 156 } };

  var TAMPER = {
    none: {
      state: "pass",
      icon: "✓",
      title: "VERIFIED PASS",
      message: "Contract digest, scenario, per-store contexts/offsets and checks all agree. Minimum slack: 0 cycles.",
      hash: "contract <code>85e686f2…d233e</code> · scenario <code>b2c4a96f…5195a</code>"
    },
    context: {
      state: "fail",
      icon: "×",
      title: "REJECTED · CONTRACT DIGEST",
      message: "Changing constraints[0].contexts[4] from 0 to 1 breaks the canonical contract digest. The verifier rejects the edited contract before trusting stored checks (TimingError: contract digest).",
      hash: "embedded <code>contract_sha256</code> stays <code>85e686f2…d233e</code>; edited content no longer matches"
    },
    offset: {
      state: "fail",
      icon: "×",
      title: "REJECTED · CONTRACT DIGEST",
      message: "Changing offsets[4] from 41 to 40 erases the deterministic +1 cycle parity step. Because the explicit offsets are bound by the contract digest, verification rejects before checking stores (TimingError: contract digest).",
      hash: "embedded <code>contract_sha256</code> stays <code>85e686f2…d233e</code>; edited offsets no longer match"
    },
    issuer: {
      state: "fail",
      icon: "×",
      title: "REJECTED · STORE TRACE",
      message: "Relabelling handoff store 0x110 from context 0 to context 1 fails consistency with the recorded instruction trace. The verifier reports: does not match a store instruction.",
      hash: "contract <code>85e686f2…d233e</code> · witness edited only · store record mismatch"
    }
  };

  function byId(id) { return document.getElementById(id); }

  function initHandoff() {
    var root = byId("handoff-instrument");
    if (!root) return;

    var markers = Array.prototype.slice.call(root.querySelectorAll(".store-marker"));
    var lanes = {
      0: root.querySelector('.lane-track[data-lane="0"]'),
      1: root.querySelector('.lane-track[data-lane="1"]')
    };

    var els = {
      capm1: byId("btn-capm1"),
      capm2: byId("btn-capm2"),
      reset: byId("btn-reset"),
      prev: byId("btn-prev"),
      play: byId("btn-play"),
      next: byId("btn-next"),
      range: byId("handoff-range"),
      sliderOut: byId("slider-out"),
      status: byId("handoff-status"),
      whoBefore: byId("who-before"),
      whoNow: byId("who-now"),
      whoNote: byId("who-note"),
      laneC1: byId("lane-c1-role"),
      laneC0: byId("lane-c0-role"),
      storeIndex: byId("store-index"),
      storeCycle: byId("store-cycle"),
      storeOffset: byId("store-offset"),
      storeContext: byId("store-context"),
      storeAddress: byId("store-address"),
      storeValue: byId("store-value"),
      storePc: byId("store-pc"),
      storeNote: byId("store-note"),
      verdict: byId("verdict"),
      verdictIcon: byId("verdict-icon"),
      verdictTitle: byId("verdict-title"),
      verdictMessage: byId("verdict-message"),
      certHash: byId("cert-hash")
    };

    var state = { pass: 1, step: 7, tamper: "none", timer: null, playing: false };
    var prefersReduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    function fmtCycle(n) {
      return n.toLocaleString("en-US");
    }

    function rolesFor(pass, step) {
      var afterHandoff = step >= 4;
      if (pass === 1) {
        return afterHandoff
          ? { c0: "Capture data", c1: "UART shell" }
          : { c0: "UART shell", c1: "Capture data" };
      }
      return afterHandoff
        ? { c0: "UART shell", c1: "Capture data" }
        : { c0: "Capture data", c1: "UART shell" };
    }

    function statusFor(pass, step) {
      if (pass === 1) {
        if (step < 0) {
          return "Ready before CAPM 8. Context 0 is the UART shell; context 1 is the capture data plane.";
        }
        if (step < 4) {
          return "First half (" + (step + 1) + " of 4): context 1 on odd issue slots stores the sample at offset +" + STORES[step].offset + ".";
        }
        if (step === 7) {
          return "First CAPM 8 complete: context 1 stored samples 0–3, context 0 stored samples 4–7, and the shell role moved to context 1.";
        }
        return "Handoff complete (" + (step - 3) + " of 4 second-half stores): context 0 is now the data plane; context 1 is the UART shell.";
      }
      if (step < 0) {
        return "Ready before the second CAPM 8. Context 1 is now the UART shell; context 0 is the capture data plane.";
      }
      if (step < 4) {
        return "Second pass, first half (" + (step + 1) + " of 4): context 0 on even issue slots stores at offset +" + STORES[step].offset + ". Cycle and value are not asserted.";
      }
      if (step === 7) {
        return "Second CAPM 8 complete: contexts swapped back to [0,0,0,0,1,1,1,1]. Context 0 owns the UART shell again, so WHO reads I 0.";
      }
      return "Second-pass handoff: context 1 has taken over the data role after the same +1 parity step. Contexts 4–7 are now issued by context 1.";
    }

    function storeNote(pass, i, ctx) {
      var s = STORES[i];
      if (pass === 1) {
        if (i < 4) {
          return "Sample " + i + ": context 1 (the data plane before the swap) stores sample " + i + " at offset +" + s.offset + ", cycle " + fmtCycle(s.cycle) + ".";
        }
        if (i === 4) {
          return "Handoff store: context 0 takes over as the data plane. The first store lands at +41, not +40, because S+40 belongs to the old data context — the deterministic +1 parity step.";
        }
        return "Sample " + i + ": context 0 (the old UART shell, now the data plane) continues at the 10-cycle stride, offset +" + s.offset + ".";
      }
      if (i === 4) {
        return "Second-pass handoff store: context 1 takes over the data role at offset +41. The test asserts this context and offset, but does not fix the cycle stamp or raw value in the v4 certificate.";
      }
      return "Second pass, sample " + i + ": context " + ctx + " issues this store at offset +" + s.offset + ". Address and offset are asserted by the RTL test; cycle and value are not fixed by the v4 certificate.";
    }

    function stopPlayback() {
      if (state.timer !== null) {
        window.clearInterval(state.timer);
        state.timer = null;
      }
      state.playing = false;
    }

    function updatePlayButton() {
      if (state.playing) {
        els.play.setAttribute("aria-pressed", "true");
        els.play.innerHTML = "❚❚ <span>Pause</span>";
      } else {
        els.play.setAttribute("aria-pressed", "false");
        els.play.innerHTML = "▶ <span>Play</span>";
      }
    }

    function render() {
      var pass = state.pass;
      var step = state.step;
      var contexts = PASS_CONTEXTS[pass];

      root.dataset.pass = String(pass);
      root.dataset.step = String(step);
      root.dataset.tamper = state.tamper;

      els.capm1.classList.toggle("is-active", pass === 1);
      els.capm1.setAttribute("aria-pressed", pass === 1 ? "true" : "false");
      els.capm2.classList.toggle("is-active", pass === 2);
      els.capm2.setAttribute("aria-pressed", pass === 2 ? "true" : "false");

      markers.forEach(function (marker) {
        var i = Number(marker.getAttribute("data-store"));
        var s = STORES[i];
        var ctx = contexts[i];
        var lane = lanes[ctx];
        if (marker.parentElement !== lane) lane.appendChild(marker);

        marker.classList.toggle("is-ctx0", ctx === 0);
        marker.classList.toggle("is-ctx1", ctx === 1);
        marker.classList.toggle("is-future", i > step);
        marker.classList.toggle("is-current", i === step);

        var valueEl = marker.querySelector(".store-value");
        if (valueEl) valueEl.textContent = pass === 1 ? s.marker : "—";

        if (pass === 1) {
          marker.setAttribute(
            "aria-label",
            "Store S" + i + ", offset " + s.offset + " cycles, context " + ctx + ", address " + s.address + ", value " + s.value
          );
        } else {
          marker.setAttribute(
            "aria-label",
            "Second pass store S" + i + ", offset " + s.offset + " cycles, context " + ctx + ", address " + s.address + ", value not asserted"
          );
        }
      });

      var roles = rolesFor(pass, step);
      els.laneC0.textContent = roles.c0;
      els.laneC1.textContent = roles.c1;

      var shellCtx = roles.c0 === "UART shell" ? 0 : 1;
      els.whoBefore.textContent = pass === 1 ? "I 0" : "I 1";
      els.whoNow.textContent = "I " + shellCtx;
      els.whoNote.innerHTML = shellCtx === 0
        ? "Context 0 currently owns the UART shell. <code>WHO</code> reads the shell context's hardware <code>IO_CTX_ID</code>."
        : "Context 1 currently owns the UART shell. <code>WHO</code> reads the shell context's hardware <code>IO_CTX_ID</code>.";

      els.status.textContent = statusFor(pass, step);

      if (step < 0) {
        els.storeIndex.textContent = "—";
        els.storeCycle.textContent = "—";
        els.storeOffset.textContent = "—";
        els.storeContext.textContent = "—";
        els.storeAddress.textContent = "—";
        els.storeValue.textContent = "—";
        els.storePc.textContent = "—";
        els.storeNote.textContent = "Replay is before the first store. Press Play or step forward to reveal each recorded store.";
      } else {
        var s = STORES[step];
        var ctx = contexts[step];
        els.storeIndex.textContent = "S" + step;
        els.storeCycle.textContent = pass === 1 ? fmtCycle(s.cycle) : "not asserted";
        els.storeOffset.textContent = "+" + s.offset;
        els.storeContext.textContent = ctx + " · " + (ctx === 1 ? "odd" : "even") + " slot";
        els.storeAddress.textContent = s.address;
        els.storeValue.textContent = pass === 1 ? s.value : "not asserted";
        els.storePc.textContent = pass === 1 ? String(PASS_PC[1][ctx]) : "not asserted";
        els.storeNote.textContent = storeNote(pass, step, ctx);
      }

      els.prev.disabled = step <= -1;
      els.next.disabled = step >= 7;
      els.range.value = String(step);
      els.range.setAttribute(
        "aria-valuetext",
        step < 0 ? "Before the first store" : "Store S" + step + ", offset +" + STORES[step].offset + ", context " + contexts[step]
      );
      els.sliderOut.textContent = step < 0 ? "—" : String(step);
      updatePlayButton();
    }

    function renderTamper() {
      var t = TAMPER[state.tamper] || TAMPER.none;
      els.verdict.dataset.state = t.state;
      els.verdictIcon.textContent = t.icon;
      els.verdictTitle.textContent = t.title;
      els.verdictMessage.textContent = t.message;
      els.certHash.innerHTML = t.hash;
      root.dataset.tamper = state.tamper;
    }

    function startPlayback() {
      if (state.playing) return;
      if (state.step >= 7) state.step = -1;
      state.playing = true;
      render();
      var delay = prefersReduced ? 1100 : 850;
      state.timer = window.setInterval(function () {
        if (state.step >= 7) {
          stopPlayback();
          render();
          return;
        }
        state.step += 1;
        render();
        if (state.step >= 7) {
          stopPlayback();
          render();
        }
      }, delay);
      updatePlayButton();
    }

    function selectPass(pass) {
      stopPlayback();
      if (state.pass === pass) {
        state.step = -1;
        render();
        startPlayback();
        return;
      }
      state.pass = pass;
      state.step = 7;
      render();
    }

    els.capm1.addEventListener("click", function () { selectPass(1); });
    els.capm2.addEventListener("click", function () { selectPass(2); });

    els.reset.addEventListener("click", function () {
      stopPlayback();
      state.step = -1;
      render();
    });

    els.prev.addEventListener("click", function () {
      stopPlayback();
      state.step = Math.max(-1, state.step - 1);
      render();
    });

    els.next.addEventListener("click", function () {
      stopPlayback();
      state.step = Math.min(7, state.step + 1);
      render();
    });

    els.play.addEventListener("click", function () {
      if (state.playing) {
        stopPlayback();
        render();
      } else {
        startPlayback();
      }
    });

    els.range.addEventListener("input", function () {
      stopPlayback();
      state.step = Number(els.range.value);
      render();
    });

    markers.forEach(function (marker) {
      marker.addEventListener("click", function () {
        stopPlayback();
        state.step = Number(marker.getAttribute("data-store"));
        render();
      });
    });

    var tamperInputs = root.querySelectorAll('input[name="tamper"]');
    Array.prototype.forEach.call(tamperInputs, function (input) {
      input.addEventListener("change", function () {
        if (!input.checked) return;
        state.tamper = input.value;
        renderTamper();
      });
    });

    render();
    renderTamper();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initHandoff);
  } else {
    initHandoff();
  }
})();
