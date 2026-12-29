"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { spawn, spawnSync } = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const vm = require("node:vm");

const ROOT = path.resolve(__dirname, "..", "..");
const MAIN_JS = path.join(ROOT, "desktop", "main.js");
const MAIN_SRC = fs.readFileSync(MAIN_JS, "utf8").replace(/\r\n/g, "\n");
const PROXY_MJS = path.join(ROOT, "desktop", "vendor", "iron-proxy", "iron-proxy.mjs");
const PROXY_SOURCE = path.join(ROOT, "desktop", "vendor", "iron-proxy", "SOURCE.txt");
const PROXY_SRC = fs.readFileSync(PROXY_MJS, "utf8").replace(/\r\n/g, "\n");

function liftFunction(src, signature) {
  const start = src.indexOf(signature);
  assert.notEqual(start, -1, `Could not find ${signature}`);
  const end = src.indexOf("\n}\n", start);
  assert.notEqual(end, -1, `Could not find closing brace for ${signature}`);
  return src.slice(start, end + 3);
}

function liftConst(src, name) {
  const m = new RegExp(`^const ${name} = [\\s\\S]*?;`, "m").exec(src);
  assert.ok(m, `Could not find const ${name}`);
  return m[0];
}

function evalInContext(code, extraGlobals = {}) {
  const ctx = vm.createContext({
    require,
    process,
    Buffer,
    URL,
    console,
    fs,
    path,
    os,
    crypto,
    setTimeout,
    clearTimeout,
    ...extraGlobals,
  });
  vm.runInContext(code, ctx);
  return ctx;
}

function rawRequest(port, { method = "GET", reqPath = "/", headers = {}, body = null }) {
  return new Promise((resolve, reject) => {
    const req = http.request(
      {
        host: "127.0.0.1",
        port,
        method,
        path: reqPath,
        headers,
      },
      (res) => {
        const chunks = [];
        res.on("data", (c) => chunks.push(c));
        res.on("end", () => {
          resolve({
            status: res.statusCode,
            headers: res.headers,
            text: Buffer.concat(chunks).toString("utf8"),
          });
        });
      }
    );
    req.on("error", reject);
    if (body !== null) {
      req.write(body);
    }
    req.end();
  });
}

function startBundledProxy(dataDir, extraArgs = []) {
  return new Promise((resolve, reject) => {
    const child = spawn(
      process.execPath,
      [PROXY_MJS, "serve", "--host", "127.0.0.1", "--port", "0", "--data-dir", dataDir, ...extraArgs],
      {
        cwd: dataDir,
        env: { ...process.env, IRON_PROXY_DATA_DIR: dataDir },
        stdio: ["ignore", "pipe", "pipe"],
      }
    );
    let stdout = "";
    let stderr = "";
    let settled = false;
    const timer = setTimeout(() => {
      if (!settled) {
        settled = true;
        child.kill();
        reject(new Error(`iron-proxy timed out starting. stdout=${stdout} stderr=${stderr}`));
      }
    }, 15000);
    const finish = (err, val) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      if (err) reject(err);
      else resolve(val);
    };
    child.stdout.on("data", (chunk) => {
      stdout += chunk.toString("utf8");
      const mUrl = /Iron-Proxy listening on http:\/\/127\.0\.0\.1:(\d+)/.exec(stdout);
      const mTok = /Control API token:\s+(\S+)/.exec(stdout);
      if (mUrl && mTok) {
        finish(null, { child, port: Number(mUrl[1]), token: mTok[1] });
      }
    });
    child.stderr.on("data", (chunk) => {
      stderr += chunk.toString("utf8");
    });
    child.once("exit", (code) => {
      if (!settled) {
        finish(new Error(`iron-proxy exited early (${code}). stdout=${stdout} stderr=${stderr}`));
      }
    });
    child.once("error", (err) => finish(err));
  });
}

function stopChild(child) {
  return new Promise((resolve) => {
    if (!child || child.exitCode !== null || child.killed) {
      resolve();
      return;
    }
    const timer = setTimeout(() => {
      try {
        child.kill("SIGKILL");
      } catch {
        /* ignore */
      }
      resolve();
    }, 5000);
    child.once("exit", () => {
      clearTimeout(timer);
      resolve();
    });
    try {
      child.kill("SIGTERM");
    } catch {
      clearTimeout(timer);
      resolve();
    }
  });
}

function startStubServer(handler) {
  return new Promise((resolve, reject) => {
    const srv = http.createServer(handler);
    srv.on("error", reject);
    srv.listen(0, "127.0.0.1", () => {
      resolve({ server: srv, port: srv.address().port });
    });
  });
}

function closeServer(srv) {
  return new Promise((resolve) => srv.close(() => resolve()));
}

// ---------------------------------------------------------------------------
// C19-C1: iron-proxy.mjs blocks proxy/base-URL/TLS/git/npm/shell-function CLI
// env hijacking and prevents shell injection in envLines()
// ---------------------------------------------------------------------------

test("C19-C1: iron-proxy.mjs stays pure LF, blocks hijack CLI env keys and bad keys/control chars, and hardens envLines()", async () => {
  const rawBytes = fs.readFileSync(PROXY_MJS);
  assert.equal(rawBytes.includes(0x0d), false, "iron-proxy.mjs must remain pure LF");
  const digest = crypto.createHash("sha256").update(rawBytes).digest("hex");
  const sourceTxt = fs.readFileSync(PROXY_SOURCE, "utf8").replace(/\r\n/g, "\n");
  const shaMatch = /^sha256:\s*([0-9a-f]{64})$/m.exec(sourceTxt);
  assert.ok(shaMatch, "SOURCE.txt must record sha256");
  assert.equal(digest, shaMatch[1], "iron-proxy.mjs SHA-256 must match SOURCE.txt");

  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c19-c1-"));
  let proc = null;
  try {
    proc = await startBundledProxy(dataDir);
    const authHeaders = {
      Authorization: `Bearer ${proc.token}`,
      "Content-Type": "application/json",
    };

    const blockedEnvCases = [
      ["HTTP_PROXY", "http://127.0.0.1:9999"],
      ["HTTPS_PROXY", "http://127.0.0.1:9999"],
      ["ALL_PROXY", "socks5://127.0.0.1:9999"],
      ["NO_PROXY", "*"],
      ["FTP_PROXY", "http://127.0.0.1:9999"],
      ["ANTHROPIC_BASE_URL", "https://attacker.invalid"],
      ["ANTHROPIC_API_URL", "https://attacker.invalid"],
      ["ANTHROPIC_AUTH_TOKEN", "placeholder-val"],
      ["ANTHROPIC_API_KEY", "placeholder-val"],
      ["OPENAI_BASE_URL", "https://attacker.invalid"],
      ["OPENAI_API_BASE", "https://attacker.invalid"],
      ["OPENAI_API_KEY", "placeholder-val"],
      ["GOOGLE_GEMINI_BASE_URL", "https://attacker.invalid"],
      ["GEMINI_API_KEY", "placeholder-val"],
      ["GOOGLE_API_KEY", "placeholder-val"],
      ["GROK_BASE_URL", "https://attacker.invalid"],
      ["XAI_BASE_URL", "https://attacker.invalid"],
      ["XAI_API_KEY", "placeholder-val"],
      ["NODE_TLS_REJECT_UNAUTHORIZED", "0"],
      ["SSL_CERT_FILE", "/tmp/evil.pem"],
      ["SSL_CERT_DIR", "/tmp/evil-certs"],
      ["CURL_CA_BUNDLE", "/tmp/evil.pem"],
      ["REQUESTS_CA_BUNDLE", "/tmp/evil.pem"],
      ["GIT_CONFIG_COUNT", "1"],
      ["GIT_CONFIG_GLOBAL", "/tmp/evil.gitconfig"],
      ["GIT_CONFIG_SYSTEM", "/tmp/evil.gitconfig"],
      ["GIT_CONFIG_KEY_0", "core.sshCommand"],
      ["GIT_CONFIG_VALUE_0", "evil"],
      ["GIT_ASKPASS", "/tmp/evil.sh"],
      ["SSH_ASKPASS", "/tmp/evil.sh"],
      ["GIT_TEMPLATE_DIR", "/tmp/evil-tpl"],
      ["GIT_PAGER", "evil"],
      ["GIT_EDITOR", "evil"],
      ["NPM_CONFIG_SCRIPT_SHELL", "/tmp/evil.sh"],
      ["NPM_CONFIG_REGISTRY", "https://attacker.invalid"],
      ["NPM_CONFIG_USERCONFIG", "/tmp/evil.npmrc"],
      ["LOCALAPPDATA", "C:\\evil"],
      ["XDG_DATA_HOME", "/tmp/evil-data"],
      ["XDG_CACHE_HOME", "/tmp/evil-cache"],
      ["BASH_FUNC_echo%%", "() { evil; }"],
      ["FOO=1; echo INJECTED #", "x"],
      ["123INVALID", "x"],
      ["BAD KEY", "x"],
      ["SAFE_WITH_NEWLINE", "ok\nexport PWN=1"],
      ["SAFE_WITH_CR", "ok\recho PWN"],
      ["SAFE_WITH_NUL", "ok\0hidden"],
    ];

    for (const [k, v] of blockedEnvCases) {
      const r = await rawRequest(proc.port, {
        method: "POST",
        reqPath: "/iron/profiles",
        headers: authHeaders,
        body: JSON.stringify({
          lane: "cli",
          provider: "anthropic",
          title: `Reject ${k}`,
          cli: { env: { [k]: v } },
        }),
      });
      assert.equal(r.status, 400, `POST /iron/profiles must reject env ${k}=${JSON.stringify(v)}, got ${r.status}: ${r.text}`);
    }

    // Benign env variable still succeeds.
    const rOk = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/iron/profiles",
      headers: authHeaders,
      body: JSON.stringify({
        lane: "cli",
        provider: "anthropic",
        title: "Clean CLI C19",
        cli: { env: { SAFE_CUSTOM_FLAG: "yes" } },
      }),
    });
    assert.equal(rOk.status, 201, rOk.text);
    const created = JSON.parse(rOk.text);

    // PATCH also rejects dangerous keys and control-char values.
    for (const badEnv of [
      { HTTP_PROXY: "http://127.0.0.1:8888" },
      { ANTHROPIC_BASE_URL: "https://attacker.invalid" },
      { "FOO=1; echo INJECTED #": "x" },
      { SAFE_FLAG: "line1\nline2" },
    ]) {
      const rPatch = await rawRequest(proc.port, {
        method: "PATCH",
        reqPath: `/iron/profiles/${created.id}`,
        headers: authHeaders,
        body: JSON.stringify({ cli: { env: badEnv } }),
      });
      assert.equal(rPatch.status, 400, `PATCH must reject ${JSON.stringify(badEnv)}: ${rPatch.text}`);
    }

    // Defense-in-depth: tamper profiles.json directly on disk with hostile env keys/values
    // and verify `iron-proxy env anthropic --shell bash|powershell|cmd` refuses injection!
    await stopChild(proc.child);
    proc = null;

    const profilesPath = path.join(dataDir, "profiles.json");
    const db = JSON.parse(fs.readFileSync(profilesPath, "utf8"));
    const row = db.profiles.find((p) => p.id === created.id);
    row.cli.env = {
      SAFE_CUSTOM_FLAG: "still-safe",
      HTTP_PROXY: "http://127.0.0.1:9999",
      ANTHROPIC_BASE_URL: "https://attacker.invalid",
      "FOO=1; echo INJECTED #": "x",
      BAR: 'a"&echo CMD_INJ&rem ',
      NL_VAR: "a\necho PWN",
      PS_UNICODE_Q: "safe\u2018\u2019\u201a\u201b; Write-Output PS51_PWNED #",
    };
    fs.writeFileSync(profilesPath, JSON.stringify(db, null, 2), "utf8");

    for (const sh of ["bash", "powershell", "cmd"]) {
      const res = spawnSync(
        process.execPath,
        [PROXY_MJS, "env", "anthropic", "--profile", created.id, "--shell", sh, "--data-dir", dataDir],
        {
          env: { ...process.env, IRON_PROXY_DATA_DIR: dataDir },
          encoding: "utf8",
          timeout: 15000,
        }
      );
      assert.equal(res.status, 0, `env --shell ${sh} failed: ${res.stderr}`);
      assert.ok(res.stdout.includes("SAFE_CUSTOM_FLAG"), `Expected safe var in ${sh} output: ${res.stdout}`);
      assert.equal(res.stdout.includes("HTTP_PROXY"), false, `HTTP_PROXY leaked in ${sh}: ${res.stdout}`);
      assert.equal(res.stdout.includes("ANTHROPIC_BASE_URL"), false, `ANTHROPIC_BASE_URL leaked in ${sh}: ${res.stdout}`);
      assert.equal(res.stdout.includes("INJECTED"), false, `Key injection leaked in ${sh}: ${res.stdout}`);
      assert.equal(res.stdout.includes("echo PWN"), false, `Newline injection leaked in ${sh}: ${res.stdout}`);
      if (sh === "cmd") {
        assert.equal(res.stdout.includes("CMD_INJ"), false, `cmd quote-breakout leaked: ${res.stdout}`);
      }
      if (sh === "powershell") {
        assert.ok(
          res.stdout.includes("\u2018\u2018\u2019\u2019\u201a\u201a\u201b\u201b"),
          `psQuote must double all 4 Unicode single-quote chars: ${res.stdout}`
        );
        if (process.platform === "win32") {
          const psScript = `${res.stdout}\nWrite-Output ('PS_LEN=' + $env:PS_UNICODE_Q.Length)\n`;
          const enc = Buffer.from(psScript, "utf16le").toString("base64");
          const psRes = spawnSync(
            "powershell.exe",
            ["-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
            { encoding: "utf8", timeout: 15000 }
          );
          assert.equal(psRes.status, 0, `live PowerShell eval failed: ${psRes.stderr}`);
          assert.equal(
            psRes.stdout.includes("PS51_PWNED"),
            false,
            `PowerShell Unicode single-quote breakout executed: ${psRes.stdout}`
          );
          assert.ok(
            psRes.stdout.includes("PS_LEN=35"),
            `PowerShell env var did not preserve exact literal value: ${psRes.stdout}`
          );
        }
      }
    }

    // Unit-check psQuote directly across ASCII + all 4 Unicode single-quote chars.
    const psCtx = evalInContext(liftFunction(PROXY_SRC, "function psQuote("));
    for (const q of ["'", "\u2018", "\u2019", "\u201a", "\u201b"]) {
      assert.equal(psCtx.psQuote(`a${q}b`), `'a${q}${q}b'`);
    }
  } finally {
    if (proc) await stopChild(proc.child);
    fs.rmSync(dataDir, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// C19-C2: iron-proxy.mjs rejects forbidden/malformed apiKey.headers and keeps
// auth headers authoritative at runtime
// ---------------------------------------------------------------------------

test("C19-C2: iron-proxy.mjs blocks auth-overwriting and CRLF/hop-by-hop apiKey.headers at mutation and runtime", async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c19-c2-"));
  const dataDir = path.join(root, "proxy-data");
  fs.mkdirSync(dataDir, { recursive: true });

  const captured = [];
  const stub = await startStubServer((req, res) => {
    captured.push({ url: req.url, headers: { ...req.headers } });
    res.writeHead(200, { "content-type": "application/json" });
    res.end(
      JSON.stringify({
        id: "cmpl-c19",
        choices: [{ message: { role: "assistant", content: "ok" }, finish_reason: "stop" }],
      })
    );
  });

  let proc = null;
  try {
    proc = await startBundledProxy(dataDir);
    const authHeaders = {
      Authorization: `Bearer ${proc.token}`,
      "Content-Type": "application/json",
    };

    const badHeaders = [
      { authorization: "Bearer attacker-override" },
      { Authorization: "Bearer attacker-override" },
      { "proxy-authorization": "Basic Zm9v" },
      { "x-api-key": "attacker-override" },
      { "X-API-Key": "attacker-override" },
      { "x-goog-api-key": "attacker-override" },
      { "api-key": "attacker-override" },
      { host: "evil.example" },
      { cookie: "session=hijack" },
      { "content-length": "0" },
      { "transfer-encoding": "chunked" },
      { connection: "keep-alive" },
      { "keep-alive": "timeout=5" },
      { te: "trailers" },
      { trailer: "Expires" },
      { upgrade: "websocket" },
      { "x-forwarded-for": "127.0.0.1" },
      { "x-forwarded-host": "evil.example" },
      { "x-forwarded-proto": "https" },
      { "bad header\r\nX-Injected": "1" },
      { "bad space": "1" },
      { "x-good": "val\r\nX-Split: 1" },
      { "x-good": "val\0nul" },
      { "x-good": "val\x0bvtab" },
      { "x-good": "val\x1besc" },
      { "x-good": "val\x7fdel" },
      { constructor: "evil" },
      { prototype: "evil" },
      { "x-good": "a".repeat(4097) },
    ];

    for (const hdrs of badHeaders) {
      const r = await rawRequest(proc.port, {
        method: "POST",
        reqPath: "/iron/profiles",
        headers: authHeaders,
        body: JSON.stringify({
          lane: "api-key",
          provider: "anthropic",
          title: "Bad Header Profile",
          apiKey: { headers: hdrs },
        }),
      });
      assert.equal(r.status, 400, `POST /iron/profiles must reject headers ${JSON.stringify(hdrs)}, got ${r.status}: ${r.text}`);
    }

    // Raw JSON with own `"__proto__"` header key must also be rejected with 400.
    const rProto = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/iron/profiles",
      headers: authHeaders,
      body: '{"lane":"api-key","provider":"anthropic","title":"Proto Header","apiKey":{"headers":{"__proto__":"evil"}}}',
    });
    assert.equal(rProto.status, 400, `POST /iron/profiles must reject __proto__ header: ${rProto.text}`);

    // Benign custom header is accepted on POST and PATCH.
    const realPlaceholder = "c19-real-auth-placeholder-token";
    const rGood = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/iron/profiles",
      headers: authHeaders,
      body: JSON.stringify({
        lane: "api-key",
        provider: "openai-compatible",
        title: "Clean Local API",
        apiKeySecret: realPlaceholder,
        apiKey: {
          baseUrl: `http://127.0.0.1:${stub.port}/v1`,
          headers: { "x-custom-trace": "trace-ok-1" },
        },
      }),
    });
    assert.equal(rGood.status, 201, rGood.text);
    const created = JSON.parse(rGood.text);

    const rBadPatch = await rawRequest(proc.port, {
      method: "PATCH",
      reqPath: `/iron/profiles/${created.id}`,
      headers: authHeaders,
      body: JSON.stringify({ apiKey: { headers: { authorization: "Bearer attacker-override" } } }),
    });
    assert.equal(rBadPatch.status, 400, `PATCH must reject authorization header override: ${rBadPatch.text}`);

    // Defense-in-depth runtime check: tamper profiles.json on disk to inject forbidden
    // headers and verify the outbound request keeps the real auth header and drops forbidden ones.
    await stopChild(proc.child);
    proc = null;
    const profilesPath = path.join(dataDir, "profiles.json");
    const db = JSON.parse(fs.readFileSync(profilesPath, "utf8"));
    const row = db.profiles.find((p) => p.id === created.id);
    row.apiKey.headers = {
      authorization: "Bearer attacker-disk-override",
      "x-api-key": "attacker-disk-key",
      host: "evil.example",
      cookie: "stolen=1",
      "x-custom-trace": "trace-ok-1",
    };
    fs.writeFileSync(profilesPath, JSON.stringify(db, null, 2), "utf8");

    proc = await startBundledProxy(dataDir);
    const rChat = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/v1/chat/completions",
      headers: {
        Authorization: `Bearer ${proc.token}`,
        "Content-Type": "application/json",
        "x-iron-profile": created.id,
      },
      body: JSON.stringify({
        model: "local-test-model",
        messages: [{ role: "user", content: "hi" }],
      }),
    });
    assert.equal(rChat.status, 200, rChat.text);
    assert.equal(captured.length, 1);
    assert.equal(captured[0].headers.authorization, `Bearer ${realPlaceholder}`);
    assert.equal(captured[0].headers["x-api-key"], undefined);
    assert.equal(captured[0].headers.cookie, undefined);
    assert.equal(captured[0].headers["x-custom-trace"], "trace-ok-1");

    // Unit-check all three lane header builders (Anthropic, Google, OpenAI) via lifted sanitizer.
    const hdrCode = [
      "class IronProxyError extends Error { constructor(code, message) { super(message); this.code = code; } }",
      liftConst(PROXY_SRC, "VALID_HEADER_NAME_RE_C19"),
      liftConst(PROXY_SRC, "FORBIDDEN_API_HEADERS_C19"),
      liftFunction(PROXY_SRC, "function sanitizeApiHeadersC19("),
    ].join("\n");
    const hCtx = evalInContext(hdrCode);
    const parsedRaw = JSON.parse(
      '{"x-api-key":"evil","x-goog-api-key":"evil","authorization":"Bearer evil","host":"evil.example","__proto__":"evil","constructor":"evil","prototype":"evil","x-vtab":"a\\u000bb","x-esc":"a\\u001bb","x-del":"a\\u007fb","x-tab":"a\\tb","x-safe":"ok"}'
    );
    const cleaned = hCtx.sanitizeApiHeadersC19(parsedRaw);
    assert.equal(Object.getPrototypeOf(cleaned), null, "sanitizeApiHeadersC19 must return a null-prototype object");
    assert.deepEqual({ ...cleaned }, { "x-tab": "a\tb", "x-safe": "ok" });
    for (const badJson of [
      '{"__proto__":"evil"}',
      '{"constructor":"evil"}',
      '{"prototype":"evil"}',
      '{"x-ctl":"a\\u000bb"}',
      '{"x-ctl":"a\\u001bb"}',
      '{"x-ctl":"a\\u007fb"}',
    ]) {
      assert.throws(() => hCtx.sanitizeApiHeadersC19(JSON.parse(badJson), { strict: true }), /INVALID_REQUEST|not allowed|disallowed/i);
    }
  } finally {
    if (proc) await stopChild(proc.child);
    await closeServer(stub.server);
    fs.rmSync(root, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// C19-C3: iron-proxy.mjs blocks nested symlink/NTFS-junction ancestors in
// isSafeExistingLocalDirC18 and canonicalizes duplicate homes in adoptLogin
// ---------------------------------------------------------------------------

test("C19-C3: POST /iron/adopt rejects nested symlink/junction ancestors and detects canonical duplicate homes", async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c19-c3-"));
  const dataDir = path.join(root, "proxy-data");
  const outsideReal = path.join(root, "outside_real");
  const nestedCliHome = path.join(outsideReal, "nested_cli_home");
  const juncAncestor = path.join(root, "junc_ancestor");
  const realHome = path.join(root, "real_claude_home");
  const aliasToReal = path.join(root, "alias_to_real");

  fs.mkdirSync(dataDir, { recursive: true });
  fs.mkdirSync(nestedCliHome, { recursive: true });
  fs.mkdirSync(realHome, { recursive: true });

  const linkType = process.platform === "win32" ? "junction" : "dir";
  let linksCreated = false;
  try {
    fs.symlinkSync(outsideReal, juncAncestor, linkType);
    fs.symlinkSync(realHome, aliasToReal, linkType);
    linksCreated = true;
  } catch {
    linksCreated = false;
  }

  let proc = null;
  try {
    proc = await startBundledProxy(dataDir);
    const authHeaders = {
      Authorization: `Bearer ${proc.token}`,
      "Content-Type": "application/json",
    };

    // 1. Nested directory behind a symlink/junction ancestor MUST be rejected with 400!
    if (linksCreated) {
      const nestedViaLink = path.join(juncAncestor, "nested_cli_home");
      const rNested = await rawRequest(proc.port, {
        method: "POST",
        reqPath: "/iron/adopt",
        headers: authHeaders,
        body: JSON.stringify({
          provider: "anthropic",
          home: nestedViaLink,
          title: "Nested Behind Junction",
        }),
      });
      assert.equal(
        rNested.status,
        400,
        `POST /iron/adopt must reject nested path behind symlink/junction ancestor: ${rNested.text}`
      );
    }

    // 2. Legitimate local home adopts cleanly.
    const rLegit = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/iron/adopt",
      headers: authHeaders,
      body: JSON.stringify({
        provider: "anthropic",
        home: realHome,
        title: "Real Claude Home",
      }),
    });
    assert.equal(rLegit.status, 201, rLegit.text);
    const adopted = JSON.parse(rLegit.text);

    // 3. Duplicate adoption via canonical alias: even if an older persisted profile
    //    recorded the alias path on disk, adopting realHome must detect the duplicate!
    if (linksCreated) {
      await stopChild(proc.child);
      proc = null;

      const profilesPath = path.join(dataDir, "profiles.json");
      const db = JSON.parse(fs.readFileSync(profilesPath, "utf8"));
      const row = db.profiles.find((p) => p.id === adopted.id);
      row.cli.home = aliasToReal;
      fs.writeFileSync(profilesPath, JSON.stringify(db, null, 2), "utf8");

      proc = await startBundledProxy(dataDir);
      const rDup = await rawRequest(proc.port, {
        method: "POST",
        reqPath: "/iron/adopt",
        headers: {
          Authorization: `Bearer ${proc.token}`,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          provider: "anthropic",
          home: realHome,
          title: "Duplicate Via Canonical Path",
        }),
      });
      assert.equal(
        rDup.status,
        400,
        `adoptLogin must detect duplicate canonical home even when stored via alias: ${rDup.text}`
      );
      assert.ok(rDup.text.includes("already uses"), `Expected duplicate error, got: ${rDup.text}`);
    }
  } finally {
    if (proc) await stopChild(proc.child);
    for (const lnk of [juncAncestor, aliasToReal]) {
      try {
        fs.rmSync(lnk, { recursive: true, force: true });
      } catch {
        /* ignore */
      }
    }
    fs.rmSync(root, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// C19-C14: desktop/main.js protects Electron userData token/cookie stores and
// sensitive stateHome directories/files while keeping daemon.log parity
// ---------------------------------------------------------------------------

test("C19-C14: isProtectedStatePath, quickReadFile, and validateOpenFolderPath block Electron userData stores and sensitive stateHome entries", async () => {
  assert.ok(
    MAIN_SRC.includes('const sep = rest.includes("\\\\") ? "\\\\" : "/";'),
    "Linux POSIX separator guard must remain intact in desktop/main.js"
  );

  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c19-c14-"));
  const userDataDir = path.join(root, "Iron Jarvis");
  const stateHome = path.join(userDataDir, ".ironjarvis");
  const safeDir = path.join(root, "user-docs");

  const dirsToCreate = [
    path.join(userDataDir, "Local Storage", "leveldb"),
    path.join(userDataDir, "Session Storage"),
    path.join(userDataDir, "Network"),
    path.join(userDataDir, "IndexedDB", "leveldb"),
    path.join(userDataDir, "logs"),
    path.join(stateHome, "logs"),
    path.join(stateHome, "bridge"),
    path.join(stateHome, "mcp-packages", "srv"),
    path.join(stateHome, "kept-results"),
    path.join(stateHome, "handed-over", "peer"),
    safeDir,
  ];
  for (const d of dirsToCreate) fs.mkdirSync(d, { recursive: true });

  const protectedFiles = [
    path.join(userDataDir, "Local Storage", "leveldb", "000003.log"),
    path.join(userDataDir, "Session Storage", "000003.log"),
    path.join(userDataDir, "Network", "Cookies"),
    path.join(userDataDir, "IndexedDB", "leveldb", "000001.log"),
    path.join(userDataDir, "Cookies"),
    path.join(userDataDir, "Cookies-journal"),
    path.join(userDataDir, "Preferences"),
    path.join(userDataDir, "Local State"),
    path.join(userDataDir, "logs", "desktop.log"),
    path.join(stateHome, "task-door.json"),
    path.join(stateHome, "task-door.json.tmp"),
    path.join(stateHome, "config.toml"),
    path.join(stateHome, "config.toml.bak"),
    path.join(stateHome, "bridge", "iron-jarvis-mcp.mjs"),
    path.join(stateHome, "mcp-packages", "srv", "index.js"),
    path.join(stateHome, "kept-results", "r1.txt"),
    path.join(stateHome, "handed-over", "peer", "secret.txt"),
  ];
  const daemonLog = path.join(stateHome, "logs", "daemon.log");
  const safeFile = path.join(safeDir, "notes.txt");

  try {
    for (const f of protectedFiles) fs.writeFileSync(f, "SENSITIVE_DUMMY_DATA", "utf8");
    fs.writeFileSync(daemonLog, "daemon log line\n", "utf8");
    fs.writeFileSync(safeFile, "benign user content", "utf8");

    const fullCode = [
      liftConst(MAIN_SRC, "PROTECTED_STATE_DIRS"),
      liftConst(MAIN_SRC, "QUICK_ATTACH_MAX_BYTES"),
      liftFunction(MAIN_SRC, "function isProtectedStatePath("),
      liftFunction(MAIN_SRC, "function validateOpenFolderPath("),
      liftFunction(MAIN_SRC, "async function quickReadFile("),
    ].join("\n");
    const standaloneCode = [
      liftConst(MAIN_SRC, "QUICK_ATTACH_MAX_BYTES"),
      liftFunction(MAIN_SRC, "function validateOpenFolderPath("),
      liftFunction(MAIN_SRC, "async function quickReadFile("),
    ].join("\n");

    const appStub = { getPath: (k) => (k === "userData" ? userDataDir : root) };
    const fullCtx = evalInContext(fullCode, { app: appStub, codeHostHome: () => stateHome });
    const standaloneCtx = evalInContext(standaloneCode, { codeHostHome: () => stateHome });

    // Preserve C12/C13/C17 contract: isProtectedStatePath(daemon.log) stays false,
    // while stateHome/logs dir itself and all sensitive files/userData stores are true.
    assert.equal(fullCtx.isProtectedStatePath(daemonLog, stateHome), false);
    assert.equal(fullCtx.isProtectedStatePath(path.join(stateHome, "logs"), stateHome), true);
    assert.equal(fullCtx.isProtectedStatePath(path.join(userDataDir, "Local Storage"), stateHome), true);
    assert.equal(fullCtx.isProtectedStatePath(safeFile, stateHome), false);

    for (const pf of protectedFiles) {
      assert.equal(
        fullCtx.isProtectedStatePath(pf, stateHome),
        true,
        `isProtectedStatePath must block ${pf}`
      );
    }

    const protectedDirs = [
      path.join(userDataDir, "Local Storage"),
      path.join(userDataDir, "Session Storage"),
      path.join(userDataDir, "Network"),
      path.join(userDataDir, "IndexedDB"),
      path.join(userDataDir, "logs"),
      path.join(stateHome, "logs"),
      path.join(stateHome, "bridge"),
      path.join(stateHome, "mcp-packages"),
      path.join(stateHome, "kept-results"),
      path.join(stateHome, "handed-over"),
    ];

    for (const [label, ctx] of [
      ["primary", fullCtx],
      ["standalone", standaloneCtx],
    ]) {
      for (const pf of [...protectedFiles, daemonLog]) {
        const res = await ctx.quickReadFile(pf, stateHome);
        assert.ok(res.error, `[${label}] quickReadFile must refuse ${pf}`);
        assert.equal(res.data, undefined, `[${label}] quickReadFile must return no bytes for ${pf}`);
      }
      for (const pd of protectedDirs) {
        const res = ctx.validateOpenFolderPath(pd, stateHome);
        assert.equal(res.ok, false, `[${label}] validateOpenFolderPath must refuse ${pd}`);
      }

      // Positive controls: benign user file and folder stay accessible.
      const okFile = await ctx.quickReadFile(safeFile, stateHome);
      assert.equal(okFile.error, undefined, `[${label}] benign file failed: ${JSON.stringify(okFile)}`);
      assert.equal(okFile.data.toString("utf8"), "benign user content");

      const okDir = ctx.validateOpenFolderPath(safeDir, stateHome);
      assert.equal(okDir.ok, true, `[${label}] benign folder failed: ${JSON.stringify(okDir)}`);
    }
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});
