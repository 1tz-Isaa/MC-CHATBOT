// MChatbot chat bubble for another website (for example the school's homepage).
//
// Add one line to that website, using the address where web.py is reachable:
//   <script src="https://YOUR-CHATBOT-ADDRESS/static/widget.js" defer></script>
//
// It adds a round button in the bottom-right corner. Clicking it opens the
// chatbot in a small panel (the same page, opened as /?embed=1).
(function () {
  if (window.__askMcWidget) return; // the script was added twice
  window.__askMcWidget = true;

  const script = document.currentScript;
  const origin = new URL(script ? script.src : "/", location.href).origin;
  const NAVY = "#0b233f";
  const GOLD = "#c99700";

  const style = document.createElement("style");
  style.textContent = `
    .askmc-button {
      position: fixed; right: 20px; bottom: 20px; z-index: 2147483000;
      display: grid; place-items: center; width: 58px; height: 58px; padding: 0;
      border: 2px solid ${GOLD}; border-radius: 50%;
      background: ${NAVY}; color: #fff; cursor: pointer;
      box-shadow: 0 6px 20px rgb(0 0 0 / 25%); transition: transform 150ms;
    }
    .askmc-button:hover { background: #12345a; transform: scale(1.06); }
    .askmc-button:focus-visible { outline: 3px solid ${GOLD}; outline-offset: 3px; }
    .askmc-button svg { width: 26px; height: 26px; }
    .askmc-panel {
      position: fixed; right: 20px; bottom: 90px; z-index: 2147483000;
      width: 350px; height: min(520px, calc(100vh - 110px));
      border: 0; border-radius: 16px; background: ${NAVY};
      box-shadow: 0 12px 40px rgb(0 0 0 / 28%);
    }
    .askmc-panel[hidden] { display: none; }
    @media (max-width: 480px) {
      .askmc-panel { inset: 0; width: 100%; height: 100%; border-radius: 0; }
      .askmc-open .askmc-button { display: none; }
    }
  `;
  document.head.appendChild(style);

  const button = document.createElement("button");
  button.type = "button";
  button.className = "askmc-button";
  button.setAttribute("aria-expanded", "false");
  const ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" ' +
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">';
  const CHAT_ICON = ICON + '<path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z"/></svg>';
  const CLOSE_ICON = ICON + '<path d="M6 6l12 12M18 6L6 18"/></svg>';
  button.innerHTML = CHAT_ICON;
  button.setAttribute("aria-label", "Open MChatbot");

  let panel = null; // the chatbot loads only the first time it is opened

  function setOpen(open) {
    if (open && !panel) {
      panel = document.createElement("iframe");
      panel.className = "askmc-panel";
      panel.title = "MChatbot school assistant";
      panel.src = origin + "/?embed=1";
      document.body.appendChild(panel);
    }
    if (panel) panel.hidden = !open;
    button.setAttribute("aria-expanded", String(open));
    button.setAttribute("aria-label", open ? "Close MChatbot" : "Open MChatbot");
    button.innerHTML = open ? CLOSE_ICON : CHAT_ICON;
    document.documentElement.classList.toggle("askmc-open", open);
    if (open) panel.focus();
    else button.focus();
  }

  button.addEventListener("click", () => setOpen(!panel || panel.hidden));
  // The close button inside the chat box sends this message.
  window.addEventListener("message", (event) => {
    if (event.origin === origin && event.data && event.data.type === "mc-chat-close") setOpen(false);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && panel && !panel.hidden) setOpen(false);
  });

  document.body.appendChild(button);
})();
