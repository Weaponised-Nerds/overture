// Overture setup assistant for the Home Assistant frontend (also inside the Companion app).
//
// Loaded on every page by the Overture integration. It adds an "Overture Assistant" tab on the right edge
// that opens a chat drawer, and defines <overture-agent-panel> for the full-page sidebar
// panel. Both talk to the agent over Home Assistant's own websocket (overture/agent/*), so
// the chat runs as the signed-in person and needs no other login. Admins only.

const MAX_SIDE = 1568; // the longest edge the model uses; bigger photos only cost upload time
const STYLE = `
  :host { all: initial; font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif); }
  .chat { display: flex; flex-direction: column; height: 100%; background: var(--card-background-color, #fff);
    color: var(--primary-text-color, #212121); box-sizing: border-box; }
  header { display: flex; align-items: center; gap: 8px; padding: 12px 16px; border-bottom: 1px solid var(--divider-color, #e0e0e0); }
  header h2 { flex: 1; margin: 0; font-size: 18px; font-weight: 500; }
  header button { background: none; border: 0; color: var(--secondary-text-color, #727272); font-size: 14px; cursor: pointer; padding: 6px; }
  .plan { padding: 6px 16px; font-size: 13px; color: var(--secondary-text-color, #727272); border-bottom: 1px solid var(--divider-color, #e0e0e0); }
  .plan[hidden] { display: none; }
  .plan b { color: var(--primary-color, #03a9f4); font-weight: 500; }
  .plan .link { background: none; border: 0; padding: 0; font: inherit; color: var(--primary-color, #03a9f4); cursor: pointer; text-decoration: underline; }
  .remote { padding: 12px 16px; border-bottom: 1px solid var(--divider-color, #e0e0e0); font-size: 14px; line-height: 1.45;
    display: flex; flex-direction: column; gap: 8px; }
  .remote[hidden] { display: none; }
  .remote h3 { margin: 0; font-size: 15px; font-weight: 500; }
  .remote p { margin: 0; color: var(--secondary-text-color, #727272); }
  .remote a { color: var(--primary-color, #03a9f4); word-break: break-all; }
  .remote .qr svg { width: 160px; height: 160px; }
  .remote ul { margin: 0; padding-left: 18px; }
  .remote .row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  .remote label { display: flex; gap: 6px; align-items: center; }
  .log { flex: 1; overflow-y: auto; padding: 16px; display: flex; flex-direction: column; gap: 10px; }
  .msg { max-width: 85%; padding: 10px 12px; border-radius: 12px; line-height: 1.45; font-size: 15px; white-space: pre-wrap; word-wrap: break-word; }
  .user { align-self: flex-end; background: var(--primary-color, #03a9f4); color: var(--text-primary-color, #fff); }
  .assistant { align-self: flex-start; background: var(--secondary-background-color, #f2f2f2); }
  .note { align-self: center; font-size: 13px; color: var(--secondary-text-color, #727272); }
  .error { align-self: center; font-size: 14px; color: var(--error-color, #db4437); text-align: center; }
  .start { align-self: center; margin-top: 4px; }
  .presets { display: flex; flex-wrap: wrap; gap: 6px; padding: 8px 12px 0; }
  .presets[hidden] { display: none; }
  .chip { flex: none; height: 32px; padding: 0 12px; border-radius: 16px; font: inherit; font-size: 13px; cursor: pointer;
    border: 1px solid var(--divider-color, #ccc); background: var(--card-background-color, #fff); color: var(--primary-text-color, #212121); }
  .chip.missing { border-color: var(--primary-color, #03a9f4); color: var(--primary-color, #03a9f4); }
  .chip:disabled { opacity: 0.5; cursor: default; }
  form { display: flex; gap: 8px; align-items: flex-end; padding: 12px; border-top: 1px solid var(--divider-color, #e0e0e0);
    padding-bottom: calc(12px + env(safe-area-inset-bottom, 0px)); }
  textarea { flex: 1; resize: none; min-height: 40px; max-height: 120px; padding: 10px; border-radius: 10px; font: inherit; font-size: 15px;
    border: 1px solid var(--divider-color, #ccc); background: var(--card-background-color, #fff); color: inherit; box-sizing: border-box; }
  .btn { height: 40px; min-width: 40px; border-radius: 20px; border: 0; padding: 0 14px; font: inherit; font-size: 15px; cursor: pointer;
    background: var(--primary-color, #03a9f4); color: var(--text-primary-color, #fff); }
  .btn.ghost { background: var(--secondary-background-color, #eee); color: var(--primary-text-color, #212121); padding: 0 12px; }
  .btn:disabled { opacity: 0.5; cursor: default; }
  .btn.photo { display: inline-flex; align-items: center; justify-content: center; padding: 0 10px; }
  .btn.photo svg { width: 20px; height: 20px; fill: currentColor; }
  .btn.mic { display: inline-flex; align-items: center; justify-content: center; gap: 4px; padding: 0 10px; }
  .btn.mic svg { width: 20px; height: 20px; fill: currentColor; flex: none; }
  .btn.mic .secs { font-size: 13px; font-variant-numeric: tabular-nums; }
  .btn.mic[hidden] { display: none; }
  .btn.mic.recording { background: var(--error-color, #db4437); color: #fff; }
  .thumbs { display: flex; gap: 6px; padding: 0 12px; }
  .thumbs img { width: 48px; height: 48px; object-fit: cover; border-radius: 6px; }
  input[type=file] { display: none; }
  form[hidden], .error[hidden] { display: none; }
  .claim { flex-direction: column; align-items: stretch; gap: 10px; padding: 4px 2px; border-top: 0; }
  .claim h3 { margin: 0; font-size: 17px; font-weight: 500; }
  .claim p { margin: 0; font-size: 14px; line-height: 1.45; color: var(--secondary-text-color, #727272); }
  .claim label { display: flex; flex-direction: column; gap: 4px; font-size: 13px; }
  .claim input { height: 40px; padding: 0 10px; border-radius: 8px; font: inherit; font-size: 15px; box-sizing: border-box;
    border: 1px solid var(--divider-color, #ccc); background: var(--card-background-color, #fff); color: inherit; }
  .claim .error { text-align: left; }
`;

const VOICE_MAX_SECONDS = 60;
// Material Design icons (Apache 2.0): microphone, camera and stop
const ICON_MIC = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 14a3 3 0 0 0 3-3V5a3 3 0 0 0-6 0v6a3 3 0 0 0 3 3zm5.3-3a5.3 5.3 0 0 1-10.6 0H5a7 7 0 0 0 6 6.92V21h2v-3.08A7 7 0 0 0 19 11h-1.7z"/></svg>';
const ICON_CAMERA = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 9a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7zm0 5.5a2 2 0 1 1 0-4 2 2 0 0 1 0 4zM20 5h-3.17L15 3H9L7.17 5H4a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2zm0 14H4V7h4.05l1.83-2h4.24l1.83 2H20v12z"/></svg>';
const ICON_STOP = '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>';

function voiceSupported() {
  return window.isSecureContext && !!navigator.mediaDevices?.getUserMedia && typeof window.MediaRecorder === "function";
}

function blobToBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",", 2)[1] || "");
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
}

function escapeHtml(text) {
  return text.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
}

function formatReply(text) {
  return escapeHtml(text).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/`([^`]+)`/g, "<code>$1</code>");
}

function listWords(items) {
  return items.length < 2 ? items.join("") : `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

async function shrinkPhoto(file) {
  const bitmap = await createImageBitmap(file);
  const scale = Math.min(1, MAX_SIDE / Math.max(bitmap.width, bitmap.height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(bitmap.width * scale);
  canvas.height = Math.round(bitmap.height * scale);
  canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  const dataUrl = canvas.toDataURL("image/jpeg", 0.85);
  return { media_type: "image/jpeg", data: dataUrl.split(",")[1], preview: dataUrl };
}

class OrchestraAgentChat extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._photos = [];
    this._busy = false;
    this._loaded = false;
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._loaded && hass) {
      this._loaded = true;
      this._render();
      this._loadHistory();
      this._loadPlan();
    }
  }

  get hass() {
    return this._hass;
  }

  _render() {
    const closable = this.hasAttribute("closable");
    this.shadowRoot.innerHTML = `
      <style>${STYLE}</style>
      <div class="chat">
        <header>
          <h2>Overture Assistant</h2>
          <button class="tabtoggle" hidden></button>
          <button class="reset" title="Start a new conversation">New chat</button>
          ${closable ? '<button class="close" title="Close">Close</button>' : ""}
        </header>
        <div class="plan" hidden></div>
        <div class="remote" hidden></div>
        <div class="log"></div>
        <div class="presets" hidden></div>
        <div class="thumbs"></div>
        <form>
          <input type="file" accept="image/*" capture="environment" multiple>
          <button type="button" class="btn ghost photo icon" title="Add a photo, for example of a label" aria-label="Add a photo, for example of a label">${ICON_CAMERA}</button>
          <textarea rows="1" placeholder="Ask or answer here"></textarea>
          <button type="button" class="btn ghost mic" title="Talk instead of typing" aria-label="Talk instead of typing" hidden></button>
          <button type="submit" class="btn send">Send</button>
        </form>
      </div>`;
    const root = this.shadowRoot;
    root.querySelector("form").classList.add("ask");
    this._log = root.querySelector(".log");
    this._thumbs = root.querySelector(".thumbs");
    this._input = root.querySelector("textarea");
    this._file = root.querySelector("input[type=file]");
    root.querySelector("form").addEventListener("submit", (ev) => {
      ev.preventDefault();
      this._send(this._input.value.trim());
    });
    this._input.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" && !ev.shiftKey) {
        ev.preventDefault();
        this._send(this._input.value.trim());
      }
    });
    root.querySelector(".photo").addEventListener("click", () => this._file.click());
    this._mic = root.querySelector(".mic");
    this._setMic("idle");
    this._mic.addEventListener("click", () => this._toggleRecording());
    this._file.addEventListener("change", () => this._addPhotos());
    root.querySelector(".reset").addEventListener("click", () => this._reset());
    root.querySelector(".tabtoggle").addEventListener("click", () => this._toggleTab());
    if (closable) {
      root.querySelector(".close").addEventListener("click", () => this.dispatchEvent(new CustomEvent("close")));
    }
  }

  // One quiet line under the header: Premium, and how much Assistant is left this month when a limit applies.
  async _loadPlan(refresh = false) {
    const line = this.shadowRoot.querySelector(".plan");
    let plan;
    try {
      plan = await this._hass.callWS({ type: "overture/agent/premium", refresh });
    } catch (err) {
      return; // an older integration, or Conductor unreachable: show nothing
    }
    const parts = [];
    if (plan.premium) parts.push(plan.status === "trial" ? "<b>Premium</b>, free for trial homes" : "<b>Premium</b>");
    if (plan.conversations_left !== null && plan.conversations_left !== undefined) {
      const resets = plan.resets_on
        ? new Date(`${plan.resets_on}T00:00:00`).toLocaleDateString(undefined, { day: "numeric", month: "long" })
        : "";
      const left = plan.conversations_left === 0 ? "No Assistant chats left" : `About ${plan.conversations_left} Assistant chats left`;
      parts.push(`${left} this month${resets ? ` (more on ${escapeHtml(resets)})` : ""}`);
    }
    this._planLimited = plan.conversations_left !== null && plan.conversations_left !== undefined;
    line.innerHTML = parts.join(" · ");
    // Voice input (Premium): browsers only allow the microphone on https, e.g. the home's overture-remote.link address
    this._mic.hidden = !(plan.premium && voiceSupported());
    if (plan.premium) {
      const link = document.createElement("button");
      link.className = "link";
      link.textContent = "Remote access";
      link.addEventListener("click", () => this._toggleRemote());
      if (parts.length) line.append(" · ");
      line.append(link);
    }
    line.hidden = !line.childNodes.length;
  }

  // Voice input (Overture Premium): record up to a minute, then put the words in the chat box to check and send
  async _toggleRecording() {
    if (this._recorder) {
      this._recorder.stop();
      return;
    }
    if (this._busy || this._transcribing) return;
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (err) {
      this._add("error", "The microphone isn't available. Allow it for this site in your browser's settings, or type instead.");
      return;
    }
    const mimeType = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"].find((t) => MediaRecorder.isTypeSupported(t));
    const recorder = new MediaRecorder(stream, mimeType ? { mimeType, audioBitsPerSecond: 32000 } : undefined);
    const chunks = [];
    const started = Date.now();
    recorder.addEventListener("dataavailable", (ev) => ev.data.size && chunks.push(ev.data));
    recorder.addEventListener("stop", () => {
      clearInterval(this._recordTimer);
      stream.getTracks().forEach((t) => t.stop());
      this._recorder = null;
      this._setMic("idle");
      if (Date.now() - started < 600) return; // a tap, not a recording
      this._transcribe(new Blob(chunks, { type: recorder.mimeType || mimeType || "audio/webm" }));
    });
    this._recorder = recorder;
    recorder.start();
    this._setMic("recording", 0);
    const tick = () => {
      const secs = Math.floor((Date.now() - started) / 1000);
      this._setMic("recording", secs);
      if (secs >= VOICE_MAX_SECONDS && recorder.state === "recording") recorder.stop();
    };
    tick();
    this._recordTimer = setInterval(tick, 500);
  }

  // The mic button: a microphone when idle, a red stop square with the seconds while recording, a spinner-ish "…" while working
  _setMic(state, secs = 0) {
    const mic = this._mic;
    mic.classList.toggle("recording", state === "recording");
    mic.disabled = state === "working";
    if (state === "recording") {
      mic.innerHTML = `${ICON_STOP}<span class="secs">${secs}s</span>`;
      mic.title = "Stop recording";
    } else if (state === "working") {
      mic.innerHTML = `${ICON_MIC}<span class="secs">…</span>`;
      mic.title = "Turning your words into text";
    } else {
      mic.innerHTML = ICON_MIC;
      mic.title = "Talk instead of typing";
    }
    mic.setAttribute("aria-label", mic.title);
  }

  async _transcribe(blob) {
    this._transcribing = true;
    this._setMic("working");
    try {
      const audio = await blobToBase64(blob);
      const { text } = await this._hass.callWS({ type: "overture/agent/transcribe", audio, mime: blob.type });
      if (text) {
        const current = this._input.value.trim();
        this._input.value = current ? `${current} ${text}` : text;
        this._input.focus();
      } else {
        this._add("note", "I didn't catch any words. Try again a little closer to the microphone.");
      }
    } catch (err) {
      this._add("error", err?.message || "Voice input didn't work. Typing still does.");
    } finally {
      this._transcribing = false;
      this._setMic("idle");
    }
  }

  // Remote access (Overture Premium): a small panel under the plan line
  async _toggleRemote() {
    const box = this.shadowRoot.querySelector(".remote");
    if (!box.hidden) {
      box.hidden = true;
      return;
    }
    box.hidden = false;
    box.textContent = "Checking remote access…";
    try {
      this._showRemote(await this._hass.callWS({ type: "overture/remote/status" }));
    } catch (err) {
      box.textContent = "Remote access needs a newer Overture.";
    }
  }

  async _remoteCall(type, extra = {}) {
    const box = this.shadowRoot.querySelector(".remote");
    box.querySelectorAll("button, input").forEach((b) => (b.disabled = true));
    try {
      const result = await this._hass.callWS({ type, ...extra });
      if (type === "overture/remote/setup_proxy") {
        box.innerHTML = result.outcome === "manual"
          ? `<p>This Home Assistant already has its own <code>http:</code> settings, so add these lines to them yourself, then restart:</p><pre>${escapeHtml(result.block || "")}</pre>`
          : "<p>Done. Home Assistant is restarting. Open this again in a couple of minutes.</p>";
        return;
      }
      this._showRemote({ available: true, ...result });
    } catch (err) {
      box.textContent = (err && err.message) || "That didn't work. Try again.";
    }
  }

  _showRemote(status) {
    const box = this.shadowRoot.querySelector(".remote");
    if (!status.available) {
      box.textContent = "Remote access isn't available on this box.";
      return;
    }
    const problems = status.problems || [];
    let html = "<h3>Remote access</h3>";
    if (status.enabled) {
      const state = status.connected ? "On and connected." : escapeHtml(status.error || "On, connecting…");
      html += `<p>${state} Use this address anywhere, including the Home Assistant phone app:</p>`;
      html += `<a href="${escapeHtml(status.url)}" target="_blank" rel="noopener">${escapeHtml(status.url)}</a>`;
      if (status.qr_svg) html += `<div class="qr" title="Scan with your phone">${status.qr_svg}</div>`;
      html += `<div class="row"><label><input type="checkbox" class="travel" ${status.travel ? "checked" : ""}> Allow outside Australia (travelling)</label></div>`;
      html += '<div class="row"><button class="btn ghost off">Turn off</button></div>';
    } else {
      html += "<p>Reach this home from anywhere at its own private https address. Nothing is opened on your router.</p>";
      if (problems.length) {
        html += "<p>Before it can turn on:</p><ul>";
        for (const p of problems) {
          const action = p.action === "setup_proxy" ? ' <button class="link fix">Add it and restart</button>'
            : p.action === "restart" ? ' <button class="link fix">Restart now</button>' : "";
          html += `<li>${escapeHtml(p.text)}${action}</li>`;
        }
        html += "</ul>";
      }
      const blocked = problems.some((p) => !p.action);
      html += `<div class="row"><button class="btn on" ${blocked || problems.length ? "disabled" : ""}>Turn on</button></div>`;
    }
    box.innerHTML = html;
    box.querySelector(".on")?.addEventListener("click", () => this._remoteCall("overture/remote/enable"));
    box.querySelector(".off")?.addEventListener("click", () => this._remoteCall("overture/remote/disable"));
    box.querySelector(".travel")?.addEventListener("change", (ev) =>
      this._remoteCall("overture/remote/enable", { travel: ev.target.checked }));
    box.querySelector(".fix")?.addEventListener("click", () => this._remoteCall("overture/remote/setup_proxy"));
  }

  async _loadHistory() {
    let history = [];
    let status = { open_items: 0, waiting_devices: 0 };
    try {
      [{ messages: history }, status] = await Promise.all([
        this._hass.callWS({ type: "overture/agent/history" }),
        this._hass.callWS({ type: "overture/agent/status" }),
      ]);
    } catch (err) {
      this._add("error", "The setup assistant isn't available. Restart Home Assistant after updating Overture.");
      return;
    }
    this._showTabToggle(status.tab_hidden, status.claim_needed);
    if (status.claim_needed) {
      this._showClaim();
      return;
    }
    this._showPresets(status, history.length > 0);
    if (history.length) {
      for (const m of history) {
        this._add(m.role, m.text + (m.photos ? `  [${m.photos} photo${m.photos > 1 ? "s" : ""}]` : ""));
      }
      return;
    }
    const waiting = status.open_items + status.waiting_devices;
    const missing = (status.equipment || []).filter((e) => !e.found).map((e) => e.label);
    const missingText = missing.length
      ? ` I didn't find ${listWords(missing)} in your home yet. If you have any, pick it below and I'll help connect it.`
      : "";
    this._add(
      "assistant",
      (waiting
        ? `Hi! I can help finish setting up your home. ${waiting} thing${waiting > 1 ? "s are" : " is"} waiting for you. ` +
          "I'll take you through them one at a time."
        : "Hi! Everything I know about is set up. Ask me about any device you'd like to add.") + missingText
    );
    const start = document.createElement("button");
    start.className = "btn start";
    start.textContent = waiting ? "Let's start" : "Look for devices";
    start.addEventListener("click", () => {
      start.remove();
      this._send(waiting ? "Let's start. What needs me?" : "Can you check whether anything is waiting to be set up, and what equipment you haven't found?");
    });
    this._log.appendChild(start);
  }

  // "Hide tab" / "Show tab": the right-edge tab is one setting for the whole home, so a wall
  // tablet or kiosk screen stays clean whoever is signed in. The chat stays in the sidebar.
  _showTabToggle(hidden, claimNeeded) {
    this._tabHidden = !!hidden;
    const button = this.shadowRoot.querySelector(".tabtoggle");
    button.textContent = hidden ? "Show tab" : "Hide tab";
    button.title = hidden
      ? "Show the Overture Assistant tab on every page again"
      : "Hide the Overture Assistant tab on every page. The chat stays in the left-hand menu.";
    button.hidden = !!claimNeeded;
  }

  async _toggleTab() {
    if (this._busy) return;
    try {
      const { tab_hidden, note } = await this._hass.callWS({ type: "overture/agent/tab", hidden: !this._tabHidden });
      this._showTabToggle(tab_hidden, false);
      this._log.querySelector(".start")?.remove();
      this._add("assistant", note);
      this.dispatchEvent(new CustomEvent("tab-changed", { detail: { hidden: tab_hidden }, bubbles: true, composed: true }));
    } catch (err) {
      this._add("error", "That didn't work. Try again.");
    }
  }

  // Preset prompts: one tap starts the questions for a kind of equipment. Those the scan
  // didn't find come first and stand out.
  _showPresets(status, started) {
    const row = this.shadowRoot.querySelector(".presets");
    const equipment = [...(status.equipment || [])].sort((a, b) => a.found - b.found);
    const presets = [];
    if (status.open_items + status.waiting_devices && started) presets.push({ text: "Finish setup", send: "Let's carry on. What still needs me?" });
    for (const e of equipment) presets.push({ text: e.preset, missing: !e.found });
    if (equipment.length) presets.push({ text: "What's missing?" });
    if ("tariff_set" in status) presets.push({ text: "My tariff & energy goal", missing: !status.tariff_set });
    row.innerHTML = "";
    for (const p of presets) {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = `chip${p.missing ? " missing" : ""}`;
      chip.textContent = p.text;
      chip.addEventListener("click", () => {
        this._log.querySelector(".start")?.remove();
        this._send(p.send || p.text);
      });
      row.appendChild(chip);
    }
    row.hidden = !presets.length;
  }

  // "Make this home yours": the homeowner's own login replaces the shared Overture setup one.
  // This form goes straight to Home Assistant's login store, never to the assistant.
  _showClaim() {
    const chatForm = this.shadowRoot.querySelector("form.ask");
    chatForm.hidden = true;
    this.shadowRoot.querySelector(".presets").hidden = true;
    const box = document.createElement("form");
    box.className = "claim";
    box.innerHTML = `
      <h3>Make this home yours</h3>
      <p>This box is still signed in with the shared Overture setup account. Create your own login now.
        After that, the shared account is locked and you'll sign in as yourself. Your password stays in
        Home Assistant: the assistant never sees it.</p>
      <p>Creating your login also turns on Home Assistant's Marketplace for you, so Overture can keep
        itself up to date. Other add-ons in the Marketplace are made by the community, not checked by
        Home Assistant, so only install ones you trust.</p>
      <label>Your name<input name="name" autocomplete="name" required></label>
      <label>Username<input name="username" autocomplete="username" autocapitalize="none" required></label>
      <label>Password (at least 8 characters)<input name="password" type="password" autocomplete="new-password" minlength="8" required></label>
      <label>Password again<input name="confirm" type="password" autocomplete="new-password" required></label>
      <div class="error" hidden></div>
      <button type="submit" class="btn">Create my login</button>`;
    const error = box.querySelector(".error");
    const fail = (text) => {
      error.textContent = text;
      error.hidden = false;
    };
    box.querySelector("[name=name]").addEventListener("input", (ev) => {
      const user = box.querySelector("[name=username]");
      if (!user.dataset.touched) user.value = ev.target.value.trim().split(/\s+/)[0].toLowerCase().replace(/[^a-z0-9._-]/g, "");
    });
    box.querySelector("[name=username]").addEventListener("input", (ev) => (ev.target.dataset.touched = "1"));
    box.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const data = Object.fromEntries(new FormData(box));
      if (data.password !== data.confirm) return fail("The two passwords don't match.");
      const button = box.querySelector("button");
      button.disabled = true;
      error.hidden = true;
      try {
        const { username } = await this._hass.callWS({
          type: "overture/agent/claim",
          name: data.name,
          username: data.username,
          password: data.password,
        });
        box.innerHTML = `<h3>Welcome home</h3><p>Your login <b>${escapeHtml(username)}</b> is ready and the shared
          setup account is locked. Signing you out now: sign back in as <b>${escapeHtml(username)}</b>
          and I'll help with the rest of the setup.</p>`;
        setTimeout(() => location.reload(), 5000);
      } catch (err) {
        button.disabled = false;
        fail(err?.message || "That didn't work. Try again.");
      }
    });
    this._log.appendChild(box);
  }

  _add(role, text) {
    const div = document.createElement("div");
    div.className = `msg ${role === "error" || role === "note" ? role : role === "user" ? "user" : "assistant"}`;
    if (role === "assistant") div.innerHTML = formatReply(text);
    else div.textContent = text;
    this._log.appendChild(div);
    this._log.scrollTop = this._log.scrollHeight;
    return div;
  }

  async _addPhotos() {
    for (const file of Array.from(this._file.files || []).slice(0, 4 - this._photos.length)) {
      try {
        const photo = await shrinkPhoto(file);
        this._photos.push(photo);
        const img = document.createElement("img");
        img.src = photo.preview;
        this._thumbs.appendChild(img);
      } catch (err) {
        this._add("error", "That photo couldn't be read. Try another one.");
      }
    }
    this._file.value = "";
  }

  async _send(text) {
    if (this._busy || (!text && !this._photos.length)) return;
    this._busy = true;
    const photos = this._photos;
    this._photos = [];
    this._thumbs.innerHTML = "";
    this._input.value = "";
    this._add("user", text + (photos.length ? `  [${photos.length} photo${photos.length > 1 ? "s" : ""}]` : ""));
    const working = this._add("note", "Working on it…");
    this._setBusy(true);
    let unsub;
    const finish = () => {
      working.remove();
      this._busy = false;
      this._setBusy(false);
      if (unsub) unsub();
    };
    try {
      unsub = await this._hass.connection.subscribeMessage(
        (event) => {
          if (event.type === "text") this._log.insertBefore(this._bubble("assistant", event.text), working);
          else if (event.type === "tool") working.textContent = "Checking Home Assistant…";
          else if (event.type === "error") this._log.insertBefore(this._bubble("error", event.text), working);
          else if (event.type === "done") {
            finish();
            this._refreshTabToggle(); // the assistant may have hidden or shown the tab
            if (this._planLimited) this._loadPlan(true); // keep "chats left" honest
          }
          this._log.scrollTop = this._log.scrollHeight;
        },
        { type: "overture/agent/send", text, images: photos.map(({ media_type, data }) => ({ media_type, data })) }
      );
    } catch (err) {
      finish();
      this._add("error", "Couldn't reach the setup assistant. Try again.");
    }
  }

  async _refreshTabToggle() {
    try {
      const status = await this._hass.callWS({ type: "overture/agent/status" });
      if (!!status.tab_hidden !== this._tabHidden) {
        this._showTabToggle(status.tab_hidden, status.claim_needed);
        this.dispatchEvent(new CustomEvent("tab-changed", { detail: { hidden: !!status.tab_hidden }, bubbles: true, composed: true }));
      }
    } catch (err) {}
  }

  _setBusy(busy) {
    this.shadowRoot.querySelectorAll(".send, .chip, .tabtoggle").forEach((b) => (b.disabled = busy));
  }

  _bubble(role, text) {
    const div = document.createElement("div");
    div.className = `msg ${role}`;
    if (role === "assistant") div.innerHTML = formatReply(text);
    else div.textContent = text;
    return div;
  }

  async _reset() {
    if (this._busy) return;
    await this._hass.callWS({ type: "overture/agent/reset" });
    this._log.innerHTML = "";
    this._loadHistory();
  }
}
customElements.get("overture-agent-chat") || customElements.define("overture-agent-chat", OrchestraAgentChat);

// Full-page sidebar panel ("Overture Assistant")
class OrchestraAgentPanel extends HTMLElement {
  set hass(hass) {
    if (!this._chat) {
      this.style.cssText = "display:block;height:100%;";
      this._chat = document.createElement("overture-agent-chat");
      this._chat.style.cssText = "display:block;height:100%;max-width:760px;margin:0 auto;";
      this.appendChild(this._chat);
    }
    this._chat.hass = hass;
  }
  set narrow(_value) {}
  set panel(_value) {}
  set route(_value) {}
}
customElements.get("overture-agent-panel") || customElements.define("overture-agent-panel", OrchestraAgentPanel);

// The "Overture Assistant" tab and drawer on every page
(function addDrawer() {
  if (window.__overtureAgentDrawer) return;
  window.__overtureAgentDrawer = true;

  const getHass = () => document.querySelector("home-assistant")?.hass;

  const start = () => {
    const hass = getHass();
    if (!hass || !hass.user) return setTimeout(start, 1000);
    if (!hass.user.is_admin) return;

    const host = document.createElement("div");
    host.id = "overture-agent";
    const shadow = host.attachShadow({ mode: "open" });
    shadow.innerHTML = `
      <style>
        .tab { position: fixed; right: 0; top: 50%; transform: translateY(-50%); z-index: 7; border: 0; cursor: pointer;
          writing-mode: vertical-rl; padding: 14px 8px; border-radius: 10px 0 0 10px; font: 500 14px Roboto, sans-serif;
          background: var(--primary-color, #03a9f4); color: var(--text-primary-color, #fff); box-shadow: 0 2px 6px rgba(0,0,0,.25); }
        .badge { display: inline-block; writing-mode: horizontal-tb; margin-top: 6px; min-width: 18px; padding: 1px 4px; border-radius: 9px;
          background: var(--accent-color, #ff9800); color: #fff; font-size: 12px; }
        .badge[hidden] { display: none; }
        .drawer { position: fixed; top: 0; right: 0; bottom: 0; width: min(420px, 100vw); z-index: 8; transform: translateX(100%);
          transition: transform .2s ease; box-shadow: -2px 0 12px rgba(0,0,0,.3); padding-top: env(safe-area-inset-top, 0px);
          background: var(--card-background-color, #fff); }
        .drawer.open { transform: none; }
        overture-agent-chat { display: block; height: 100%; }
      </style>
      <button class="tab" title="Overture Assistant">Overture Assistant <span class="badge" hidden></span></button>
      <div class="drawer"><overture-agent-chat closable></overture-agent-chat></div>`;
    document.body.appendChild(host);

    const tab = shadow.querySelector(".tab");
    const badge = shadow.querySelector(".badge");
    const drawer = shadow.querySelector(".drawer");
    const chat = shadow.querySelector("overture-agent-chat");
    const onPanel = () => location.pathname.startsWith("/overture-setup");
    let tabHidden = false; // set for the whole home from the chat's "Hide tab" button
    const tabShouldHide = () => tabHidden || onPanel() || drawer.classList.contains("open");
    const open = () => {
      chat.hass = getHass();
      drawer.classList.add("open");
      tab.hidden = true;
    };
    const close = () => {
      drawer.classList.remove("open");
      tab.hidden = tabShouldHide();
    };
    tab.addEventListener("click", open);
    chat.addEventListener("close", close);
    // From this drawer's chat or the sidebar panel's (the event crosses shadow roots)
    window.addEventListener("tab-changed", (ev) => {
      tabHidden = ev.detail.hidden;
      tab.hidden = tabShouldHide();
      if (ev.composedPath()[0] !== chat && chat.shadowRoot.querySelector(".tabtoggle")) chat._showTabToggle(tabHidden, false);
    });

    let claimShown = false;
    const refresh = async () => {
      try {
        const status = await getHass().callWS({ type: "overture/agent/status" });
        tabHidden = !!status.tab_hidden && !status.claim_needed;
        tab.hidden = tabShouldHide();
        const waiting = status.open_items + status.waiting_devices;
        badge.hidden = !waiting && !status.claim_needed;
        badge.textContent = status.claim_needed ? "!" : waiting;
        // Open once by itself on a fresh Overture box, so nobody has to find the tab
        let greeted = false;
        try { greeted = localStorage.getItem("overture-agent-greeted") === "1"; } catch (err) {}
        // and once per page load until someone has made the home theirs
        const claimDue = status.claim_needed && !claimShown;
        // (not when the tab is hidden: that home has said it doesn't want the pop-up)
        if ((claimDue || (status.open_items && !greeted && !tabHidden)) && !onPanel() && !drawer.classList.contains("open")) {
          claimShown = claimShown || status.claim_needed;
          if (!status.claim_needed) {
            try { localStorage.setItem("overture-agent-greeted", "1"); } catch (err) {}
          }
          open();
        }
      } catch (err) {
        tab.hidden = true; // the integration isn't running
      }
    };
    refresh();
    setInterval(refresh, 60000);
    window.addEventListener("location-changed", () => (tab.hidden = tabShouldHide()));
  };
  start();
})();
