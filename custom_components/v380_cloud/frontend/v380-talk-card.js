// Hold-to-talk card for V380 camera speakers.
// type: custom:v380-talk-card
// entity: media_player.<camera>_speaker

const WORKLET = `
class V380Microphone extends AudioWorkletProcessor {
  constructor() { super(); this.buffer = new Int16Array(1024); this.used = 0; }
  process(inputs) {
    const input = inputs[0][0];
    if (!input) return true;
    for (const value of input) {
      this.buffer[this.used++] = Math.max(-1, Math.min(1, value)) * 32767;
      if (this.used === this.buffer.length) {
        this.port.postMessage(this.buffer.slice());
        this.used = 0;
      }
    }
    return true;
  }
}
registerProcessor("v380-microphone", V380Microphone);
`;

class V380TalkCard extends HTMLElement {
  static getStubConfig(hass) {
    const entity = Object.keys(hass.entities || {}).find(
      (id) => id.startsWith("media_player.") && hass.entities[id].platform === "v380_cloud"
    );
    return { entity: entity || "" };
  }

  setConfig(config) {
    if (!config.entity || !config.entity.startsWith("media_player.")) {
      throw new Error("Set entity to a V380 camera speaker (media_player)");
    }
    this._config = config;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._update();
  }

  getCardSize() {
    return 2;
  }

  disconnectedCallback() {
    this._stop(true);
  }

  _render() {
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    this.shadowRoot.innerHTML = `
      <style>
        ha-card { padding: 16px; text-align: center; }
        .name { margin-bottom: 12px; color: var(--primary-text-color); }
        button {
          width: 100%; min-height: 56px; border: 0; border-radius: 12px; font: inherit;
          color: var(--text-primary-color, #fff); background: var(--primary-color);
          touch-action: none; user-select: none; -webkit-user-select: none; cursor: pointer;
        }
        button:disabled { opacity: 0.5; cursor: default; }
        button.live { background: var(--error-color, #db4437); }
        .status { margin-top: 8px; min-height: 1.4em; color: var(--secondary-text-color); }
      </style>
      <ha-card>
        <div class="name"></div>
        <button type="button">Hold to talk</button>
        <div class="status" role="status"></div>
      </ha-card>`;
    this._button = this.shadowRoot.querySelector("button");
    this._status = this.shadowRoot.querySelector(".status");
    this._button.addEventListener("pointerdown", (event) => {
      if (event.button !== 0) return;
      event.preventDefault();
      this._button.setPointerCapture(event.pointerId);
      this._start();
    });
    for (const name of ["pointerup", "pointercancel"]) {
      this._button.addEventListener(name, () => this._stop());
    }
    this._button.addEventListener("contextmenu", (event) => event.preventDefault());
    this._button.addEventListener("keydown", (event) => {
      if ((event.key === " " || event.key === "Enter") && !event.repeat) {
        event.preventDefault();
        this._start();
      }
    });
    this._button.addEventListener("keyup", (event) => {
      if (event.key === " " || event.key === "Enter") this._stop();
    });
    this._button.addEventListener("blur", () => this._stop());
    this._update();
  }

  _update() {
    if (!this._button || !this._hass) return;
    const state = this._hass.states[this._config.entity];
    this.shadowRoot.querySelector(".name").textContent =
      this._config.name || (state && state.attributes.friendly_name) || this._config.entity;
    this._button.disabled = !this._session && (!state || state.state === "unavailable");
  }

  _show(text, live = false) {
    this._status.textContent = text;
    this._button.classList.toggle("live", live);
    this._button.textContent = live ? "Talking… release to stop" : "Hold to talk";
  }

  async _start() {
    if (this._session) return;
    if (!navigator.mediaDevices || !window.AudioWorkletNode) {
      this._show("The microphone needs an HTTPS connection to Home Assistant.");
      return;
    }
    const session = { chunks: [], released: false };
    this._session = session;
    this._show("Connecting to the camera…");
    try {
      session.stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
      if (session.closed) throw new Error("closed");
      session.context = new AudioContext();
      const module = URL.createObjectURL(new Blob([WORKLET], { type: "text/javascript" }));
      try {
        await session.context.audioWorklet.addModule(module);
      } finally {
        URL.revokeObjectURL(module);
      }
      if (session.closed) throw new Error("closed");
      const node = new AudioWorkletNode(session.context, "v380-microphone");
      node.port.onmessage = ({ data }) => this._audio(session, data);
      session.context.createMediaStreamSource(session.stream).connect(node);
      session.unsubscribe = await this._hass.connection.subscribeMessage(
        (event) => this._event(session, event),
        {
          type: "v380_cloud/talk",
          entity_id: this._config.entity,
          sample_rate: Math.round(session.context.sampleRate),
        },
        { resubscribe: false }
      );
      if (session.closed) this._unsubscribe(session);
    } catch (err) {
      if (session.closed) {
        this._close(session, "");
        return;
      }
      const denied = err && err.name === "NotAllowedError";
      this._close(session, denied ? "Microphone access was denied." : (err && err.message) || "Could not start talking.");
    }
  }

  _audio(session, samples) {
    if (session.released || session.closed) return;
    if (session.handler === undefined) {
      // Keep only the last few seconds spoken while the camera connects.
      session.chunks.push(samples);
      if (session.chunks.length > 48) session.chunks.shift();
      return;
    }
    this._send(session, samples);
  }

  _send(session, samples) {
    const socket = this._hass.connection.socket;
    if (!socket || socket.readyState !== WebSocket.OPEN) return;
    const message = new Uint8Array(1 + samples.byteLength);
    message[0] = session.handler;
    message.set(new Uint8Array(samples.buffer, samples.byteOffset, samples.byteLength), 1);
    socket.send(message);
  }

  _event(session, event) {
    if (session.closed) return;
    if (event.type === "ready") {
      session.handler = event.handler_id;
      for (const chunk of session.chunks.splice(0)) this._send(session, chunk);
      if (session.released) this._send(session, new Int16Array(0));
      else this._show("", true);
    } else if (event.type === "error") {
      this._close(session, event.message || "The camera did not accept the talk session.");
    } else if (event.type === "ended") {
      this._close(session, "");
    }
  }

  // Release lets the camera finish what was said; force hangs up at once.
  _stop(force = false) {
    const session = this._session;
    if (!session || (session.released && !force)) return;
    session.released = true;
    this._releaseMicrophone(session);
    if (force || !session.stream) {
      this._close(session, "");
    } else if (session.handler !== undefined) {
      this._send(session, new Int16Array(0));
      this._show("Finishing…");
    }
  }

  _releaseMicrophone(session) {
    if (session.stream) session.stream.getTracks().forEach((track) => track.stop());
    if (session.context && session.context.state !== "closed") session.context.close();
  }

  _unsubscribe(session) {
    const unsubscribe = session.unsubscribe;
    session.unsubscribe = undefined;
    if (unsubscribe) Promise.resolve(unsubscribe()).catch(() => {});
  }

  _close(session, text) {
    session.closed = true;
    this._releaseMicrophone(session);
    this._unsubscribe(session);
    if (this._session === session) {
      this._session = undefined;
      this._show(text);
      this._update();
    }
  }
}

customElements.define("v380-talk-card", V380TalkCard);
window.customCards = window.customCards || [];
window.customCards.push({
  type: "v380-talk-card",
  name: "V380 talk",
  description: "Hold to talk through a V380 camera speaker",
});
