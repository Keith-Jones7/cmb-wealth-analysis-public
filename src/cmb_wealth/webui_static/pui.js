(() => {
  "use strict";

  const THEME_KEY = "personal-webui-theme";
  const THEMES = ["system", "dark", "light"];
  const FOCUSABLE = [
    "button:not([disabled])",
    "a[href]",
    "input:not([disabled])",
    "select:not([disabled])",
    "textarea:not([disabled])",
    "[tabindex]:not([tabindex='-1'])",
  ].join(",");

  function storedTheme() {
    try {
      const value = window.localStorage.getItem(THEME_KEY);
      return THEMES.includes(value) ? value : "system";
    } catch (_error) {
      return "system";
    }
  }

  function syncThemeMenu(value) {
    document.querySelectorAll("[data-pui-theme]").forEach((item) => {
      item.setAttribute("aria-checked", String(item.dataset.puiTheme === value));
    });
    document.querySelectorAll("[data-pui-theme-trigger]").forEach((button) => {
      button.dataset.theme = value;
      button.setAttribute("aria-label", `外观：${value}；打开主题菜单`);
    });
  }

  function applyTheme(value) {
    const selected = THEMES.includes(value) ? value : "system";
    try {
      if (selected === "system") {
        document.documentElement.removeAttribute("data-theme");
        window.localStorage.removeItem(THEME_KEY);
      } else {
        document.documentElement.dataset.theme = selected;
        window.localStorage.setItem(THEME_KEY, selected);
      }
    } catch (_error) {
      document.documentElement.removeAttribute("data-theme");
    }
    syncThemeMenu(selected);
  }

  function preferenceFallbacks() {
    if (window.matchMedia?.("(prefers-reduced-transparency: reduce)").matches) {
      document.documentElement.dataset.puiTransparency = "reduced";
    }
    if (window.matchMedia?.("(prefers-contrast: more)").matches) {
      document.documentElement.dataset.puiContrast = "more";
    }
  }

  function closeMenu(menu, { restoreFocus = true } = {}) {
    if (!menu || menu.hidden) return;
    menu.hidden = true;
    const trigger = document.querySelector(`[aria-controls="${CSS.escape(menu.id)}"]`);
    trigger?.setAttribute("aria-expanded", "false");
    if (restoreFocus) trigger?.focus({ preventScroll: true });
  }

  function closeAllMenus(except = null, options = {}) {
    document.querySelectorAll("[data-pui-menu]").forEach((menu) => {
      if (menu !== except) closeMenu(menu, options);
    });
  }

  function openMenu(trigger, menu) {
    closeAllMenus(menu, { restoreFocus: false });
    menu.hidden = false;
    const triggerRect = trigger.getBoundingClientRect();
    const menuWidth = menu.getBoundingClientRect().width || 190;
    const left = Math.min(
      window.innerWidth - menuWidth - 8,
      Math.max(8, triggerRect.right - menuWidth),
    );
    menu.style.setProperty("--pui-popover-top", `${triggerRect.bottom + 8}px`);
    menu.style.setProperty("--pui-popover-left", `${left}px`);
    menu.style.setProperty(
      "--pui-popover-origin-x",
      `${Math.min(menuWidth - 12, Math.max(12, triggerRect.left + triggerRect.width / 2 - left))}px`,
    );
    trigger.setAttribute("aria-expanded", "true");
    window.requestAnimationFrame(() => {
      const selected = menu.querySelector('[aria-checked="true"]');
      (selected || menu.querySelector(FOCUSABLE))?.focus({ preventScroll: true });
    });
  }

  function activateSegment(group, button, { focus = false } = {}) {
    const buttons = [...group.querySelectorAll("[data-pui-panel-target]")];
    const index = buttons.indexOf(button);
    if (index < 0) return;
    group.style.setProperty("--segment-count", String(buttons.length));
    group.style.setProperty("--segment-index", String(index));
    buttons.forEach((candidate) => {
      const active = candidate === button;
      candidate.setAttribute("aria-pressed", String(active));
      candidate.tabIndex = active ? 0 : -1;
      const panel = document.getElementById(candidate.dataset.puiPanelTarget || "");
      if (panel) panel.setAttribute("aria-hidden", String(!active));
    });
    if (focus) button.focus({ preventScroll: true });
  }

  function initSegmentedControls() {
    document.querySelectorAll("[data-pui-segmented]").forEach((group) => {
      const buttons = [...group.querySelectorAll("[data-pui-panel-target]")];
      const selected = buttons.find((button) => button.getAttribute("aria-pressed") === "true");
      if (buttons.length) activateSegment(group, selected || buttons[0]);
      buttons.forEach((button) => {
        button.addEventListener("click", () => activateSegment(group, button));
        button.addEventListener("keydown", (event) => {
          const current = buttons.indexOf(button);
          let next = current;
          if (event.key === "ArrowRight" || event.key === "ArrowDown") next = (current + 1) % buttons.length;
          if (event.key === "ArrowLeft" || event.key === "ArrowUp") next = (current - 1 + buttons.length) % buttons.length;
          if (event.key === "Home") next = 0;
          if (event.key === "End") next = buttons.length - 1;
          if (next !== current) {
            event.preventDefault();
            activateSegment(group, buttons[next], { focus: true });
          }
        });
      });
    });
  }

  function sheetIsReducedMotion() {
    return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
  }

  function finishSheetClose(layer) {
    layer.hidden = true;
    layer.setAttribute("aria-hidden", "true");
    document.body.removeAttribute("data-pui-scroll-lock");
    const opener = layer._puiOpener;
    opener?.setAttribute("aria-expanded", "false");
    opener?.focus({ preventScroll: true });
    layer._puiOpener = null;
  }

  function closeSheet(layer) {
    if (!layer || layer.hidden) return;
    window.clearTimeout(layer._puiCloseTimer);
    layer.dataset.state = "closing";
    layer._puiCloseTimer = window.setTimeout(
      () => finishSheetClose(layer),
      sheetIsReducedMotion() ? 90 : 290,
    );
  }

  function openSheet(opener, layer) {
    window.clearTimeout(layer._puiCloseTimer);
    layer._puiOpener = opener;
    layer.hidden = false;
    layer.dataset.state = "opening";
    layer.setAttribute("aria-hidden", "false");
    document.body.dataset.puiScrollLock = "true";
    opener.setAttribute("aria-expanded", "true");
    window.requestAnimationFrame(() => {
      layer.dataset.state = "open";
      window.requestAnimationFrame(() => {
        (layer.querySelector("[autofocus]") || layer.querySelector(FOCUSABLE))?.focus({
          preventScroll: true,
        });
      });
    });
  }

  function trapSheetFocus(event, layer) {
    if (event.key !== "Tab") return;
    const focusable = [...layer.querySelectorAll(FOCUSABLE)].filter(
      (element) => element.getClientRects().length > 0,
    );
    if (!focusable.length) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  function initMenusAndSheets() {
    document.querySelectorAll("[data-pui-menu-trigger]").forEach((trigger) => {
      const menu = document.getElementById(trigger.getAttribute("aria-controls") || "");
      if (!menu) return;
      trigger.addEventListener("click", () => {
        if (menu.hidden) openMenu(trigger, menu);
        else closeMenu(menu);
      });
    });

    document.querySelectorAll("[data-pui-theme]").forEach((item) => {
      item.addEventListener("click", () => {
        applyTheme(item.dataset.puiTheme || "system");
        closeMenu(item.closest("[data-pui-menu]"));
      });
    });

    document.querySelectorAll("[data-pui-open-sheet]").forEach((opener) => {
      const layer = document.getElementById(opener.dataset.puiOpenSheet || "");
      if (!layer) return;
      opener.addEventListener("click", () => openSheet(opener, layer));
    });

    document.querySelectorAll("[data-pui-sheet]").forEach((layer) => {
      layer.querySelectorAll("[data-pui-close-sheet]").forEach((button) => {
        button.addEventListener("click", () => closeSheet(layer));
      });
      layer.addEventListener("keydown", (event) => trapSheetFocus(event, layer));
    });

    document.addEventListener("pointerdown", (event) => {
      document.querySelectorAll("[data-pui-menu]:not([hidden])").forEach((menu) => {
        const trigger = document.querySelector(`[aria-controls="${CSS.escape(menu.id)}"]`);
        if (!menu.contains(event.target) && !trigger?.contains(event.target)) {
          closeMenu(menu, { restoreFocus: false });
        }
      });
    });

    document.addEventListener("keydown", (event) => {
      if (event.key !== "Escape") return;
      const openSheetLayer = document.querySelector("[data-pui-sheet]:not([hidden])");
      if (openSheetLayer) {
        event.preventDefault();
        closeSheet(openSheetLayer);
        return;
      }
      const openMenuElement = document.querySelector("[data-pui-menu]:not([hidden])");
      if (openMenuElement) {
        event.preventDefault();
        closeMenu(openMenuElement);
      }
    });
  }

  preferenceFallbacks();
  applyTheme(storedTheme());
  initSegmentedControls();
  initMenusAndSheets();
})();
