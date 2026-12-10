import EpoxyTransport from "/vendor/epoxy/index.mjs";

const addressForm = document.querySelector("#address-form");
const searchForm = document.querySelector("#search-form");
const addressInput = document.querySelector("#address-input");
const browserFrame = document.querySelector("#browser-frame");
const browserStatus = document.querySelector("#browser-status");

const adNetworkHosts = [
  "2mdn.net",
  "adform.net",
  "adnxs.com",
  "adsrvr.org",
  "amazon-adsystem.com",
  "criteo.com",
  "doubleclick.net",
  "googleadservices.com",
  "googlesyndication.com",
  "openx.net",
  "outbrain.com",
  "pubmatic.com",
  "rubiconproject.com",
  "taboola.com",
  "teads.tv",
];
const adElementSelectors = [
  ".ad",
  ".adsbygoogle",
  "[data-ad-slot]",
  "[id^='google_ads']",
  "[id^='div-gpt-ad']",
  "iframe[src*='doubleclick.net']",
  "iframe[src*='googlesyndication.com']",
  ".result--ad",
  ".results--ads",
  "[data-testid='ad']",
].join(",");

let controller;
let frame;
let controllerPromise;
let loadTimeout;

function setStatus(message) {
  browserStatus.textContent = message;
}

function isBlockedAdHost(hostname) {
  const normalizedHostname = hostname.toLowerCase();
  return adNetworkHosts.some((domain) => normalizedHostname === domain || normalizedHostname.endsWith(`.${domain}`));
}

function loadClassicScript(src) {
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = src;
    script.onload = resolve;
    script.onerror = () => reject(new Error(`Could not load browser component: ${src}`));
    document.head.append(script);
  });
}

function waitForServiceWorkerControl() {
  if (navigator.serviceWorker.controller) return Promise.resolve(navigator.serviceWorker.controller);

  return new Promise((resolve, reject) => {
    const timeout = window.setTimeout(() => {
      navigator.serviceWorker.removeEventListener("controllerchange", onControllerChange);
      reject(new Error("The browser service worker did not take control. Reload the page and try again."));
    }, 10000);
    function onControllerChange() {
      if (!navigator.serviceWorker.controller) return;
      window.clearTimeout(timeout);
      navigator.serviceWorker.removeEventListener("controllerchange", onControllerChange);
      resolve(navigator.serviceWorker.controller);
    }
    navigator.serviceWorker.addEventListener("controllerchange", onControllerChange);
  });
}

function installAdBlocker(browserFrameController) {
  const { Plugin, ScramjetHeaders, Tap } = window.$scramjet;
  const plugin = new Plugin("dolphinssuck-ad-blocker");

  Tap.tap(browserFrameController.fetchHandler.hooks.fetch.intercept, ({ parsed }, props) => {
    if (isBlockedAdHost(parsed.url.hostname)) {
      props.response = {
        body: null,
        headers: new ScramjetHeaders(),
        status: 204,
        statusText: "No Content",
      };
    }
  }, plugin);

  Tap.tap(browserFrameController.hooks.init.post, ({ window: proxiedWindow }) => {
    const document = proxiedWindow.document;
    if (document.getElementById("dolphinssuck-ad-blocker")) return;
    const style = document.createElement("style");
    style.id = "dolphinssuck-ad-blocker";
    style.textContent = `${adElementSelectors} { display: none !important; visibility: hidden !important; }`;
    (document.head || document.documentElement).append(style);
  }, plugin);
}

async function initializeBrowser() {
  if (controller) return;
  if (controllerPromise) return controllerPromise;

  controllerPromise = (async () => {
    if (!("serviceWorker" in navigator)) {
      throw new Error("This browser does not support service workers required by Scramjet.");
    }
    await loadClassicScript("/vendor/scramjet/scramjet.js");
    await loadClassicScript("/vendor/controller/controller.api.js");
    await navigator.serviceWorker.register("/sw.js", { scope: "/" });
    await navigator.serviceWorker.ready;
    const serviceworker = await waitForServiceWorkerControl();
    const configResponse = await fetch("/api/scramjet/config", { cache: "no-store" });
    if (!configResponse.ok) throw new Error("The local Scramjet transport configuration is unavailable.");
    const { wispUrl } = await configResponse.json();
    if (typeof wispUrl !== "string" || !wispUrl.startsWith("ws://127.0.0.1:")) {
      throw new Error("The local Scramjet transport returned an invalid configuration.");
    }

    const transport = new EpoxyTransport({ wisp: wispUrl });
    await transport.init();
    const Controller = window.$scramjetController?.Controller;
    if (typeof Controller !== "function" || !window.$scramjet) {
      throw new Error("Scramjet browser components did not initialize correctly.");
    }
    const initializedController = new Controller({
      serviceworker,
      transport,
      config: {
        ...window.$scramjetController.config,
        prefix: "/~/sj/",
        scramjetPath: "/vendor/scramjet/scramjet.js",
        injectPath: "/vendor/controller/controller.inject.js",
        wasmPath: "/vendor/scramjet/scramjet.wasm",
      },
    });
    await initializedController.wait();
    const initializedFrame = initializedController.createFrame(browserFrame);
    installAdBlocker(initializedFrame);
    controller = initializedController;
    frame = initializedFrame;
    window.scramjetBrowser = {
      back: () => frame?.back(),
      forward: () => frame?.forward(),
      reload: () => frame?.reload(),
    };
    browserFrame.addEventListener("load", () => {
      window.clearTimeout(loadTimeout);
      setStatus("");
    });
  })().catch((error) => {
    controllerPromise = null;
    throw error;
  });

  return controllerPromise;
}

function resolveAddress(input) {
  const value = input.trim();
  if (!value) return null;
  if (value.length > 2048) throw new Error("That address is too long.");

  let url;
  if (/^https?:\/\//i.test(value)) {
    url = new URL(value);
  } else if (/^[a-z][a-z\d+.-]*:/i.test(value)) {
    throw new Error("Only HTTP and HTTPS websites can be opened.");
  } else if (/^(?:[\w-]+\.)+[\w-]{2,}(?::\d+)?(?:\/[^\s]*)?$/i.test(value)) {
    url = new URL(`https://${value}`);
  } else {
    url = new URL("https://html.duckduckgo.com/html/");
    url.searchParams.set("q", value);
  }

  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new Error("Only HTTP and HTTPS websites can be opened.");
  }
  if (!url.hostname || url.username || url.password) {
    throw new Error("Enter a valid website address without a username or password.");
  }
  if (url.port && url.port !== "80" && url.port !== "443") {
    throw new Error("Only standard website ports are available in the in-app browser.");
  }
  if (url.hostname === "localhost" || url.hostname.endsWith(".localhost") || url.hostname.endsWith(".local")) {
    throw new Error("Local network addresses are not available in the in-app browser.");
  }
  return url;
}

async function navigate(input, { createTab = true, tabId } = {}) {
  if (!input.trim()) return;
  let url;
  try {
    url = resolveAddress(input);
  } catch (error) {
    setStatus(error instanceof Error ? error.message : "That address could not be opened.");
    return;
  }
  if (!url) return;
  if (isBlockedAdHost(url.hostname)) {
    setStatus("The ad blocker blocked this address.");
    return;
  }

  if (createTab) window.openBrowserTab?.(url.href, input.trim());
  else if (tabId !== undefined) window.activateBrowserTab?.(tabId);
  addressInput.value = url.href;
  setStatus("Starting the in-app browser…");
  try {
    await initializeBrowser();
    frame.go(url.href);
    setStatus(`Loading ${url.hostname}…`);
    window.clearTimeout(loadTimeout);
    loadTimeout = window.setTimeout(() => {
      setStatus("This site is taking a while to respond. Try Refresh or check the address.");
    }, 15000);
  } catch (error) {
    window.clearTimeout(loadTimeout);
    setStatus(error instanceof Error ? error.message : "The in-app browser could not start.");
  }
}

window.navigateBrowserTab = (url, tabId) => navigate(url, { createTab: false, tabId });

function warmBrowser() {
  void initializeBrowser()
    .catch((error) => {
      setStatus(error instanceof Error ? error.message : "The in-app browser could not start.");
    });
}

for (const input of [addressInput, searchForm.querySelector("input")]) {
  input.addEventListener("focus", warmBrowser);
}

window.addEventListener("load", () => {
  const warmWhenIdle = () => warmBrowser();
  if ("requestIdleCallback" in window) window.requestIdleCallback(warmWhenIdle, { timeout: 1500 });
  else window.setTimeout(warmWhenIdle, 0);
}, { once: true });

for (const form of [addressForm, searchForm]) {
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const input = form.querySelector("input").value;
    void navigate(input);
  });
}
