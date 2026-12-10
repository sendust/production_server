// WHEP (WebRTC-HTTP egress) receiver for mediamtx: video track only. Retries every 2 s (the stream can
// appear a moment after the consumer), but gives up after MAX_FAILS failures in a row and reports
// "error: … (재시도 중지)"; start() with another url, or stop() + start(), tries again.
const MAX_FAILS = 5;
export class WhepView {
  constructor(video, { onState } = {}) {
    this.video = video;
    this.onState = onState || (() => {});
    this.pc = null;
    this.url = null;
    this.busy = false;
    this.retryT = null;
    this.fails = 0;
  }

  async start(url) {
    if (this.url === url && this.pc && ["connected", "connecting", "new"].includes(this.pc.connectionState)) return;
    if (this.url === url && this.fails >= MAX_FAILS) return;   // gave up: wait for stop() / another url
    if (this.url !== url) this.fails = 0;
    this.url = url;
    await this._connect();
  }

  stop() {
    this.url = null;
    this.fails = 0;
    clearTimeout(this.retryT);
    this.pc?.close();
    this.pc = null;
    this.video.srcObject = null;
    this.onState("off");
  }

  _retry(msg) {
    clearTimeout(this.retryT);
    if (!this.url) return;
    if (++this.fails >= MAX_FAILS) {
      this.pc?.close();
      this.pc = null;
      this.onState(`error: ${msg || "연결 실패"} (재시도 중지)`);
      return;
    }
    this.retryT = setTimeout(() => this._connect(), 2000);
  }

  async _connect() {
    if (this.busy || !this.url) return;
    this.busy = true;
    clearTimeout(this.retryT);
    try {
      this.pc?.close();
      const pc = this.pc = new RTCPeerConnection();
      pc.addTransceiver("video", { direction: "recvonly" });
      pc.ontrack = e => { this.video.srcObject = new MediaStream([e.track]); };
      pc.onconnectionstatechange = () => {
        if (pc !== this.pc) return;
        if (pc.connectionState === "connected") this.fails = 0;
        this.onState(pc.connectionState);
        if (["failed", "disconnected", "closed"].includes(pc.connectionState)) this._retry(`WebRTC ${pc.connectionState}`);
      };
      await pc.setLocalDescription(await pc.createOffer());
      await new Promise(res => {   // non-trickle: send the offer with every candidate
        if (pc.iceGatheringState === "complete") return res();
        pc.onicegatheringstatechange = () => pc.iceGatheringState === "complete" && res();
        setTimeout(res, 1500);
      });
      const r = await fetch(this.url, { method: "POST", headers: { "Content-Type": "application/sdp" }, body: pc.localDescription.sdp });
      if (!r.ok) throw new Error(`WHEP ${r.status}`);
      await pc.setRemoteDescription({ type: "answer", sdp: await r.text() });
    } catch (e) {
      this.onState(`error: ${e.message}`);
      this._retry(e.message);
    } finally { this.busy = false; }
  }

  async stats() {
    if (!this.pc) return null;
    let out = null;
    (await this.pc.getStats()).forEach(r => {
      if (r.type === "inbound-rtp" && r.kind === "video") out = r;
    });
    return out;
  }
}
