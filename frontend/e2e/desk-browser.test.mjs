import assert from "node:assert/strict";
import { once } from "node:events";
import { createServer } from "node:http";
import test from "node:test";
import { deskBrowser } from "../scripts/desk-browser.mjs";
import { browserType } from "./browser.mjs";

test("desk writes require a JSON media type even when the body parses as JSON", async t => {
  const received = [];
  const server = createServer((req, res) => {
    if (req.method === "POST") {
      received.push(req.headers["content-type"]);
      res.writeHead(201).end("{}");
      return;
    }
    res.writeHead(200, { "content-type": "text/html" }).end(`
      <button>Write</button><div id="error"></div>
      <script>
        document.querySelector("button").onclick = event => {
          const type = event.target.dataset.type;
          fetch("/api/trains", {method: "POST", body: JSON.stringify({code: "G1"}),
            headers: type ? {"Content-Type": type} : {}}).catch(() => {});
        };
      </script>`);
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  t.after(() => server.close());
  const origin = "http://127.0.0.1:" + server.address().port;
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const valid = ["application/json; charset=utf-8", "Application/Vnd.Example+Json"];
  for (const type of [...valid, "", "application/jsonp", "text/plain; charset=UTF-8"]) {
    const { page, submit } = await deskBrowser(browser, origin);
    await page.goto(origin);
    await page.locator("button").evaluate((button, value) => { button.dataset.type = value; }, type);
    const write = submit("button", "trains", { code: "G1" }, type === "" ? "Conflict" : undefined);
    if (valid.includes(type)) await write;
    else await assert.rejects(write, /POST \/api\/trains requires Content-Type: application\/json/);
    await page.close();
  }
  assert.deepEqual(received, valid);
});
