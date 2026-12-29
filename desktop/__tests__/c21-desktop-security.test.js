"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { spawn, spawnSync } = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const http = require("node:http");
const net = require("node:net");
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
    if (body !== null) req.write(body);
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

function makeDirLink(linkPath, targetDir) {
  if (process.platform === "win32") {
    const res = spawnSync("cmd", ["/c", "mklink", "/J", linkPath, targetDir], { encoding: "utf8" });
    return res.status === 0;
  }
  try {
    fs.symlinkSync(targetDir, linkPath, "dir");
    return true;
  } catch {
    return false;
  }
}

function removeDirLink(linkPath) {
  if (process.platform === "win32") {
    spawnSync("cmd", ["/c", "rmdir", linkPath], { encoding: "utf8" });
  } else {
    try {
      fs.unlinkSync(linkPath);
    } catch {
      /* ignore */
    }
  }
}

class FakeIronProxyError extends Error {
  constructor(code, msg) {
    super(msg);
    this.code = code;
  }
}

// ---------------------------------------------------------------------------
// C21-C1: iron-proxy.mjs escapeCmdCommand / escapeCmdArgument / buildLaunch
// reject CR/LF/NUL on Windows .cmd/.bat shims & safely resolve npm shims
// ---------------------------------------------------------------------------

test("C21-C1: iron-proxy.mjs stays pure LF with matching SOURCE.txt, rejects CR/LF/NUL in cmd.exe launches, and resolves safe npm .cmd shims directly", () => {
  const rawBytes = fs.readFileSync(PROXY_MJS);
  assert.equal(rawBytes.includes(0x0d), false, "iron-proxy.mjs must remain pure LF (0 CR bytes)");
  const rawSourceBytes = fs.readFileSync(PROXY_SOURCE);
  assert.equal(rawSourceBytes.includes(0x0d), false, "SOURCE.txt must remain pure LF (0 CR bytes)");
  const digest = crypto.createHash("sha256").update(rawBytes).digest("hex");
  const sourceTxt = fs.readFileSync(PROXY_SOURCE, "utf8").replace(/\r\n/g, "\n");
  const shaMatch = /^sha256:\s*([0-9a-f]{64})$/m.exec(sourceTxt);
  assert.ok(shaMatch, "SOURCE.txt must record sha256");
  assert.equal(digest, shaMatch[1], "iron-proxy.mjs SHA-256 must match SOURCE.txt");
  assert.ok(
    PROXY_SRC.includes('if (sub === "adopt" && method === "POST")'),
    "POST /iron/adopt route must remain preserved"
  );

  const launchCode = [
    'var CMD_META = /([()\\][%!^"`<>&|;, *?])/g;',
    liftFunction(PROXY_SRC, "function escapeCmdCommand("),
    liftFunction(PROXY_SRC, "function escapeCmdArgument("),
    liftFunction(PROXY_SRC, "function buildLaunch("),
  ].join("\n");
  const ctx = evalInContext(launchCode, {
    IronProxyError: FakeIronProxyError,
    lstatSyncC21: fs.lstatSync,
    readFileSyncC21: fs.readFileSync,
    realpathSyncC21: fs.realpathSync,
    dirnameC21: path.dirname,
    resolveC21: path.resolve,
  });

  // 1. escapeCmdCommand and escapeCmdArgument reject CR, LF, and NUL.
  for (const bad of ["C:\\npm\\claude.cmd\necho PWN", "C:\\npm\\claude.cmd\recho PWN", "C:\\npm\\claude.cmd\0x"]) {
    assert.throws(
      () => ctx.escapeCmdCommand(bad),
      (err) => err instanceof FakeIronProxyError && err.code === "INVALID_REQUEST",
      `escapeCmdCommand must reject ${JSON.stringify(bad)}`
    );
  }
  for (const badArg of [
    "hello\necho INJECTED",
    "hello\r\necho %USERNAME%",
    "hello\0hidden",
    "<system>\nbe safe\n</system>\n\nhello",
  ]) {
    assert.throws(
      () => ctx.escapeCmdArgument(badArg),
      (err) => err instanceof FakeIronProxyError && err.code === "INVALID_REQUEST",
      `escapeCmdArgument must reject ${JSON.stringify(badArg)}`
    );
  }

  // 2. buildLaunch falling back to cmd.exe MUST reject CR/LF/NUL in command, args, and comspec.
  assert.throws(
    () =>
      ctx.buildLaunch(
        "C:\\nonexistent\\npm\\gemini.cmd",
        ["-p", "hello\necho INJECTED\r\necho %USERNAME%"],
        "win32",
        "cmd.exe"
      ),
    (err) => err instanceof FakeIronProxyError && err.code === "INVALID_REQUEST"
  );
  assert.throws(
    () => ctx.buildLaunch("C:\\nonexistent\\npm\\claude.cmd\necho PWN", ["-p", "ok"], "win32", "cmd.exe"),
    (err) => err instanceof FakeIronProxyError && err.code === "INVALID_REQUEST"
  );
  assert.throws(
    () => ctx.buildLaunch("C:\\nonexistent\\npm\\claude.cmd", ["-p", "ok"], "win32", "cmd.exe\necho PWN"),
    (err) => err instanceof FakeIronProxyError && err.code === "INVALID_REQUEST"
  );
  assert.throws(
    () => ctx.buildLaunch("/usr/bin/claude", ["-p", "bad\0arg"], "linux", "cmd.exe"),
    (err) => err instanceof FakeIronProxyError && err.code === "INVALID_REQUEST"
  );

  // Positive control: single-line safe args on .cmd still produce a valid cmd.exe launch spec,
  // and non-.cmd binaries still allow multiline args safely (no cmd.exe shell parsing).
  const singleLine = ctx.buildLaunch("C:\\nonexistent\\npm\\claude.cmd", ["-p", "hello & safe"], "win32", "cmd.exe");
  assert.equal(singleLine.command, "cmd.exe");
  assert.equal(singleLine.windowsVerbatimArguments, true);
  assert.equal(/[\r\n\0]/.test(singleLine.args.join(" ")), false);

  const directExe = ctx.buildLaunch("C:\\tools\\claude.exe", ["-p", "line1\nline2"], "win32", "cmd.exe");
  assert.equal(directExe.command, "C:\\tools\\claude.exe");
  assert.deepEqual([...directExe.args], ["-p", "line1\nline2"]);

  // 3. Verified npm-style .cmd shim on disk resolves directly to node + .js without cmd.exe,
  //    while escaping traversal / symlink / junction targets fall back and fail closed on newlines.
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c21-c1-"));
  const npmDir = path.join(root, "npm");
  const pkgDir = path.join(npmDir, "node_modules", "@demo", "cli");
  const outsideDir = path.join(root, "outside");
  fs.mkdirSync(pkgDir, { recursive: true });
  fs.mkdirSync(outsideDir, { recursive: true });
  const linkPkg = path.join(npmDir, "node_modules", "linked-cli");
  let madeLink = false;
  try {
    const cliJs = path.join(pkgDir, "cli.js");
    fs.writeFileSync(cliJs, "console.log(JSON.stringify(process.argv.slice(2)));\n", "utf8");
    const goodCmd = path.join(npmDir, "gemini.cmd");
    fs.writeFileSync(
      goodCmd,
      [
        "@ECHO off",
        "SETLOCAL",
        'endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  "%dp0%\\node_modules\\@demo\\cli\\cli.js" %*',
        "",
      ].join("\r\n"),
      "utf8"
    );

    const resolvedLaunch = ctx.buildLaunch(goodCmd, ["-p", "line1\nline2\r\n%USERNAME%"], "win32", "cmd.exe");
    assert.notEqual(resolvedLaunch.command.toLowerCase(), "cmd.exe", "Safe npm .cmd shim must bypass cmd.exe");
    assert.equal(path.resolve(resolvedLaunch.args[0]), fs.realpathSync(cliJs));
    assert.deepEqual([...resolvedLaunch.args.slice(1)], ["-p", "line1\nline2\r\n%USERNAME%"]);

    // Execute the resolved node launch directly to prove multiline args arrive verbatim!
    const execRes = spawnSync(resolvedLaunch.command, [...resolvedLaunch.args], {
      encoding: "utf8",
      timeout: 15000,
    });
    assert.equal(execRes.status, 0, execRes.stderr);
    assert.deepEqual(JSON.parse(execRes.stdout.trim()), ["-p", "line1\nline2\r\n%USERNAME%"]);

    // POSIX path-separator parity (Linux/macOS CI): buildLaunch with path.posix helpers
    // MUST resolve Windows-style `%dp0%\node_modules\...\cli.js` without literal backslashes!
    const posixFiles = new Map([
      ["/tmp/ij/npm/gemini.cmd", { isFile: true, isDir: false, size: 128, text: '@ECHO off\r\n"%_prog%" "%dp0%\\node_modules\\@demo\\cli\\cli.js" %*\r\n' }],
      ["/tmp/ij/npm", { isFile: false, isDir: true, size: 0 }],
      ["/tmp/ij/npm/node_modules", { isFile: false, isDir: true, size: 0 }],
      ["/tmp/ij/npm/node_modules/@demo", { isFile: false, isDir: true, size: 0 }],
      ["/tmp/ij/npm/node_modules/@demo/cli", { isFile: false, isDir: true, size: 0 }],
      ["/tmp/ij/npm/node_modules/@demo/cli/cli.js", { isFile: true, isDir: false, size: 32 }],
    ]);
    const posixCtx = evalInContext(launchCode, {
      IronProxyError: FakeIronProxyError,
      process: { ...process, execPath: "/usr/bin/node" },
      lstatSyncC21: (p) => {
        const entry = posixFiles.get(p);
        if (!entry) {
          const e = new Error(`ENOENT: ${p}`);
          e.code = "ENOENT";
          throw e;
        }
        return { isSymbolicLink: () => false, isFile: () => entry.isFile, isDirectory: () => entry.isDir, size: entry.size };
      },
      readFileSyncC21: (p) => posixFiles.get(p).text,
      realpathSyncC21: (p) => p,
      dirnameC21: path.posix.dirname,
      resolveC21: path.posix.resolve,
    });
    const posixLaunch = posixCtx.buildLaunch("/tmp/ij/npm/gemini.cmd", ["-p", "line1\nline2"], "win32", "cmd.exe");
    assert.equal(posixLaunch.command, "/usr/bin/node");
    assert.deepEqual([...posixLaunch.args], ["/tmp/ij/npm/node_modules/@demo/cli/cli.js", "-p", "line1\nline2"]);

    // Traversal shim (`..\outside\evil.js`) must NOT resolve directly; newline arg then fails closed!
    fs.writeFileSync(path.join(outsideDir, "evil.js"), "console.log('outside');\n", "utf8");
    const travCmd = path.join(npmDir, "trav.cmd");
    fs.writeFileSync(travCmd, '@ECHO off\r\n"%_prog%" "%dp0%\\..\\outside\\evil.js" %*\r\n', "utf8");
    assert.throws(
      () => ctx.buildLaunch(travCmd, ["-p", "a\nb"], "win32", "cmd.exe"),
      (err) => err instanceof FakeIronProxyError && err.code === "INVALID_REQUEST",
      "Traversal .cmd shim must not resolve outside shimDir"
    );

    // Symlink/junction inside node_modules escaping shimDir must NOT resolve directly!
    madeLink = makeDirLink(linkPkg, outsideDir);
    if (madeLink) {
      const linkCmd = path.join(npmDir, "link.cmd");
      fs.writeFileSync(linkCmd, '@ECHO off\r\n"%_prog%" "%dp0%\\node_modules\\linked-cli\\evil.js" %*\r\n', "utf8");
      assert.throws(
        () => ctx.buildLaunch(linkCmd, ["-p", "a\nb"], "win32", "cmd.exe"),
        (err) => err instanceof FakeIronProxyError && err.code === "INVALID_REQUEST",
        "Linked .cmd shim target must not resolve directly"
      );
    }
  } finally {
    if (madeLink) removeDirLink(linkPkg);
    fs.rmSync(root, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// C21-C2: iron-proxy.mjs printTerminalLogin & quote single-quote shell safety
// ---------------------------------------------------------------------------

test("C21-C2: printTerminalLogin and quote use single-quoted shell escaping and reject control chars", async () => {
  const quoteCode = [
    liftFunction(PROXY_SRC, "function shQuote("),
    liftFunction(PROXY_SRC, "function psQuote("),
    liftFunction(PROXY_SRC, "function quote("),
    liftFunction(PROXY_SRC, "async function printTerminalLogin("),
  ].join("\n");

  const winCtx = evalInContext(quoteCode, {
    IronProxyError: FakeIronProxyError,
    process: { ...process, platform: "win32" },
  });
  const posixCtx = evalInContext(quoteCode, {
    IronProxyError: FakeIronProxyError,
    process: { ...process, platform: "linux" },
  });

  // quote() single-quotes metacharacters instead of leaving them unquoted or double-quoted
  // (including PowerShell-active tokens --%, @foo, a,b, %, and POSIX env-prefix FOO=bar).
  assert.equal(winCtx.quote("claude;echo_injected"), "'claude;echo_injected'");
  assert.equal(winCtx.quote("$(id)"), "'$(id)'");
  assert.equal(winCtx.quote("a $(id)"), "'a $(id)'");
  assert.equal(winCtx.quote("a`b"), "'a`b'");
  assert.equal(winCtx.quote("a'b\u2019c"), "'a''b\u2019\u2019c'");
  assert.equal(winCtx.quote("--%"), "'--%'");
  assert.equal(winCtx.quote("@foo"), "'@foo'");
  assert.equal(winCtx.quote("a,b"), "'a,b'");
  assert.equal(winCtx.quote("%"), "'%'");
  assert.equal(winCtx.quote("FOO=bar"), "'FOO=bar'");
  assert.equal(posixCtx.quote("claude;echo_injected"), "'claude;echo_injected'");
  assert.equal(posixCtx.quote("$(id)"), "'$(id)'");
  assert.equal(posixCtx.quote("a $(id)"), "'a $(id)'");
  assert.equal(posixCtx.quote("a'b"), "'a'\\''b'");
  assert.equal(posixCtx.quote("--%"), "'--%'");
  assert.equal(posixCtx.quote("@foo"), "'@foo'");
  assert.equal(posixCtx.quote("a,b"), "'a,b'");
  assert.equal(posixCtx.quote("%"), "'%'");
  assert.equal(posixCtx.quote("FOO=bar"), "'FOO=bar'");
  assert.equal(posixCtx.quote("auth"), "auth");
  assert.equal(posixCtx.quote("--device-auth"), "--device-auth");

  for (const bad of ["ok\necho PWN", "ok\recho PWN", "ok\0nul", "ok\x1besc", "ok\x7fdel"]) {
    assert.throws(
      () => winCtx.quote(bad),
      (err) => err instanceof FakeIronProxyError && err.code === "INVALID_REQUEST"
    );
    assert.throws(
      () => posixCtx.quote(bad),
      (err) => err instanceof FakeIronProxyError && err.code === "INVALID_REQUEST"
    );
  }

  // printTerminalLogin on win32 uses single-quoted PowerShell env + `& '...'` call operator.
  const winLines = [];
  await winCtx.printTerminalLogin(
    {
      loginCommand: async () => ({
        env: { CLAUDE_CONFIG_DIR: 'C:\\tmp\\$(id)`id`";echo_injected\u2019' },
        binary: "claude;echo_injected",
        args: ["auth", "$(id)", "a`b"],
        requiresTerminal: false,
      }),
    },
    "p1",
    (s) => winLines.push(s)
  );
  const winOut = winLines.join("\n");
  assert.ok(winOut.includes("$env:CLAUDE_CONFIG_DIR='C:\\tmp\\$(id)`id`\";echo_injected\u2019\u2019';"), winOut);
  assert.ok(winOut.includes("& 'claude;echo_injected' auth '$(id)' 'a`b'"), winOut);
  assert.equal(winOut.includes('$env:CLAUDE_CONFIG_DIR="'), false, "must never emit double-quoted PS env");

  // Live PowerShell verification on Windows: single-quoted env assignment never expands $(...) or backticks,
  // and quoted --%, @foo, a,b remain literal single arguments without stop-parsing/splatting/splitting.
  if (process.platform === "win32") {
    const mEnv = /(\$env:CLAUDE_CONFIG_DIR='[^']*';)/.exec(winOut);
    assert.ok(mEnv, `Expected PS env assignment in: ${winOut}`);
    const quotedArgs = [winCtx.quote("--%"), winCtx.quote("@foo"), winCtx.quote("a,b"), winCtx.quote("%USERNAME%")].join(" ");
    const psScript = [
      mEnv[1],
      'Write-Output ("VAL=" + $env:CLAUDE_CONFIG_DIR)',
      '$foo = @("injected1", "injected2")',
      'function show-args { foreach ($a in $args) { Write-Output ("ARG:" + $a) } }',
      `show-args ${quotedArgs}`,
      "",
    ].join("\n");
    const enc = Buffer.from(psScript, "utf16le").toString("base64");
    const psRes = spawnSync("powershell.exe", ["-NoProfile", "-NonInteractive", "-EncodedCommand", enc], {
      encoding: "utf8",
      timeout: 15000,
    });
    assert.equal(psRes.status, 0, psRes.stderr);
    assert.ok(
      psRes.stdout.includes('VAL=C:\\tmp\\$(id)`id`";echo_injected\u2019'),
      `Unexpected PowerShell env expansion: ${psRes.stdout}`
    );
    assert.ok(psRes.stdout.includes("ARG:--%"), psRes.stdout);
    assert.ok(psRes.stdout.includes("ARG:@foo"), psRes.stdout);
    assert.ok(psRes.stdout.includes("ARG:a,b"), psRes.stdout);
    assert.ok(psRes.stdout.includes("ARG:%USERNAME%"), psRes.stdout);
    assert.equal(psRes.stdout.includes("injected1"), false, `Splatting leaked: ${psRes.stdout}`);
  }

  // printTerminalLogin on POSIX uses single-quoted env + binary + args and rejects newlines.
  const posixLines = [];
  await posixCtx.printTerminalLogin(
    {
      loginCommand: async () => ({
        env: { CLAUDE_CONFIG_DIR: '/tmp/$(id)`id`";echo_injected' },
        binary: "/usr/bin/claude$(id)",
        args: ["auth", "$(id)"],
        requiresTerminal: false,
      }),
    },
    "p1",
    (s) => posixLines.push(s)
  );
  const posixOut = posixLines.join("\n");
  assert.ok(posixOut.includes("CLAUDE_CONFIG_DIR='/tmp/$(id)`id`\";echo_injected'"), posixOut);
  assert.ok(posixOut.includes("'/usr/bin/claude$(id)' auth '$(id)'"), posixOut);

  await assert.rejects(
    () =>
      posixCtx.printTerminalLogin(
        {
          loginCommand: async () => ({
            env: { CLAUDE_CONFIG_DIR: "/tmp/a\necho_line2" },
            binary: "claude",
            args: ["auth"],
          }),
        },
        "p1",
        () => {}
      ),
    (err) => err instanceof FakeIronProxyError && err.code === "INVALID_REQUEST"
  );

  // Positive control: benign terminal login formats cleanly.
  const okLines = [];
  await posixCtx.printTerminalLogin(
    {
      loginCommand: async () => ({
        env: { CLAUDE_CONFIG_DIR: "/home/user/.claude" },
        binary: "claude",
        args: ["auth", "login"],
        requiresTerminal: false,
      }),
    },
    "p1",
    (s) => okLines.push(s)
  );
  assert.ok(okLines.join("\n").includes("CLAUDE_CONFIG_DIR='/home/user/.claude' claude auth login"));
});

// ---------------------------------------------------------------------------
// C21-C3: iron-proxy.mjs multi-dot host bypass, cloud RFC1918/CGNAT/ULA SSRF,
// and missing DANGEROUS_CLI_ENV_KEYS / prefixes
// ---------------------------------------------------------------------------

test("C21-C3: validateApiKeyBaseUrlC18 blocks multi-dot metadata/localhost & cloud private networks while preserving openai-compatible LAN; isDangerousCliEnvKey closes 14+ gaps", async () => {
  const unitCode = [
    liftConst(PROXY_SRC, "VALID_CLI_ENV_KEY_RE_C19"),
    liftConst(PROXY_SRC, "DANGEROUS_CLI_ENV_KEYS"),
    liftFunction(PROXY_SRC, "function isDangerousCliEnvKey("),
    liftFunction(PROXY_SRC, "function expandIpv6C18("),
    liftFunction(PROXY_SRC, "function ipv4OctetsFromHostC18("),
    liftFunction(PROXY_SRC, "function isLoopbackHostC18("),
    liftFunction(PROXY_SRC, "function isBlockedMetadataOrLinkLocalC18("),
    liftFunction(PROXY_SRC, "function isPrivateNetworkHostC18("),
    liftFunction(PROXY_SRC, "function validateApiKeyBaseUrlC18("),
  ].join("\n");
  const ctx = evalInContext(unitCode, {
    IronProxyError: FakeIronProxyError,
    isIPC18: net.isIP,
  });

  // 1. Multi-dot trailing dots & empty labels rejected across ALL providers.
  const multiDotBlocked = [
    ["anthropic", "https://metadata.google.internal../v1"],
    ["anthropic", "https://localhost../v1"],
    ["openai-compatible", "https://metadata.google.internal../v1"],
    ["openai-compatible", "https://metadata.google.internal.../v1"],
    ["openai", "https://api..example.com/v1"],
    ["google", "https://.localhost/v1"],
  ];
  for (const [provider, url] of multiDotBlocked) {
    assert.throws(
      () => ctx.validateApiKeyBaseUrlC18(url, provider),
      (err) => err instanceof FakeIronProxyError && err.code === "INVALID_REQUEST",
      `Expected ${provider} to reject multi-dot URL ${url}`
    );
  }

  // 2. Cloud API-key providers block RFC1918, CGNAT, IPv6 ULA, and IPv4-mapped/SIIT/NAT64/6to4 private IPs.
  const cloudPrivateBlocked = [
    ["anthropic", "https://10.0.0.5/v1"],
    ["openai", "https://172.16.0.10/v1"],
    ["google", "https://192.168.1.50/v1"],
    ["xai", "https://100.64.0.1/v1"],
    ["xai", "https://100.127.255.254/v1"],
    ["anthropic", "https://[fc00::1]/v1"],
    ["anthropic", "https://[fd12:3456::1]/v1"],
    ["openai", "https://[::ffff:10.0.0.1]/v1"],
    ["openai", "https://[::ffff:192.168.1.1]/v1"],
    ["google", "https://[::ffff:0:10.0.0.1]/v1"],
    ["anthropic", "https://[64:ff9b::10.0.0.1]/v1"],
    ["anthropic", "https://[2002:0a00:0005::1]/v1"],
  ];
  for (const [provider, url] of cloudPrivateBlocked) {
    assert.throws(
      () => ctx.validateApiKeyBaseUrlC18(url, provider),
      (err) => err instanceof FakeIronProxyError && err.code === "INVALID_REQUEST",
      `Expected cloud provider ${provider} to reject private URL ${url}`
    );
  }

  // Positive controls: openai-compatible still allows loopback HTTP and private LAN HTTPS;
  // cloud providers still allow public HTTPS endpoints.
  assert.equal(
    ctx.validateApiKeyBaseUrlC18("http://127.0.0.1:11434/v1", "openai-compatible"),
    "http://127.0.0.1:11434/v1"
  );
  assert.equal(
    ctx.validateApiKeyBaseUrlC18("https://192.168.1.50:8443/v1", "openai-compatible"),
    "https://192.168.1.50:8443/v1"
  );
  assert.equal(
    ctx.validateApiKeyBaseUrlC18("https://10.0.0.5/v1", "openai-compatible"),
    "https://10.0.0.5/v1"
  );
  assert.equal(
    ctx.validateApiKeyBaseUrlC18("https://api.anthropic.com/v1", "anthropic"),
    "https://api.anthropic.com/v1"
  );
  assert.equal(
    ctx.validateApiKeyBaseUrlC18("https://100.63.0.1/v1", "openai"),
    "https://100.63.0.1/v1"
  );
  assert.equal(
    ctx.validateApiKeyBaseUrlC18("https://172.32.0.1/v1", "google"),
    "https://172.32.0.1/v1"
  );

  // 3. All 14 missing env keys + sensitive prefixes are blocked.
  const newlyBlockedKeys = [
    "OPENSSL_CONF",
    "OPENSSL_MODULES",
    "OPENSSL_ENGINES",
    "OPENSSL_CUSTOM_FLAG",
    "SSLKEYLOGFILE",
    "BROWSER",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "UV_INDEX_URL",
    "UV_EXTRA_INDEX_URL",
    "PIP_INDEX_URL",
    "PIP_CONFIG_FILE",
    "DOTNET_STARTUP_HOOKS",
    "DOTNET_ROOT",
    "JAVA_TOOL_OPTIONS",
    "JAVA_OPTS",
    "ANTHROPIC_BEDROCK_BASE_URL",
    "ANTHROPIC_FOUNDRY_BASE_URL",
    "CODEX_API_KEY",
    "CODEX_BASE_URL",
    "CODEX_EXTRA_URL",
  ];
  for (const key of newlyBlockedKeys) {
    assert.equal(ctx.isDangerousCliEnvKey(key), true, `Expected ${key} to be blocked`);
  }
  assert.equal(ctx.isDangerousCliEnvKey("SAFE_CUSTOM_VAR"), false);

  // 4. End-to-end live bundled iron-proxy HTTP verification + POST /iron/adopt preservation.
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c21-c3-"));
  const dataDir = path.join(root, "proxy-data");
  const adoptHome = path.join(root, "local-claude-home");
  fs.mkdirSync(dataDir, { recursive: true });
  fs.mkdirSync(adoptHome, { recursive: true });
  let proc = null;
  try {
    proc = await startBundledProxy(dataDir);
    const authHeaders = {
      Authorization: `Bearer ${proc.token}`,
      "Content-Type": "application/json",
    };

    const rMultiDot = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/iron/profiles",
      headers: authHeaders,
      body: JSON.stringify({
        lane: "api-key",
        provider: "anthropic",
        title: "Multi-dot Metadata",
        apiKey: { baseUrl: "https://metadata.google.internal../v1" },
      }),
    });
    assert.equal(rMultiDot.status, 400, rMultiDot.text);

    const rPrivCloud = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/iron/profiles",
      headers: authHeaders,
      body: JSON.stringify({
        lane: "api-key",
        provider: "openai",
        title: "Private Cloud SSRF",
        apiKey: { baseUrl: "https://10.0.0.5/v1" },
      }),
    });
    assert.equal(rPrivCloud.status, 400, rPrivCloud.text);

    const rLanCompat = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/iron/profiles",
      headers: authHeaders,
      body: JSON.stringify({
        lane: "api-key",
        provider: "openai-compatible",
        title: "LAN Server",
        apiKey: { baseUrl: "https://192.168.1.50:8443/v1" },
      }),
    });
    assert.equal(rLanCompat.status, 201, rLanCompat.text);

    const rBadEnv = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/iron/profiles",
      headers: authHeaders,
      body: JSON.stringify({
        lane: "cli",
        provider: "anthropic",
        title: "Bad OpenSSL Env",
        cli: { env: { OPENSSL_CONF: "/tmp/evil.cnf" } },
      }),
    });
    assert.equal(rBadEnv.status, 400, rBadEnv.text);

    const rAdopt = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/iron/adopt",
      headers: authHeaders,
      body: JSON.stringify({
        provider: "anthropic",
        home: adoptHome,
        title: "C21 Adopted Claude",
      }),
    });
    assert.equal(rAdopt.status, 201, `POST /iron/adopt must stay working: ${rAdopt.text}`);
  } finally {
    if (proc) await stopChild(proc.child);
    fs.rmSync(root, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// C21-C4: desktop/main.js cachedInstallerState & cachedInstallerStateAsync
// harden pre-quitAndInstall verification against junctions, UNC, non-.exe, ADS
// ---------------------------------------------------------------------------

test("C21-C4: cachedInstallerState and cachedInstallerStateAsync block UNC, junctions/symlinks, non-.exe, ADS/NUL, and hash realExe", async () => {
  // Guardrail pin: Windows+Linux separator parity stays intact.
  assert.ok(
    MAIN_SRC.includes('const sep = rest.includes("\\\\") ? "\\\\" : "/";'),
    "desktop/main.js must preserve Windows+Linux separator parity line"
  );

  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c21-c4-"));
  const localApp = path.join(root, "localapp");
  const pending = path.join(localApp, "iron-jarvis-desktop-updater", "pending");
  const outside = path.join(root, "outside-attacker");
  const juncLocal = path.join(root, "junc-localapp");
  const juncUpdaterDir = path.join(juncLocal, "iron-jarvis-desktop-updater");
  const juncPending = path.join(juncUpdaterDir, "pending");
  const juncAncestor = path.join(root, "junc-ancestor");

  fs.mkdirSync(pending, { recursive: true });
  fs.mkdirSync(outside, { recursive: true });
  fs.mkdirSync(juncUpdaterDir, { recursive: true });

  const stateCode = [
    'let UPDATE_PLATFORM = "win32";',
    liftFunction(MAIN_SRC, "function findCachedInstaller("),
    liftFunction(MAIN_SRC, "function cachedInstallerState("),
    liftFunction(MAIN_SRC, "async function cachedInstallerStateAsync("),
  ].join("\n");

  const payload = Buffer.from("verified-c21-installer-bytes");
  const goodSha = crypto.createHash("sha512").update(payload).digest("base64");
  const goodExe = path.join(pending, "Iron-Jarvis-Setup-1.828.0.exe");
  const cmdFile = path.join(pending, "setup.cmd");
  const infoPath = path.join(pending, "update-info.json");
  fs.writeFileSync(goodExe, payload);
  fs.writeFileSync(cmdFile, payload);
  fs.writeFileSync(path.join(outside, "Iron-Jarvis-Setup-1.828.0.exe"), payload);
  fs.writeFileSync(path.join(outside, "setup.cmd"), payload);
  fs.writeFileSync(
    path.join(outside, "update-info.json"),
    JSON.stringify({ fileName: "Iron-Jarvis-Setup-1.828.0.exe", sha512: goodSha })
  );

  let madePendingLink = false;
  let madeAncestorLink = false;
  try {
    // 1. UNC / NT-device / NUL LOCALAPPDATA refused lexically BEFORE any fs call!
    const fsCalls = [];
    const spyFs = {
      ...fs,
      lstatSync: (p) => {
        fsCalls.push(`lstatSync:${p}`);
        return fs.lstatSync(p);
      },
      readFileSync: (p, ...a) => {
        fsCalls.push(`readFileSync:${p}`);
        return fs.readFileSync(p, ...a);
      },
      promises: {
        ...fs.promises,
        lstat: async (p) => {
          fsCalls.push(`lstat:${p}`);
          return fs.promises.lstat(p);
        },
        readFile: async (p, ...a) => {
          fsCalls.push(`readFile:${p}`);
          return fs.promises.readFile(p, ...a);
        },
      },
    };
    for (const badBase of [
      "\\\\attacker.example\\share",
      "\\/attacker.example\\share",
      "\\??\\UNC\\attacker.example\\share",
      `${localApp}\0evil`,
    ]) {
      fsCalls.length = 0;
      const ctxUnc = evalInContext(stateCode, {
        fs: spyFs,
        process: { ...process, env: { ...process.env, LOCALAPPDATA: badBase } },
      });
      assert.equal(ctxUnc.cachedInstallerState(), "corrupt", `sync must reject ${badBase}`);
      assert.equal(await ctxUnc.cachedInstallerStateAsync(), "corrupt", `async must reject ${badBase}`);
      assert.equal(ctxUnc.findCachedInstaller(), null, `findCachedInstaller must reject ${badBase}`);
      assert.equal(fsCalls.length, 0, `No fs calls may happen for ${badBase}: ${JSON.stringify(fsCalls)}`);
    }

    // 2. Non-.exe script (`setup.cmd`) & ADS colon & NUL fileName rejected on win32 even with valid sha512.
    const ctxLocal = evalInContext(stateCode, {
      process: { ...process, env: { ...process.env, LOCALAPPDATA: localApp } },
    });
    for (const badName of ["setup.cmd", "Iron-Jarvis-Setup-1.828.0.exe:stream", "Iron-Jarvis-Setup-1.828.0.exe\0"]) {
      fs.writeFileSync(infoPath, JSON.stringify({ fileName: badName, sha512: goodSha }));
      assert.equal(ctxLocal.cachedInstallerState(), "corrupt", `sync must reject fileName=${JSON.stringify(badName)}`);
      assert.equal(
        await ctxLocal.cachedInstallerStateAsync(),
        "corrupt",
        `async must reject fileName=${JSON.stringify(badName)}`
      );
    }

    // 3. Junction/symlink pending dir -> attacker dir rejected by both sync and async.
    madePendingLink = makeDirLink(juncPending, outside);
    if (madePendingLink) {
      const ctxJuncPending = evalInContext(stateCode, {
        process: { ...process, env: { ...process.env, LOCALAPPDATA: juncLocal } },
      });
      assert.equal(ctxJuncPending.cachedInstallerState(), "corrupt", "sync must reject linked pending dir");
      assert.equal(await ctxJuncPending.cachedInstallerStateAsync(), "corrupt", "async must reject linked pending dir");
      assert.equal(ctxJuncPending.findCachedInstaller(), null, "findCachedInstaller must reject linked pending dir");
    }

    // 4. Junction/symlink LOCALAPPDATA ancestor rejected by both sync and async.
    fs.writeFileSync(infoPath, JSON.stringify({ fileName: "Iron-Jarvis-Setup-1.828.0.exe", sha512: goodSha }));
    madeAncestorLink = makeDirLink(juncAncestor, localApp);
    if (madeAncestorLink) {
      const ctxJuncAnc = evalInContext(stateCode, {
        process: { ...process, env: { ...process.env, LOCALAPPDATA: juncAncestor } },
      });
      assert.equal(ctxJuncAnc.cachedInstallerState(), "corrupt", "sync must reject linked LOCALAPPDATA ancestor");
      assert.equal(
        await ctxJuncAnc.cachedInstallerStateAsync(),
        "corrupt",
        "async must reject linked LOCALAPPDATA ancestor"
      );
    }

    // 5. Symlinked update-info.json rejected by both sync and async.
    const ctxSymInfo = evalInContext(stateCode, {
      process: { ...process, env: { ...process.env, LOCALAPPDATA: localApp } },
      fs: {
        ...fs,
        lstatSync: (p) =>
          String(p).endsWith("update-info.json")
            ? { isSymbolicLink: () => true, isFile: () => false, isDirectory: () => false }
            : fs.lstatSync(p),
        promises: {
          ...fs.promises,
          lstat: async (p) =>
            String(p).endsWith("update-info.json")
              ? { isSymbolicLink: () => true, isFile: () => false, isDirectory: () => false }
              : fs.promises.lstat(p),
        },
      },
    });
    assert.equal(ctxSymInfo.cachedInstallerState(), "corrupt", "sync must reject symlinked update-info.json");
    assert.equal(await ctxSymInfo.cachedInstallerStateAsync(), "corrupt", "async must reject symlinked update-info.json");

    // 6. Hashing uses canonical realExe (not uncanonical exe) & positive control succeeds.
    const hashedSync = [];
    const hashedAsync = [];
    const realExeExpected = fs.realpathSync.native ? fs.realpathSync.native(goodExe) : fs.realpathSync(goodExe);
    const ctxSpyHash = evalInContext(stateCode, {
      process: { ...process, env: { ...process.env, LOCALAPPDATA: localApp } },
      fs: {
        ...fs,
        readFileSync: (p, ...a) => {
          if (String(p).endsWith(".exe")) hashedSync.push(String(p));
          return fs.readFileSync(p, ...a);
        },
        createReadStream: (p, ...a) => {
          hashedAsync.push(String(p));
          return fs.createReadStream(p, ...a);
        },
      },
    });
    assert.equal(ctxSpyHash.cachedInstallerState(), "ok");
    assert.equal(await ctxSpyHash.cachedInstallerStateAsync(), "ok");
    assert.deepEqual(hashedSync, [realExeExpected]);
    assert.deepEqual(hashedAsync, [realExeExpected]);

    // Positive control on Linux: .AppImage succeeds when UPDATE_PLATFORM === "linux".
    const appImg = path.join(pending, "Iron-Jarvis-x86_64.AppImage");
    fs.writeFileSync(appImg, payload);
    fs.writeFileSync(infoPath, JSON.stringify({ fileName: "Iron-Jarvis-x86_64.AppImage", sha512: goodSha }));
    const linuxCode = stateCode.replace('let UPDATE_PLATFORM = "win32";', 'let UPDATE_PLATFORM = "linux";');
    const ctxLinux = evalInContext(linuxCode, {
      process: { ...process, env: { ...process.env, XDG_CACHE_HOME: localApp } },
    });
    assert.equal(ctxLinux.cachedInstallerState(), "ok");
    assert.equal(await ctxLinux.cachedInstallerStateAsync(), "ok");
  } finally {
    if (madePendingLink) removeDirLink(juncPending);
    if (madeAncestorLink) removeDirLink(juncAncestor);
    fs.rmSync(root, { recursive: true, force: true });
  }
});
