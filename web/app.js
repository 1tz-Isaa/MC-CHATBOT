// Chat page logic. No libraries: just fetch() and the DOM.
//
// The server (web.py) answers POST /api/chat with one JSON object per line:
//   {"type": "status",  "text": "Searching school records…"}
//   {"type": "notice",  "text": "..."}          extra information to show
//   {"type": "token",   "text": "next words"}   a piece of the answer
//   {"type": "sources", "sources": [...]}       the records the answer used
//   {"type": "error",   "text": "..."}
//   {"type": "done"}
//
// Opened as /?embed=1 (by widget.js on another website) the page becomes a
// compact chat box with a close button.

const EMBEDDED = new URLSearchParams(location.search).has("embed");
if (EMBEDDED) document.documentElement.classList.add("embed");

const chat = document.getElementById("chat");
const suggestions = document.querySelector(".suggestions");
const messages = document.getElementById("messages");
const form = document.getElementById("composer");
const input = document.getElementById("question");
const sendButton = document.getElementById("send");

let controller = null; // set while an answer is streaming, so Stop can cancel it

// ---------- Sign-in (only when the server has a password set) ----------

const loginScreen = document.getElementById("login");
const loginForm = document.getElementById("login-form");
const passwordInput = document.getElementById("password");
const loginError = document.getElementById("login-error");

class SignInNeeded extends Error {}

function showLogin() {
  loginScreen.hidden = false;
  passwordInput.focus();
}

// fetch() for our own /api/ routes: shows the sign-in screen when needed.
async function api(path, options = {}) {
  const response = await fetch(path, options);
  if (response.status === 401) {
    showLogin();
    throw new SignInNeeded();
  }
  return response;
}

loginForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  loginError.textContent = "";
  const button = loginForm.querySelector("button");
  button.disabled = true;
  try {
    const response = await fetch("/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: passwordInput.value }),
    });
    if (!response.ok) {
      loginError.textContent = (await response.json()).detail || "Could not sign in.";
      return;
    }
    passwordInput.value = "";
    loginScreen.hidden = true;
    loadStatus();
    input.focus();
  } catch {
    loginError.textContent = "Could not reach the chatbot. Is web.py still running?";
  } finally {
    button.disabled = false;
  }
});

async function checkSession() {
  try {
    const data = await (await fetch("/api/session")).json();
    if (data.login_required && !data.signed_in) showLogin();
    else loadStatus();
  } catch {
    loadStatus(); // shows the "could not load" state
  }
}

// ---------- Small helpers ----------

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function link(url, text) {
  const a = el("a", "", text);
  a.href = url;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  return a;
}

// Follow a streaming answer only while the reader is already at the bottom,
// so scrolling up to reread something is not interrupted.
let followAnswer = true;
chat.addEventListener("scroll", () => {
  followAnswer = chat.scrollHeight - chat.scrollTop - chat.clientHeight < 80;
});

function scrollToBottom(force = false) {
  if (force) followAnswer = true;
  if (followAnswer) chat.scrollTop = chat.scrollHeight;
}

// ---------- Turning answer text into safe page elements ----------
//
// Answers are never inserted as HTML. Each piece becomes a text node or an
// element we create ourselves, so text from the model or from school records
// cannot inject markup into the page.

// Matches, in order: [label](https://link), a bare https://link, **bold**, [3]
const INLINE = /\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<>"\]]+)|\*\*([^*\n]+)\*\*|\[(\d+)\]/g;

function appendInline(parent, text, sources) {
  let position = 0;
  for (const match of text.matchAll(INLINE)) {
    parent.append(text.slice(position, match.index));
    position = match.index + match[0].length;
    const [whole, label, labelUrl, bareUrl, bold, citation] = match;
    if (labelUrl) {
      parent.append(link(labelUrl, label));
    } else if (bareUrl) {
      // Keep sentence punctuation out of the link.
      const url = bareUrl.replace(/[.,;:!?)]+$/, "");
      parent.append(link(url, url), bareUrl.slice(url.length));
    } else if (bold) {
      parent.append(el("strong", "", bold));
    } else {
      const source = sources.find((item) => item.number === Number(citation));
      if (source && source.url) {
        const a = link(source.url, citation);
        a.className = "cite";
        a.title = source.source;
        parent.append(a);
      } else if (source) {
        const chip = el("span", "cite", citation);
        chip.title = source.source;
        parent.append(chip);
      } else {
        parent.append(whole);
      }
    }
  }
  parent.append(text.slice(position));
}

function renderAnswer(container, text, sources) {
  container.replaceChildren();
  let list = null;
  let paragraph = null;
  for (const line of text.split("\n")) {
    const bullet = line.match(/^\s*[-*•]\s+(.*)$/);
    if (bullet) {
      if (!list) list = container.appendChild(el("ul"));
      appendInline(list.appendChild(el("li")), bullet[1], sources);
      paragraph = null;
    } else if (!line.trim()) {
      list = null;
      paragraph = null;
    } else {
      list = null;
      if (paragraph) paragraph.append(el("br"));
      else paragraph = container.appendChild(el("p"));
      appendInline(paragraph, line, sources);
    }
  }
}

function renderSources(container, sources) {
  container.replaceChildren();
  if (!sources.length) return;
  // Folded away by default so answers stay short; one click shows them.
  const box = container.appendChild(el("details"));
  box.append(el("summary", "", `Sources (${sources.length})`));
  const list = box.appendChild(el("ol"));
  for (const source of sources) {
    const item = list.appendChild(el("li"));
    item.append(el("span", "cite", String(source.number)));
    const detail = item.appendChild(el("span"));
    const name = source.source.replace(/^database\//, "").replace(/\.csv$/, "");
    detail.append(source.url ? link(source.url, name) : name);
    const extra = [];
    if (source.row) extra.push(`row ${source.row}`);
    extra.push(...source.notes);
    if (extra.length) detail.append(" ", el("small", "", `(${extra.join("; ")})`));
  }
}

// ---------- Feedback: thumbs up/down and "report wrong info" ----------

function button(className, text, label) {
  const node = el("button", className, text);
  node.type = "button";
  if (label) node.setAttribute("aria-label", label);
  return node;
}

function addFeedback(bubble, question, answerText, sources) {
  const bar = bubble.appendChild(el("div", "feedback"));
  bar.append(el("span", "feedback-label", "Was this helpful?"));
  const up = bar.appendChild(button("fb", "", "Helpful"));
  up.innerHTML = THUMB_ICON;
  const down = bar.appendChild(button("fb", "", "Not helpful"));
  down.innerHTML = THUMB_ICON.replace("<svg ", '<svg style="transform: scaleY(-1)" ');
  const report = bar.appendChild(button("fb fb-report", "Report wrong info"));

  const form = bubble.appendChild(el("form", "feedback-form"));
  form.hidden = true;
  const note = form.appendChild(el("textarea"));
  note.rows = 2;
  note.maxLength = 2000;
  note.setAttribute("aria-label", "Details (optional)");
  const actions = form.appendChild(el("div", "feedback-actions"));
  const send = actions.appendChild(el("button", "fb fb-send", "Send"));
  send.type = "submit";
  const cancel = actions.appendChild(button("fb", "Cancel"));
  const result = bubble.appendChild(el("p", "feedback-result"));
  result.setAttribute("role", "status");

  let rating = null;
  function open(kind, placeholder) {
    rating = kind;
    note.placeholder = placeholder;
    form.hidden = false;
    note.focus({ preventScroll: true });
    form.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  async function submit(kind, text) {
    for (const node of [...bar.querySelectorAll("button"), send, cancel]) node.disabled = true;
    try {
      const response = await api("/api/feedback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          rating: kind, question, answer: answerText, note: text,
          sources: sources.map(({ number, source, row }) => ({ number, source, row })),
        }),
      });
      if (!response.ok) throw new Error();
      bar.remove();
      form.remove();
      result.textContent = (await response.json()).message;
    } catch (error) {
      result.textContent = error instanceof SignInNeeded
        ? "Please sign in, then send it again." : "Could not send the feedback. Please try again.";
      for (const node of [...bar.querySelectorAll("button"), send, cancel]) node.disabled = false;
    }
  }

  up.addEventListener("click", () => submit("up", ""));
  down.addEventListener("click", () => open("down", "What would have been more helpful? (optional)"));
  report.addEventListener("click", () => open("report", "What information is wrong? (optional)"));
  cancel.addEventListener("click", () => { form.hidden = true; });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    submit(rating, note.value.trim());
  });
}

// ---------- Asking a question ----------

const ICON = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" ' +
  'stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">';
const SEND_ICON = ICON + '<path d="M12 19V5M5 12l7-7 7 7"/></svg>';
const STOP_ICON = ICON.replace('fill="none"', 'fill="currentColor"') + '<rect x="7" y="7" width="10" height="10" rx="1.5"/></svg>';

const THUMB_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" ' +
  'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' +
  '<path d="M7 10v11H4V10h3zm0 0 4-7a2 2 0 0 1 2.9 2.2L13 9h5.6a2 2 0 0 1 2 2.4l-1.5 7.6A2.5 2.5 0 0 1 16.6 21H7"/></svg>';

function setBusy(busy) {
  sendButton.innerHTML = busy ? STOP_ICON : SEND_ICON;
  sendButton.setAttribute("aria-label", busy ? "Stop the answer" : "Send");
  sendButton.classList.toggle("stop", busy);
}
setBusy(false);

async function ask(question) {
  suggestions.hidden = true; // the greeting stays as the first message
  newChatButton.hidden = false;
  messages.append(el("div", "message user", question));

  const row = messages.appendChild(el("div", "bot-row"));
  row.appendChild(el("div", "avatar", "MC")).setAttribute("aria-hidden", "true");
  const bubble = row.appendChild(el("div", "message bot"));
  const working = bubble.appendChild(el("div", "working", "Thinking"));
  const notices = bubble.appendChild(el("div"));
  const answer = bubble.appendChild(el("div", "answer"));
  const sourceBox = bubble.appendChild(el("div", "sources"));
  sourceBox.hidden = true;
  scrollToBottom(true);

  let text = "";
  let sources = [];
  let failed = false;

  function handle(event) {
    if (event.type === "status") {
      working.textContent = event.text.replace(/…$/, "");
    } else if (event.type === "notice") {
      notices.append(el("p", "notice", event.text));
    } else if (event.type === "token") {
      working.hidden = true;
      text += event.text;
      renderAnswer(answer, text, sources);
    } else if (event.type === "sources") {
      sources = event.sources;
      renderAnswer(answer, text, sources); // now [1] markers can become links
      renderSources(sourceBox, sources);
      sourceBox.hidden = false;
    } else if (event.type === "error") {
      failed = true;
      working.hidden = true;
      notices.append(el("p", "error", event.text));
    }
    scrollToBottom();
  }

  controller = new AbortController();
  setBusy(true);
  try {
    const response = await api("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question }),
      signal: controller.signal,
    });
    if (!response.ok) throw new Error(`Server replied ${response.status}`);

    // Read the response as it arrives and handle each complete line.
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop(); // the last piece may be an incomplete line
      for (const line of lines) {
        if (line.trim()) handle(JSON.parse(line));
      }
    }
  } catch (error) {
    failed = true;
    const stopped = error.name === "AbortError";
    notices.append(el("p", stopped ? "notice" : "error",
      stopped ? "Answer stopped." : error instanceof SignInNeeded
        ? "Please sign in, then ask again." : "Could not reach MChatbot. Check that web.py is running, then ask again."));
  } finally {
    working.hidden = true;
    controller = null;
    setBusy(false);
    if (text.trim() && !failed) addFeedback(bubble, question, text, sources);
    scrollToBottom();
    input.focus();
  }
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  if (controller) {
    controller.abort(); // the button says "Stop" while an answer is streaming
    return;
  }
  const question = input.value.trim();
  if (!question) return;
  input.value = "";
  input.style.height = "auto";
  ask(question);
});

// Enter sends; Shift+Enter makes a new line.
input.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    if (!controller) form.requestSubmit();
  }
});

// Grow the box with the text, up to the max-height in styles.css.
input.addEventListener("input", () => {
  input.style.height = "auto";
  input.style.height = `${input.scrollHeight}px`;
});

// ---------- New chat ----------

const newChatButton = document.getElementById("new-chat");
newChatButton.addEventListener("click", () => {
  if (controller) controller.abort();
  messages.replaceChildren();
  suggestions.hidden = false;
  newChatButton.hidden = true;
  chat.scrollTop = 0;
  input.value = "";
  input.style.height = "auto";
  input.focus();
});

for (const chip of document.querySelectorAll(".chip")) {
  chip.addEventListener("click", () => {
    if (!controller) ask(chip.textContent.trim());
  });
}

// ---------- Data status (like /status and /sync in the terminal) ----------

const statusDot = document.getElementById("status-dot");
const statusList = document.getElementById("status-list");
const syncButton = document.getElementById("sync-button");
const syncNote = document.getElementById("sync-note");

// Outlook is optional, so "not configured" is not a problem worth a warning.
const LEVELS = { ready: "ok", config_missing: "", stale: "warn", unavailable: "warn" };
const NAMES = { sports: "Athletics calendar", outlook: "Outlook news" };

function formatTime(value) {
  const date = value ? new Date(value) : null;
  return date && !Number.isNaN(date.getTime())
    ? date.toLocaleString([], { dateStyle: "medium", timeStyle: "short" })
    : "not yet";
}

async function loadStatus() {
  try {
    const response = await api("/api/status");
    if (!response.ok) throw new Error();
    const data = await response.json();
    const levels = [];
    statusList.replaceChildren();
    for (const [key, item] of Object.entries(data)) {
      const level = item.status in LEVELS ? LEVELS[item.status] : "bad";
      levels.push(level);
      const row = statusList.appendChild(el("li"));
      row.append(el("span", `dot ${level}`), el("strong", "", NAMES[key] || key));
      row.append(el("small", "", item.message));
      row.append(el("small", "", `Last updated: ${formatTime(item.last_success)}`));
    }
    const overall = levels.includes("bad") ? "bad" : levels.includes("warn") ? "warn" : "ok";
    statusDot.className = `dot ${overall}`;
  } catch (error) {
    if (error instanceof SignInNeeded) return;
    statusDot.className = "dot bad";
    statusList.replaceChildren(el("li", "", "Could not load the data status."));
  }
}

syncButton.addEventListener("click", async () => {
  syncButton.disabled = true;
  try {
    const response = await api("/api/sync", { method: "POST" });
    syncNote.textContent = (await response.json()).message;
    setTimeout(loadStatus, 5000); // give the background refresh a moment
  } catch {
    syncNote.textContent = "Could not start a refresh.";
  } finally {
    syncButton.disabled = false;
  }
});

// Refresh whenever the panel is opened, and once a minute.
document.getElementById("status").addEventListener("toggle", (event) => {
  if (event.target.open) loadStatus();
});
checkSession();
setInterval(() => { if (loginScreen.hidden) loadStatus(); }, 60000);

// In the pop-up chat box, the close button asks the website around it to
// hide the box. Only widget.js on the parent page listens for this.
if (EMBEDDED) {
  document.getElementById("close-chat").addEventListener("click", () => {
    window.parent.postMessage({ type: "mc-chat-close" }, "*");
  });
}
