// One-shot entrypoint for the networkless worker container, never the vault host.
const { chromium, errors } = require("playwright");

function host(theme) {
  const dark = theme === "dark";
  return `<!doctype html><style>
    body {
      --background-primary:${dark ? "#20242a" : "#faf9f5"};
      --background-secondary:${dark ? "#323942" : "#efeee9"};
      --background-modifier-border:${dark ? "#505967" : "#c9c8be"};
      --text-normal:${dark ? "#f5f4ef" : "#20242a"};
      --text-muted:${dark ? "#b0bac6" : "#565c65"};
      --text-faint:${dark ? "#9299a1" : "#747a80"};
      --text-accent:${dark ? "#b4bfff" : "#5344bd"};
      --interactive-accent:var(--text-accent);
      --font-text:system-ui; --font-interface:system-ui; --font-monospace:monospace;
      margin:0; background:var(--background-primary); color:var(--text-normal);
    }
    iframe { display:block; width:100%; border:0; }
    </style><body class="theme-${dark ? "dark" : "light"}"><iframe title="Widget"></iframe></body>`;
}

async function mount(page, html) {
  // Match the HTML embed shim: same-origin srcdoc permits parent CSS queries.
  // The parent itself is disposable, with neither vault access nor app APIs.
  await page.locator("iframe").evaluate((element, source) => new Promise(resolve => {
    element.onload = () => {
      const root = element.contentDocument.documentElement;
      const fit = () => {
        element.style.height = "0";
        element.style.height = root.scrollHeight + "px";
      };
      fit();
      new element.contentWindow.ResizeObserver(fit).observe(root);
      resolve();
    };
    element.srcdoc = source;
  }), html);
  const frame = page.frameLocator("iframe");
  await frame.locator("body").waitFor({ state: "attached" });
  return frame;
}

async function interact(frame, {action, selector, value}) {
  const target = frame.locator("css=" + selector);
  if (action === "click") await target.click();
  if (action === "press") await target.press(value);
  if (action === "fill") await target.fill(value);
  if (action === "input") {
    await target.evaluate((element, next) => {
      element.value = next;
      for (const event of ["input", "change"])
        element.dispatchEvent(new Event(event, { bubbles: true }));
    }, value);
  }
  return target.evaluate(element => {
    const style = getComputedStyle(element);
    return {
      text: (element.innerText ?? element.textContent).slice(0, 512),
      value: String(element.value ?? "").slice(0, 512),
      color: style.color,
      background: style.backgroundColor,
      display: style.display,
      checked: String(element.checked ?? ""),
      focused: String(document.activeElement === element)
    };
  });
}

async function render(browser, {html, theme, width, height, actions}) {
  const page = await browser.newPage({
    viewport: {width, height}, colorScheme: theme,
    offline: true, acceptDownloads: false, serviceWorkers: "block"
  });
  page.setDefaultTimeout(2000);
  await page.context().route("**/*", route => route.abort());
  const messages = [];
  function log(kind, text) {
    if (messages.length < 30) messages.push(kind + ": " + text.slice(0, 512));
  }
  page.on("console", message => log(message.type(), message.text()));
  page.on("pageerror", error => log("pageerror", error.message));
  await page.setContent(host(theme));
  const frame = await mount(page, html);
  const observations = [];
  for (const step of actions) {
    try {
      observations.push(await interact(frame, step));
    } catch {
      return {error: "widget action failed", step: observations.length + 1};
    }
  }
  const state = await frame.locator("body").evaluate(async body => {
    await document.fonts.ready;
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    return {
      text: body.innerText.slice(0, 4096),
      content_width: document.documentElement.scrollWidth,
      frame_height: innerHeight
    };
  });
  const screenshot = (await page.screenshot({type: "png", animations: "disabled"})).toString("base64");
  if (screenshot.length > 3 * 1024 * 1024) return {error: "widget screenshot exceeds 3 MiB"};
  return {...state, observations, console: messages, screenshot};
}

async function main() {
  const chunks = [];
  for await (const data of process.stdin) chunks.push(data);
  const request = JSON.parse(Buffer.concat(chunks).toString("utf8"));
  const browser = await chromium.launch({channel: "chromium", chromiumSandbox: true});
  try {
    const result = await render(browser, request);
    process.stdout.write(JSON.stringify(result));
  } catch (error) {
    const message = error instanceof errors.TimeoutError ? "widget test timed out" : "widget frame unavailable";
    process.stdout.write(JSON.stringify({error: message}));
  } finally {
    await browser.close();
  }
}

main().catch(() => { process.exitCode = 1; });
