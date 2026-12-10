function primarySearch() {
  return document.querySelector("[data-primary-search]");
}

function firstResultLink() {
  return document.querySelector(".command-search-results .picker-row, .search-picker .picker-row, .archive-result .entry-title");
}

function searchModal() {
  return document.querySelector("[data-search-modal]");
}

function searchResults() {
  return document.querySelector(".command-search-results");
}

function colorModeButtons() {
  return Array.from(document.querySelectorAll("[data-theme-mode-option]"));
}

const supportedThemes = ["default", "tokyonight", "gruvbox", "ravelry", "miasma", "zen", "rose-pine", "everforest", "newspaper"];
const supportedFabPositions = ["left", "center", "right"];

const themeColors = {
  default: { dark: "#151925", light: "#f4f7fb" },
  tokyonight: { dark: "#24283b", light: "#dfe7f5" },
  gruvbox: { dark: "#282828", light: "#fbf1c7" },
  ravelry: { dark: "#191c27", light: "#f3f4f0" },
  miasma: { dark: "#1c1c1c", light: "#ded8c2" },
  zen: { dark: "#000000", light: "#ffffff" },
  "rose-pine": { dark: "#191724", light: "#faf4ed" },
  everforest: { dark: "#2d353b", light: "#fdf6e3" },
  newspaper: { dark: "#141617", light: "#f5f0df" },
};

function readPreference(key, fallback = "") {
  try {
    return localStorage.getItem(key) || fallback;
  } catch {
    return fallback;
  }
}

function writePreference(key, value) {
  try {
    localStorage.setItem(key, value);
  } catch {
    // Preferences are optional; the current page can still update without storage.
  }
}

function currentColorMode() {
  return document.documentElement.dataset.colorMode === "light" ? "light" : "dark";
}

function currentTheme() {
  const theme = document.documentElement.dataset.theme || readPreference("records-theme", "default");
  return supportedThemes.includes(theme) ? theme : "default";
}

function setThemePreferences({ mode = currentColorMode(), theme = currentTheme() } = {}) {
  const nextMode = mode === "light" ? "light" : "dark";
  const nextTheme = supportedThemes.includes(theme) ? theme : "default";
  document.documentElement.dataset.theme = nextTheme;
  document.documentElement.dataset.colorMode = nextMode;
  writePreference("records-color-mode", nextMode);
  writePreference("records-theme", nextTheme);
  colorModeButtons().forEach((button) => {
    const isActive = button.getAttribute("data-theme-mode-option") === nextMode;
    button.setAttribute("aria-pressed", String(isActive));
  });
  document.querySelectorAll("[data-theme-scheme]").forEach((schemeSelect) => {
    schemeSelect.value = nextTheme;
  });
  const themeMeta = document.querySelector("meta[name='theme-color']");
  if (themeMeta) {
    themeMeta.setAttribute("content", themeColors[nextTheme][nextMode]);
  }
}

function floatingActions() {
  return document.querySelector("[data-floating-actions]");
}

function setFloatingActionsOpen(isOpen, { restoreFocus = false } = {}) {
  const actions = floatingActions();
  const toggle = document.querySelector("[data-floating-actions-toggle]");
  const tray = document.querySelector("[data-floating-actions-tray]");
  if (!actions || !toggle) return;
  const focusInsideTray = Boolean(tray && document.activeElement && tray.contains(document.activeElement));
  actions.classList.toggle("open", isOpen);
  toggle.setAttribute("aria-expanded", String(isOpen));
  toggle.setAttribute("aria-label", isOpen ? "Close quick actions" : "Open quick actions");
  if (tray) {
    tray.inert = !isOpen;
    tray.setAttribute("aria-hidden", String(!isOpen));
  }
  if (!isOpen && (restoreFocus || focusInsideTray)) {
    toggle.focus();
  }
}

function currentFabPosition() {
  const pos = document.documentElement.dataset.fabPosition || readPreference("records-fab-position", "center");
  return supportedFabPositions.includes(pos) ? pos : "center";
}

function setFabPosition(position = currentFabPosition()) {
  const nextPosition = supportedFabPositions.includes(position) ? position : "center";
  document.documentElement.dataset.fabPosition = nextPosition;
  writePreference("records-fab-position", nextPosition);
  document.querySelectorAll("[data-fab-position-option]").forEach((button) => {
    const isActive = button.getAttribute("data-fab-position-option") === nextPosition;
    button.setAttribute("aria-pressed", String(isActive));
  });
}

function setMenuOpen(isOpen) {
  const menu = document.querySelector("[data-menu]");
  const menuToggle = document.querySelector("[data-menu-toggle]");
  const menuBackdrop = document.querySelector("[data-menu-backdrop]");
  if (!menu || !menuToggle) return;
  menu.classList.toggle("open", isOpen);
  menuToggle.setAttribute("aria-expanded", String(isOpen));
  if (menuBackdrop) {
    menuBackdrop.classList.toggle("open", isOpen);
  }
}

function closeSearchModal({ clear = false } = {}) {
  const modal = searchModal();
  const search = primarySearch();
  const results = searchResults();
  if (!modal) return;

  modal.classList.remove("open");
  modal.setAttribute("aria-hidden", "true");
  document.body.classList.remove("search-modal-open");

  if (clear && search) {
    search.value = "";
  }
  if (clear && results) {
    results.innerHTML = "";
  }
}

function openSearchModal({ selectQuery = true } = {}) {
  const modal = searchModal();
  const search = primarySearch();
  if (!modal || !search) return;

  const wasOpen = modal.classList.contains("open");
  modal.classList.add("open");
  modal.setAttribute("aria-hidden", "false");
  document.body.classList.add("search-modal-open");

  if (!wasOpen || document.activeElement !== search) {
    window.setTimeout(() => {
      search.focus();
      if (selectQuery) {
        search.select();
      }
      if (search.value.trim()) {
        search.dispatchEvent(new Event("input", { bubbles: true }));
      }
    }, 0);
  }
}

document.addEventListener("DOMContentLoaded", () => {
  const menuToggle = document.querySelector("[data-menu-toggle]");
  const menu = document.querySelector("[data-menu]");
  const menuBackdrop = document.querySelector("[data-menu-backdrop]");
  const search = primarySearch();

  setThemePreferences();
  setFabPosition();

  window.addEventListener("pageshow", (event) => {
    if (!event.persisted) return;
    setThemePreferences({
      mode: readPreference("records-color-mode", currentColorMode()),
      theme: readPreference("records-theme", currentTheme()),
    });
    setFabPosition(readPreference("records-fab-position", currentFabPosition()));
    setFloatingActionsOpen(false);
  });

  let suppressFabClickUntil = 0;

  const fabToggle = document.querySelector("[data-floating-actions-toggle]");
  if (fabToggle) {
    let dragState = null;

    const cleanupDrag = ({ commit = false } = {}) => {
      if (!dragState) return;
      const finished = dragState;
      dragState = null;
      window.removeEventListener("pointermove", handlePointerMove);
      window.removeEventListener("pointerup", handlePointerUp);
      window.removeEventListener("pointercancel", handlePointerCancel);
      const actions = floatingActions();
      if (!finished.moved || !actions) return;

      const centerX = finished.currentLeft + actions.offsetWidth / 2;
      const ratio = window.innerWidth > 0 ? centerX / window.innerWidth : 0.5;

      actions.style.left = "";
      actions.style.transform = "";
      actions.classList.remove("is-dragging");
      if (commit) {
        const nextPos = ratio < 0.34 ? "left" : ratio > 0.66 ? "right" : "center";
        setFabPosition(nextPos);
      }
      suppressFabClickUntil = Date.now() + 350;
    };

    const handlePointerMove = (event) => {
      if (!dragState || event.pointerId !== dragState.pointerId) return;
      if (event.pointerType === "mouse" && (event.buttons & 1) === 0) {
        cleanupDrag({ commit: false });
        return;
      }
      const dx = event.clientX - dragState.startX;
      const dy = event.clientY - dragState.startY;
      if (!dragState.moved) {
        if (Math.hypot(dx, dy) < 10) return;
        dragState.moved = true;
        suppressFabClickUntil = Date.now() + 350;
        setFloatingActionsOpen(false);
        const actions = floatingActions();
        if (actions) actions.classList.add("is-dragging");
      }
      const actions = floatingActions();
      if (!actions) return;
      const margin = 12;
      const maxLeft = Math.max(margin, window.innerWidth - actions.offsetWidth - margin);
      const clampedLeft = Math.min(maxLeft, Math.max(margin, dragState.startLeft + dx));
      dragState.currentLeft = clampedLeft;
      actions.style.left = `${clampedLeft}px`;
      actions.style.transform = "none";
    };

    const handlePointerUp = (event) => {
      if (!dragState || event.pointerId !== dragState.pointerId) return;
      cleanupDrag({ commit: true });
    };

    const handlePointerCancel = (event) => {
      if (!dragState || event.pointerId !== dragState.pointerId) return;
      cleanupDrag({ commit: false });
    };

    fabToggle.addEventListener("pointerdown", (event) => {
      if (dragState) return;
      if (event.pointerType === "mouse" && event.button !== 0) return;
      const actions = floatingActions();
      if (!actions) return;
      const rect = actions.getBoundingClientRect();
      dragState = {
        pointerId: event.pointerId,
        startX: event.clientX,
        startY: event.clientY,
        startLeft: rect.left,
        currentLeft: rect.left,
        moved: false,
      };
      try {
        fabToggle.setPointerCapture(event.pointerId);
      } catch {
        // Ignore capture errors on synthetic pointer events.
      }
      window.addEventListener("pointermove", handlePointerMove);
      window.addEventListener("pointerup", handlePointerUp);
      window.addEventListener("pointercancel", handlePointerCancel);
    });

    fabToggle.addEventListener("lostpointercapture", (event) => {
      if (!dragState || event.pointerId !== dragState.pointerId) return;
      cleanupDrag({ commit: false });
    });
  }

  if (menuToggle && menu) {
    menuToggle.addEventListener("click", () => {
      const opening = !menu.classList.contains("open");
      if (opening) setFloatingActionsOpen(false);
      setMenuOpen(opening);
    });

    if (menuBackdrop) {
      menuBackdrop.addEventListener("click", () => setMenuOpen(false));
    }

    menu.addEventListener("click", (event) => {
      const themeModeButton = event.target.closest("[data-theme-mode-option]");
      if (themeModeButton) {
        event.preventDefault();
        setThemePreferences({ mode: themeModeButton.getAttribute("data-theme-mode-option") });
        return;
      }

      const fabPositionButton = event.target.closest("[data-fab-position-option]");
      if (fabPositionButton) {
        event.preventDefault();
        setFabPosition(fabPositionButton.getAttribute("data-fab-position-option"));
        return;
      }

      const themeSchemeSelect = event.target.closest("[data-theme-scheme]");
      if (themeSchemeSelect) {
        return;
      }

      const searchLink = event.target.closest("[data-open-search]");
      if (searchLink) {
        event.preventDefault();
        setMenuOpen(false);
        setFloatingActionsOpen(false);
        openSearchModal();
        return;
      }
      if (event.target.closest("a, button")) {
        setMenuOpen(false);
      }
    });
  }

  document.querySelectorAll("[data-theme-scheme]").forEach((schemeSelect) => {
    schemeSelect.addEventListener("change", () => {
      setThemePreferences({ theme: schemeSelect.value });
    });
  });

  document.addEventListener("click", (event) => {
    const target = event.target;
    if (!(target instanceof Element)) return;

    const searchTrigger = target.closest("[data-open-search]");
    if (searchTrigger) {
      event.preventDefault();
      setMenuOpen(false);
      setFloatingActionsOpen(false);
      openSearchModal();
      return;
    }

    const floatingToggle = target.closest("[data-floating-actions-toggle]");
    if (floatingToggle) {
      event.preventDefault();
      if (Date.now() < suppressFabClickUntil) {
        suppressFabClickUntil = 0;
        return;
      }
      const actions = floatingActions();
      setFloatingActionsOpen(!actions || !actions.classList.contains("open"));
      return;
    }

    const fabPositionButton = target.closest("[data-fab-position-option]");
    if (fabPositionButton && !target.closest("[data-menu]")) {
      event.preventDefault();
      setFabPosition(fabPositionButton.getAttribute("data-fab-position-option"));
      return;
    }

    if (target.closest("[data-theme-scheme]")) {
      return;
    }

    const floatingAction = target.closest(".floating-action-item");
    if (floatingAction) {
      setFloatingActionsOpen(false);
      return;
    }

    const actions = floatingActions();
    if (actions && actions.classList.contains("open") && !target.closest("[data-floating-actions]")) {
      setFloatingActionsOpen(false);
    }

    if (target.closest("[data-close-search]")) {
      closeSearchModal({ clear: true });
      return;
    }

    const lookupResult = target.closest("[data-lookup-source-url]");
    if (lookupResult) {
      const sourceInput = document.querySelector("#source-url");
      const imageInput = document.querySelector("#image-url");
      const sourceUrl = lookupResult.getAttribute("data-lookup-source-url") || "";
      const imageUrl = lookupResult.getAttribute("data-lookup-image-url") || "";
      if (sourceInput) {
        sourceInput.value = sourceUrl;
        sourceInput.dispatchEvent(new Event("input", { bubbles: true }));
      }
      if (imageInput && imageUrl) {
        imageInput.value = imageUrl;
        imageInput.dispatchEvent(new Event("input", { bubbles: true }));
      }
    }
  });

  if (search) {
    search.addEventListener(
      "search",
      (event) => {
        const modal = searchModal();
        if (modal && modal.classList.contains("open") && !search.value.trim()) {
          event.stopPropagation();
          closeSearchModal({ clear: true });
        }
      },
      true
    );
  }
});

let pendingRefocus = null;

function syncSelectedSpine(entryId, { scroll = false } = {}) {
  const plank = document.querySelector(".shelf-plank");
  if (!plank) return;
  const id = entryId ? String(entryId) : "";
  let matched = null;
  plank.querySelectorAll("[data-spine]").forEach((spine) => {
    const isMatch = Boolean(id && spine.getAttribute("data-entry-id") === id);
    spine.classList.toggle("is-pulled", isMatch);
    spine.setAttribute("aria-pressed", String(isMatch));
    if (isMatch) {
      matched = spine;
    }
  });
  if (matched && scroll) {
    const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    matched.scrollIntoView({ inline: "center", block: "nearest", behavior: reduceMotion ? "auto" : "smooth" });
  }
}

function currentInspectedEntryId() {
  const card = document.querySelector("#spine-card [data-inspected-entry-id]");
  return card ? card.getAttribute("data-inspected-entry-id") || "" : "";
}

function spinePickId(detail) {
  if (detail === null || detail === undefined) return "";
  if (typeof detail === "object") {
    if ("value" in detail) return String(detail.value);
    if ("id" in detail) return String(detail.id);
    return "";
  }
  return String(detail);
}

document.addEventListener("htmx:beforeRequest", (event) => {
  const source = event.detail && event.detail.elt;
  if (!(source instanceof Element)) return;
  if (document.activeElement !== source) {
    pendingRefocus = null;
    return;
  }
  const refocusKey = source.getAttribute("data-refocus");
  if (refocusKey) {
    pendingRefocus = { type: "refocus", key: refocusKey };
  } else if (source.matches("[data-spine-more]")) {
    const plank = source.closest(".shelf-plank");
    const count = plank ? plank.querySelectorAll("[data-spine]").length : 0;
    pendingRefocus = { type: "spine-more", offset: count };
  } else {
    pendingRefocus = null;
  }
});

document.addEventListener("spine-pick", (event) => {
  const id = spinePickId(event.detail);
  if (!id || !/^\d+$/.test(id)) return;
  syncSelectedSpine(id, { scroll: true });
});

function isTypingTarget(element) {
  if (!(element instanceof Element)) return false;
  if (element.isContentEditable) return true;
  return Boolean(element.closest("input, textarea, select, [contenteditable='true']"));
}

document.addEventListener("htmx:afterSwap", (event) => {
  const target = event.target;
  if (!(target instanceof Element)) return;

  if (target.matches(".command-search-results")) {
    openSearchModal({ selectQuery: false });
    return;
  }

  if (target.id === "spine-card") {
    syncSelectedSpine(currentInspectedEntryId());
    return;
  }

  if (target.matches(".shelf-plank") || target.closest(".shelf-plank")) {
    syncSelectedSpine(currentInspectedEntryId());
  }
});

document.addEventListener("htmx:afterSettle", () => {
  if (document.querySelector(".shelf-plank")) {
    syncSelectedSpine(currentInspectedEntryId());
  }
  if (!pendingRefocus) return;
  const target = pendingRefocus;
  pendingRefocus = null;

  if (target.type === "refocus") {
    const button = document.querySelector(`[data-refocus="${target.key}"]`);
    if (button instanceof HTMLElement && !button.hasAttribute("disabled")) {
      button.focus();
    }
    return;
  }

  if (target.type === "spine-more") {
    const spines = document.querySelectorAll(".shelf-plank [data-spine]");
    const nextFocus = spines[target.offset] || document.querySelector("[data-spine-more]");
    if (nextFocus instanceof HTMLElement) {
      nextFocus.focus();
    }
  }
});

document.addEventListener("keydown", (event) => {
  const active = document.activeElement;
  const search = primarySearch();
  const modal = searchModal();
  const modalIsOpen = Boolean(modal && modal.classList.contains("open"));

  if (event.key === "Escape" && modalIsOpen) {
    event.preventDefault();
    event.stopPropagation();
    closeSearchModal({ clear: true });
    setFloatingActionsOpen(false);
    return;
  }

  if (event.key === "Escape") {
    const actions = floatingActions();
    const shouldRestoreFabFocus = Boolean(actions && actions.classList.contains("open") && active && actions.contains(active));
    setMenuOpen(false);
    setFloatingActionsOpen(false, { restoreFocus: shouldRestoreFabFocus });
  }

  const isCommandK = (event.metaKey || event.ctrlKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "k";
  const isSlash = event.key === "/" && !event.metaKey && !event.ctrlKey && !event.altKey;
  if ((isCommandK || isSlash) && !modalIsOpen && !isTypingTarget(active)) {
    event.preventDefault();
    setMenuOpen(false);
    setFloatingActionsOpen(false);
    openSearchModal();
    return;
  }

  if (event.key === "Enter" && active === search && modalIsOpen && search.value.trim()) {
    const link = firstResultLink();
    if (link) {
      event.preventDefault();
      link.click();
    }
  }
}, true);
