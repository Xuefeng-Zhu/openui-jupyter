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

export default {
  render({ el }) {
    const doc = el.ownerDocument;
    const listeners = new AbortController();
    let root;
    let focused;
    let detachedAt = null;
    const observer = new MutationObserver(records => {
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
      observer.observe(root, { childList: true, subtree: true });
    }

    const attachment = new MutationObserver(start);
    attachment.observe(doc, { childList: true, subtree: true });
    start();
    return () => {
      attachment.disconnect();
      observer.disconnect();
      listeners.abort();
    };
  },
};
