import assert from "node:assert/strict";
import { once } from "node:events";
import { createServer } from "node:http";
import test from "node:test";
import { deskBrowser } from "../scripts/desk-browser.mjs";
import { browserType } from "./browser.mjs";

test("the second write identifies a permanently disabled form without bypassing it", async t => {
  const server = createServer((req, res) => {
    if (req.method === "POST") {
      received++;
      res.writeHead(201).end("{}");
      return;
    }
    res.writeHead(200, { "content-type": "text/html" }).end(`
      <input id="code"><button id="create">Create</button><div id="list"></div>
      <script>
        document.querySelector("#create").onclick = async function () {
          this.disabled = true;
          const code = document.querySelector("#code").value;
          await fetch("/api/trains", {method: "POST", headers: {"Content-Type":"application/json"},
            body: JSON.stringify({code})});
          document.querySelector("#list").textContent = code;
        };
      </script>`);
  });
  let received = 0;
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  t.after(() => server.close());
  const origin = "http://127.0.0.1:" + server.address().port;
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const { page, fill, submit } = await deskBrowser(browser, origin);
  await page.goto(origin);
  await fill({ code: "G1" });
  await submit("#create", "trains", { code: "G1" });
  await page.locator("#list", { hasText: "G1" }).waitFor();
  await fill({ code: "G2" });
  page.setDefaultTimeout(450);
  await assert.rejects(submit("#create", "trains", { code: "G2" }), /POST \/api\/trains: #create is still disabled/);
  assert.equal(received, 1);
});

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
