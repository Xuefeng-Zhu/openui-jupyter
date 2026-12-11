const widgetPrefix = "openui-model-";
const focusable = "a[href], button, input, select, textarea, [tabindex], [contenteditable=true]";

function focusKey(root, element) {
  for (let parent = element; parent && parent !== root; parent = parent.parentElement) {
    const model = [...parent.classList].find(name => name.startsWith(widgetPrefix));
    if (model) {
      const peers = [...parent.querySelectorAll(focusable)];
      const index = parent === element ? -1 : peers.indexOf(element);
      return { model, index, element, href: element.getAttribute("href") };
    }
  }
  return null;
}

function restoreFocus(root, key) {
  const owner = root.querySelector(`.${CSS.escape(key.model)}`);
  const element = key.index === -1 ? owner : owner?.querySelectorAll(focusable)[key.index];
  if (element && element.getAttribute("href") === key.href && !element.disabled) {
    element.focus({ preventScroll: true });
    return root.ownerDocument.activeElement === element;
  }
  return false;
}

function modalController(root, signal) {
  const doc = root.ownerDocument;
  const inertSiblings = new Set();
  let active;
  let opener;
  let needsFocus = false;

  function closeButton() {
    return active?.querySelector("button.openui-modal-close, .openui-modal-close button");
  }

  function deactivate() {
    if (typeof active?.hidePopover === "function" && active.matches(":popover-open")) {
      active.hidePopover();
    }
    for (const sibling of inertSiblings) sibling.inert = false;
    inertSiblings.clear();
  }

  function sync() {
    const candidate = [...root.querySelectorAll(".openui-modal-open")].at(-1);
    const title = candidate?.querySelector(".openui-modal-title");
    if (candidate && !title) return;
    if (candidate === active) {
      if (title) {
        active.setAttribute("aria-label", title.textContent.trim());
        focusDialog();
      }
      return;
    }
    if (!active && candidate) {
      const element = doc.activeElement;
      opener = { element, key: root.contains(element) ? focusKey(root, element) : null };
    }
    deactivate();
    active = candidate;
    needsFocus = Boolean(active);
    if (!active) {
      if (opener?.element?.isConnected) opener.element.focus({ preventScroll: true });
      else if (opener?.key) restoreFocus(root, opener.key);
      opener = null;
      return;
    }

    active.setAttribute("role", "dialog");
    active.setAttribute("aria-modal", "true");
    active.setAttribute("aria-label", title.textContent.trim());
    active.tabIndex = -1;
    if (typeof active.showPopover === "function") {
      active.setAttribute("popover", "manual");
      active.showPopover();
    }
    for (let node = active; node.parentElement && node !== doc.body; node = node.parentElement) {
      for (const sibling of node.parentElement.children) {
        if (sibling !== node && sibling instanceof HTMLElement && !sibling.inert) {
          sibling.inert = true;
          inertSiblings.add(sibling);
        }
      }
    }
    focusDialog();
  }

  function focusDialog() {
    if (needsFocus && active?.getClientRects().length) {
      active.focus({ preventScroll: true });
      needsFocus = doc.activeElement !== active;
    }
  }

  const options = { capture: true, signal };
  doc.addEventListener("keydown", event => {
    if (!active) return;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      closeButton()?.click();
    } else if (event.key === "Tab") {
      const controls = [...active.querySelectorAll(focusable)].filter(element =>
        element.tabIndex >= 0 && !element.disabled && element.getClientRects().length
      );
      const index = controls.indexOf(doc.activeElement);
      const next = index + (event.shiftKey ? -1 : 1);
      if (index < 0 || next < 0 || next >= controls.length) {
        event.preventDefault();
        const target = (event.shiftKey ? controls.at(-1) : controls[0]) ?? active;
        target.focus();
      }
      event.stopPropagation();
    }
  }, options);
  doc.addEventListener("pointerdown", event => {
    if (!active) return;
    const { left, top, right, bottom } = active.getBoundingClientRect();
    if (event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom) {
      event.preventDefault();
      closeButton()?.click();
    }
  }, options);
  return { sync, deactivate };
}

export default {
  render({ el, model }) {
    const doc = el.ownerDocument;
    const listeners = new AbortController();
    let root;
    let focused;
    let detachedAt = null;
    let modal;
    const colorPreference = doc.defaultView.matchMedia("(prefers-color-scheme: dark)");
    function syncTheme() {
      const scheme = doc.defaultView.getComputedStyle(root).colorScheme;
      const dark = scheme === "dark" || (scheme !== "light" && colorPreference.matches);
      if (model.get("dark") !== dark) {
        model.set("dark", dark);
        model.save_changes();
      }
    }
    const themeObserver = new MutationObserver(syncTheme);
    const observer = new MutationObserver(records => {
      modal.sync();
      if (!focused) return;
      if (records.some(record => [...record.removedNodes].some(
        node => node.contains(focused.element)
      ))) {
        detachedAt ??= performance.now();
      }
      if (detachedAt === null) return;
      if (performance.now() - detachedAt > 500) {
        focused = null;
        detachedAt = null;
      } else if (doc.activeElement === doc.body && restoreFocus(root, focused)) {
        detachedAt = null;
      }
    });

    function start() {
      root = el.closest(".openui-renderer");
      if (!root) return;
      attachment.disconnect();
      const options = { capture: true, signal: listeners.signal };
      doc.addEventListener("focusin", event => {
        focused = root.contains(event.target) ? focusKey(root, event.target) : null;
        detachedAt = null;
      }, options);
      doc.addEventListener("pointerdown", event => {
        if (!focused?.element.contains(event.target)) focused = null;
      }, options);
      modal = modalController(root, listeners.signal);
      for (let node = root; node; node = node.parentElement) {
        themeObserver.observe(node, { attributes: true, attributeFilter: ["class", "data-jp-theme-light"] });
      }
      colorPreference.addEventListener("change", syncTheme, { signal: listeners.signal });
      syncTheme();
      observer.observe(root, {
        childList: true, subtree: true, attributes: true, attributeFilter: ["class", "style"],
      });
      modal.sync();
    }

    const attachment = new MutationObserver(start);
    attachment.observe(doc, { childList: true, subtree: true });
    start();
    return () => {
      attachment.disconnect();
      observer.disconnect();
      themeObserver.disconnect();
      modal?.deactivate();
      listeners.abort();
    };
  },
};
