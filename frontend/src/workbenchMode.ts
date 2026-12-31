// Only the offline launcher supplies these markers. Never turn page metadata
// into an arbitrary URL, and keep the ordinary workbench independent of it.
export const offlineDemo = document.querySelector('meta[name="madp-mode"][content="offline-demo"]') !== null;
const port = Number(document.querySelector<HTMLMetaElement>('meta[name="madp-demo-words-port"]')?.content);
export const demoWordsUrl = offlineDemo && Number.isInteger(port) && port > 0 && port <= 65535
  ? `http://127.0.0.1:${port}/` : undefined;
