import { getEvents, type Connection, type Event } from "./api";

const CONNECT_TIMEOUT = 15_000;
const IDLE_BEFORE_PING = 20_000;
const PONG_TIMEOUT = 10_000;

function validEvent(event: Event): boolean {
  return Number.isSafeInteger(event?.seq) && event.seq >= 0 && typeof event.type === "string" &&
    typeof event.ts === "string";
}

export function connectWS(
  projectId: string, onEvent: (event: Event) => void,
  onReconnect?: () => void, onStatus?: (status: Connection) => void,
): () => void {
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  const url = protocol + "//" + window.location.host + "/ws/projects/" + encodeURIComponent(projectId);
  let socket: WebSocket | undefined;
  let timer: number | undefined;
  let watchdog: number | undefined;
  let fallback: number | undefined;
  let nextSeq = 0;
  let retryDelay = 500;
  let closed = false;
  let online = false;
  let polling = false;
  const replay = new AbortController();

  function accept(event: Event) {
    if (closed || event.seq < nextSeq) return;
    nextSeq = event.seq + 1;
    onEvent(event);
  }

  // 与 WebSocket 共用包含起点的游标。迟到的分页结果只补充尚未显示的事件。
  async function poll() {
    if (closed || online || polling) return;
    polling = true;
    try {
      while (!closed && !online) {
        const from = nextSeq;
        const page = await getEvents(projectId, from, replay.signal);
        if (closed || online) return;
        if (!Array.isArray(page) || !page.every(validEvent)) throw new Error("事件回放格式不正确");
        page.forEach(accept);
        onStatus?.("polling");
        if (page.length < 500 || nextSeq === from) break;
      }
    } catch {
      if (!closed && !online) onStatus?.("offline");
    } finally {
      polling = false;
    }
  }

  function releaseSocket() {
    window.clearTimeout(watchdog);
    if (!socket) return;
    // The peer may finish closing after another socket has taken over.
    socket.onclose = socket.onmessage = socket.onopen = null;
    socket.close();
    socket = undefined;
  }

  function disconnected() {
    if (closed) return;
    releaseSocket();
    online = false;
    onStatus?.("connecting");
    timer = window.setTimeout(() => connect(true), retryDelay);
    retryDelay = Math.min(retryDelay * 2, 10000);
  }

  function stalled() {
    disconnected();
    // Start catching up at once, even if close() never results in a close event.
    void poll();
  }

  function connect(reconnecting = false) {
    if (closed) return;
    try {
      socket = new WebSocket(url + "?after_seq=" + nextSeq);
    } catch {
      disconnected();
      return;
    }
    // One timer per stream, including during long initial event replays.
    // A previously active TCP connection can silently stop delivering frames.
    let lastFrame = 0;
    let awaitingPong = false;
    function probe() {
      if (closed || !socket) return;
      if (awaitingPong) return stalled();
      const remaining = IDLE_BEFORE_PING - (performance.now() - lastFrame);
      if (remaining > 0) {
        watchdog = window.setTimeout(probe, Math.ceil(remaining));
        return;
      }
      awaitingPong = true;
      try {
        socket.send(JSON.stringify({ type: "ping" }));
        watchdog = window.setTimeout(probe, PONG_TIMEOUT);
      } catch { stalled(); }
    }

    watchdog = window.setTimeout(stalled, CONNECT_TIMEOUT);
    socket.onopen = () => {
      if (closed) return;
      window.clearTimeout(watchdog);
      lastFrame = performance.now();
      watchdog = window.setTimeout(probe, IDLE_BEFORE_PING);
      online = true;
      onStatus?.("live");
      if (reconnecting) onReconnect?.();
    };
    socket.onmessage = (message) => {
      let event: Event;
      try { event = JSON.parse(message.data); } catch { return stalled(); }
      if (event?.type !== "pong" && !validEvent(event)) return stalled();
      lastFrame = performance.now();
      awaitingPong = false;
      retryDelay = 500;
      if (event.type !== "pong") accept(event);
    };
    socket.onclose = disconnected;
  }

  connect();
  fallback = window.setInterval(poll, 3000);
  return () => {
    closed = true;
    window.clearTimeout(timer);
    window.clearInterval(fallback);
    replay.abort();
    releaseSocket();
  };
}
