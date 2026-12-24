/* CONTROL ROOM v0.3 — Python <-> WebView2 Client Controller */

(() => {
  const $ = (id) => document.getElementById(id);

  let heroVersion = 0;
  let toastTimer = null;
  let pollTimer = null;
  let coolerBoostOn = false;
  let currentFanMode = "auto";
  let activeTab = "dashboard";
  let thresholdsInitialized = false;

  const api = () => window.pywebview && window.pywebview.api;

  function applyTheme(theme) {
    if (!theme) return;
    const root = document.documentElement.style;
    root.setProperty("--accent", theme.accent);
    root.setProperty("--accent-hover", theme.accent_hover);
    root.setProperty("--accent-soft", theme.accent_soft);
    root.setProperty("--accent-glow", theme.accent_glow);
    root.setProperty("--border-glow", theme.border_glow);
    root.setProperty("--bg-tint", theme.bg_tint);
    root.setProperty("--bg-scrim", theme.bg_scrim);
    root.setProperty("--bg-scrim-focus", theme.bg_scrim_focus);
    $("accent-hex").textContent = theme.accent;
  }

  function showToast(message) {
    const el = $("toast");
    el.textContent = message;
    el.classList.add("show");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("show"), 3200);
  }

  function updateFanAnimation() {
    const fan = $("fan-turbine");
    const btn = $("btn-cooler-boost");
    const stateEl = $("boost-state");
    fan.classList.remove("spin-silent", "spin-auto", "spin-perf", "spin-boost");
    if (coolerBoostOn) {
      fan.classList.add("spin-boost");
      btn.classList.add("on");
      btn.setAttribute("aria-pressed", "true");
      stateEl.textContent = "MAX RPM · ON";
    } else {
      btn.classList.remove("on");
      btn.setAttribute("aria-pressed", "false");
      stateEl.textContent = "OFF";
      if (currentFanMode === "silent") fan.classList.add("spin-silent");
      else if (currentFanMode === "performance") fan.classList.add("spin-perf");
      else fan.classList.add("spin-auto");
    }
  }

  function moveNavIndicator(tabKey) {
    const btn = $(tabKey === "logs" ? "tab-logs" : "tab-dashboard");
    const indicator = $("nav-indicator");
    indicator.style.width = `${btn.offsetWidth}px`;
    indicator.style.transform = `translateX(${btn.offsetLeft - 3}px)`;
  }

  function switchTab(tabKey) {
    activeTab = tabKey;
    document.querySelectorAll(".nav-tab").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tabKey);
    });
    $("view-dashboard").classList.toggle("active", tabKey === "dashboard");
    $("view-logs").classList.toggle("active", tabKey === "logs");
    moveNavIndicator(tabKey);
    if (tabKey === "logs") refreshLogs();
  }

  function setBadge(el, label, kind) {
    el.textContent = label;
    el.className = `badge badge-${kind}`;
  }

  function renderState(s) {
    if (!s) return;
    applyTheme(s.theme);

    if (s.hero_version && s.hero_version !== heroVersion) {
      heroVersion = s.hero_version;
      loadHero();
    }

    const caps = s.capabilities || {};
    const vendorLabel = s.vendor || caps.vendor || "Universal";
    const boardLabel = s.board || caps.board_id || "PC";
    $("board-badge").textContent = `${vendorLabel} · ${boardLabel}`;
    document.body.classList.toggle("reduce-motion", Boolean(s.ui && s.ui.reduce_motion));
    $("chk-reduce-motion").checked = Boolean(s.ui && s.ui.reduce_motion);

    // Capability gating: cleanly disable unsupported hardware toggles per chassis
    const supportsBat = Boolean(caps.supports_battery_limit);
    const supportsFan = Boolean(caps.supports_fan_mode);
    const supportsBoost = Boolean(caps.supports_cooler_boost);

    document.querySelectorAll(".cap-btn").forEach((b) => { b.disabled = !supportsBat; });
    document.querySelectorAll(".seg-btn[data-fan]").forEach((b) => { b.disabled = !supportsFan; });
    $("btn-cooler-boost").disabled = !supportsBoost;

    const live = Boolean(s.ec && s.ec.live_ec_writes);
    const elevated = Boolean(s.ec && s.ec.is_admin);
    const dryRun = Boolean(s.ec && s.ec.dry_run);
    const blocked = Boolean(s.ec && s.ec.driver_blocked);
    const directEcEnabled = Boolean(s.ec && s.ec.direct_ec_enabled);
    const isMsi = Boolean(s.is_ms1585 || vendorLabel === "MSI");

    const hwBadge = $("hw-badge");
    if (caps.live_ec_writes) {
      hwBadge.className = "badge badge-ok";
      hwBadge.textContent = "LIVE EC";
    } else if (supportsBat || supportsFan || supportsBoost) {
      hwBadge.className = "badge badge-warn";
      hwBadge.textContent = caps.dry_run ? "DRY-RUN" : "READY";
    } else if (blocked) {
      hwBadge.className = "badge badge-crit";
      hwBadge.textContent = "Driver Blocked";
    } else if (isMsi && elevated && !directEcEnabled) {
      hwBadge.className = "badge badge-warn";
      hwBadge.textContent = "Direct EC Disabled";
    } else if (isMsi && elevated) {
      hwBadge.className = "badge badge-warn";
      hwBadge.textContent = "Missing InpOutx64.dll";
    } else if (isMsi && !elevated) {
      hwBadge.className = "badge badge-warn";
      hwBadge.textContent = "Admin Required";
    } else {
      hwBadge.className = "badge badge-warn";
      hwBadge.textContent = "Not supported on this chassis";
    }

    // Mode pill + admin button (hide button once elevated, live, or dry-run)
    const modePill = $("mode-pill");
    modePill.className = `pill ${live ? "pill-ok" : "pill-warn"}`;
    $("mode-pill-text").textContent = live
      ? "LIVE HARDWARE"
      : (blocked
          ? "DRIVER BLOCKED"
          : (elevated
              ? (isMsi && !directEcEnabled ? "EC DISABLED" : (isMsi ? "ADMIN · NO EC DLL" : "READ-ONLY"))
              : "READ-ONLY"));
    $("btn-admin").classList.toggle("hidden", live || elevated || dryRun);

    const fw = s.ec && s.ec.firmware ? ` · FW ${s.ec.firmware}` : "";
    const drv = s.ec && s.ec.direct_ec_driver ? ` (${s.ec.direct_ec_driver})` : "";
    const backendLabel = caps.backend_name || (s.ec ? s.ec.backend : "Universal (powercfg)");
    const hintSuffix = !live && s.ec && s.ec.diagnostic_hint ? ` — see Live Logs for fix` : "";
    $("ec-backend-note").textContent = `Backend: ${backendLabel}${drv}${fw}${hintSuffix}`;
    $("ec-backend-note").title = (s.ec && (s.ec.last_error || s.ec.diagnostic_hint)) || "";
    $("footer-status").textContent = `CONTROL ROOM v${s.version} · ${vendorLabel} · ${backendLabel}`;

    // AC/Battery pill
    const snap = s.snapshot || {};
    const pwrPill = $("power-pill");
    if (snap.on_ac_power === true) {
      pwrPill.className = "pill pill-ok";
      $("power-pill-text").textContent = "AC POWER";
    } else if (snap.on_ac_power === false) {
      pwrPill.className = "pill pill-warn";
      $("power-pill-text").textContent = "BATTERY";
    } else {
      pwrPill.className = "pill pill-warn";
      $("power-pill-text").textContent = "POWER ?";
    }

    $("btn-snooze").classList.toggle("active", Boolean(s.snoozed));

    // GPU
    const thr = s.thresholds || {};
    const gTemp = snap.gpu_temp_c;
    $("gpu-temp").textContent = gTemp != null ? `${Math.round(gTemp)}°C` : "N/A";
    $("gpu-power").textContent = snap.gpu_power_w != null ? `Draw: ${snap.gpu_power_w.toFixed(1)} W` : "Draw: N/A";
    $("gpu-bar").style.width = `${Math.max(0, Math.min(100, gTemp || 0))}%`;
    if (gTemp != null && gTemp >= thr.gpu_crit_c) {
      setBadge($("gpu-badge"), "CRIT", "crit");
      $("gpu-bar").style.background = "var(--crit)";
    } else if (gTemp != null && gTemp >= thr.gpu_warn_c) {
      setBadge($("gpu-badge"), "WARN", "warn");
      $("gpu-bar").style.background = "var(--warn)";
    } else {
      setBadge($("gpu-badge"), "NOMINAL", "nominal");
      $("gpu-bar").style.background = "";
    }
    $("gpu-foot").textContent = `Warn ${thr.gpu_warn_c}°C · Crit ${thr.gpu_crit_c}°C`;

    // CPU
    const cPct = snap.cpu_percent || 0;
    const cTemp = snap.cpu_temp_c;
    const cSrc = snap.cpu_temp_source || "";
    const cErr = snap.cpu_temp_error || "No sensor provider active";
    $("cpu-pct").textContent = `${cPct.toFixed(1)}%`;
    $("cpu-temp").textContent = cTemp != null ? `Temp: ${cTemp.toFixed(1)}°C` : "Temp: N/A";
    $("cpu-temp").title = cTemp != null ? `Source: ${cSrc}` : cErr;
    $("cpu-bar").style.width = `${Math.max(0, Math.min(100, cPct))}%`;
    if (cTemp != null && cTemp >= thr.cpu_crit_c) {
      setBadge($("cpu-badge"), "CRIT", "crit");
      $("cpu-bar").style.background = "var(--crit)";
    } else if (cTemp != null && cTemp >= thr.cpu_warn_c) {
      setBadge($("cpu-badge"), "WARN", "warn");
      $("cpu-bar").style.background = "var(--warn)";
    } else {
      setBadge($("cpu-badge"), cPct > 40 ? "ACTIVE" : "LOW LOAD", "nominal");
      $("cpu-bar").style.background = "";
    }
    $("cpu-foot").textContent = cSrc
      ? `Warn ${thr.cpu_warn_c}°C · Crit ${thr.cpu_crit_c}°C · ${cSrc}`
      : `Warn ${thr.cpu_warn_c}°C · Crit ${thr.cpu_crit_c}°C`;

    // RAM
    const rPct = snap.ram_percent || 0;
    $("ram-pct").textContent = `${rPct.toFixed(1)}%`;
    $("ram-gb").textContent = `${snap.ram_used_gb} / ${snap.ram_total_gb} GB`;
    $("ram-bar").style.width = `${Math.max(0, Math.min(100, rPct))}%`;
    setBadge($("ram-badge"), rPct >= 88 ? "HIGH" : "HEALTHY", rPct >= 88 ? "warn" : "nominal");

    // Battery
    const bPct = snap.battery_percent;
    $("bat-pct").textContent = bPct != null ? `${bPct}%` : "N/A";
    $("bat-bar").style.width = `${Math.max(0, Math.min(100, bPct || 0))}%`;
    const fillWidth = Math.max(2, Math.min(17.6, ((bPct || 0) / 100) * 17.6));
    $("bat-icon-fill").setAttribute("width", fillWidth.toFixed(1));
    if (snap.on_ac_power === true) {
      $("bat-state").textContent = "Plugged In · AC";
      setBadge($("bat-badge"), "AC LINE", "ok");
    } else if (snap.on_ac_power === false) {
      $("bat-state").textContent = "Discharging";
      setBadge($("bat-badge"), "BATTERY", bPct < 20 ? "crit" : "warn");
    } else {
      $("bat-state").textContent = "Unknown";
      setBadge($("bat-badge"), "N/A", "warn");
    }

    $("hero-sub").textContent = `RTX 4060 ${gTemp != null ? Math.round(gTemp) + "°C" : "N/A"} · CPU ${Math.round(cPct)}% · Battery ${bPct != null ? bPct + "%" : "N/A"} · Adaptive glass active`;

    // Presets & controls
    document.querySelectorAll(".mode-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.preset === s.preset);
    });
    $("preset-desc").textContent = s.preset_desc || "";

    document.querySelectorAll(".cap-btn").forEach((b) => {
      b.classList.toggle("active", Number(b.dataset.limit) === Number(s.battery_limit));
    });

    currentFanMode = s.fan_mode || "auto";
    document.querySelectorAll(".seg-btn[data-fan]").forEach((b) => {
      b.classList.toggle("active", b.dataset.fan === currentFanMode);
    });

    coolerBoostOn = Boolean(s.cooler_boost);
    updateFanAnimation();

    // Power plans dropdown
    const sel = $("power-plan-select");
    const plans = s.power_plans || [];
    if (plans.length && sel.options.length !== plans.length) {
      sel.innerHTML = "";
      plans.forEach((p) => {
        const opt = document.createElement("option");
        opt.value = p.guid;
        opt.textContent = p.name;
        if (p.active) opt.selected = true;
        sel.appendChild(opt);
      });
    } else if (plans.length) {
      const activePlan = plans.find((p) => p.active);
      if (activePlan && document.activeElement !== sel) sel.value = activePlan.guid;
    }

    // Threshold inputs initialized once so polling never interrupts typing.
    if (!thresholdsInitialized && thr.cpu_warn_c != null) {
      $("thr-cpu-warn").value = thr.cpu_warn_c;
      $("thr-cpu-crit").value = thr.cpu_crit_c;
      $("thr-gpu-warn").value = thr.gpu_warn_c;
      $("thr-gpu-crit").value = thr.gpu_crit_c;
      $("thr-cooldown").value = thr.cooldown_seconds;
      $("thr-meta").textContent = `Hold: ${thr.hold_seconds}s · Reset Δ: ${thr.reset_delta_c}°C`;
      thresholdsInitialized = true;
    }
  }

  async function loadHero() {
    if (!api()) return;
    const hero = await api().get_hero_image();
    if (hero && hero.data_uri) {
      const img = $("hero-bg");
      img.src = hero.data_uri;
      img.onload = () => img.classList.add("loaded");
    }
    if (hero && hero.theme) applyTheme(hero.theme);
  }

  async function loadLogo() {
    if (!api()) return;
    const uri = await api().get_logo();
    if (uri) $("brand-logo").src = uri;
  }

  async function pollState() {
    if (!api() || document.hidden) return;
    try {
      const state = await api().get_state();
      if (state && !state.window_hidden) renderState(state);
    } catch (err) {
      console.error("pollState failed", err);
    }
  }

  async function refreshLogs() {
    if (!api()) return;
    const logs = await api().get_logs();
    if (!logs) return;
    $("events-feed").textContent = (logs.events || []).join("\n");
    $("csv-tail").textContent = (logs.csv_lines || []).join("\n");
    $("csv-title").textContent = `Telemetry CSV Tail (${logs.csv_name || "telemetry.csv"})`;
  }

  function wireFocusBackdrop() {
    const panels = document.querySelectorAll(".focusable");
    panels.forEach((panel) => {
      panel.addEventListener("mouseenter", () => {
        if (!document.body.classList.contains("reduce-motion")) {
          document.body.classList.add("focus-mode");
        }
      });
      panel.addEventListener("mouseleave", () => {
        document.body.classList.remove("focus-mode");
      });
      panel.addEventListener("focusin", () => {
        panel.classList.add("panel-active");
        if (!document.body.classList.contains("reduce-motion")) {
          document.body.classList.add("focus-mode");
        }
      });
      panel.addEventListener("focusout", () => {
        panel.classList.remove("panel-active");
        document.body.classList.remove("focus-mode");
      });
    });
  }

  function wireEvents() {
    document.querySelectorAll(".nav-tab").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    document.querySelectorAll(".mode-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const res = await api().set_preset(btn.dataset.preset);
        showToast(res.message);
        pollState();
      });
    });

    $("btn-cooler-boost").addEventListener("click", async () => {
      const target = !coolerBoostOn;
      const res = await api().set_cooler_boost(target);
      showToast(res.message);
      pollState();
    });

    document.querySelectorAll(".cap-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const res = await api().set_battery_limit(Number(btn.dataset.limit));
        showToast(res.message);
        pollState();
      });
    });

    document.querySelectorAll(".seg-btn[data-fan]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const res = await api().set_fan_mode(btn.dataset.fan);
        showToast(res.message);
        pollState();
      });
    });

    $("power-plan-select").addEventListener("change", async (e) => {
      const res = await api().set_power_plan(e.target.value);
      showToast(res.message);
    });

    $("btn-save-thr").addEventListener("click", async () => {
      const cfg = {
        cpu_warn_c: Number($("thr-cpu-warn").value),
        cpu_crit_c: Number($("thr-cpu-crit").value),
        gpu_warn_c: Number($("thr-gpu-warn").value),
        gpu_crit_c: Number($("thr-gpu-crit").value),
        cooldown_seconds: Number($("thr-cooldown").value),
      };
      const res = await api().save_thresholds(cfg);
      $("thr-status").textContent = res.message;
      showToast(res.message);
    });

    $("chk-reduce-motion").addEventListener("change", async (e) => {
      const reduced = e.target.checked;
      document.body.classList.toggle("reduce-motion", reduced);
      const res = await api().set_reduce_motion(reduced);
      showToast(res.message);
    });

    $("btn-artwork").addEventListener("click", async () => {
      const res = await api().change_artwork();
      if (res && res.ok && res.hero) {
        heroVersion = res.hero.version;
        const img = $("hero-bg");
        img.classList.remove("loaded");
        img.src = res.hero.data_uri;
        img.onload = () => img.classList.add("loaded");
        applyTheme(res.hero.theme);
      }
      if (res && !res.cancelled) showToast(res.message);
    });

    $("btn-admin").addEventListener("click", async () => {
      const btn = $("btn-admin");
      btn.disabled = true;
      try {
        const res = await api().enable_admin();
        showToast(res.message);
        if (!res.ok) btn.disabled = false;
      } catch (err) {
        btn.disabled = false;
        showToast("Elevation request failed");
      }
    });

    $("btn-snooze").addEventListener("click", async () => {
      const res = await api().snooze_alerts();
      showToast(res.message);
      pollState();
    });

    $("btn-toast").addEventListener("click", async () => {
      const res = await api().test_toast();
      showToast(res.message);
    });

    $("btn-refresh-logs").addEventListener("click", refreshLogs);
    $("btn-open-logs").addEventListener("click", async () => {
      const res = await api().open_logs_folder();
      showToast(res.message);
    });

    $("btn-tray").addEventListener("click", () => api().minimize_to_tray());
    $("btn-quit").addEventListener("click", () => api().quit_app());

    window.addEventListener("resize", () => moveNavIndicator(activeTab));
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) pollState();
    });
  }

  async function init() {
    wireFocusBackdrop();
    wireEvents();
    requestAnimationFrame(() => moveNavIndicator("dashboard"));
    await loadLogo();
    await loadHero();
    await pollState();
    pollTimer = setInterval(pollState, 1800);
  }

  window.addEventListener("pywebviewready", init);
  if (api()) init();
})();
