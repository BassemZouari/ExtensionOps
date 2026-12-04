// Development-only worker module. Never include in a distributed build.
(() => {
  const HOST = "__HOST__";
  const BUILD = "__BUILD__";
  const boot = crypto.randomUUID().replaceAll("-", "");
  const key = "__local_dev_reload_ack";
  let port, retry, busy = false, connecting = false;
  const schedule = () => {
    clearTimeout(retry);
    retry = setTimeout(connect, 2000);
  };
  async function connect() {
    if (port || connecting) return;
    connecting = true;
    try {
      const { [key]: saved } = await chrome.storage.local.get(key);
      const ack = typeof saved === "string" && /^[a-f0-9]{32}$/.test(saved) ? saved : "";
      const p = chrome.runtime.connectNative(HOST);
      port = p;
      p.onDisconnect.addListener(() => {
        void chrome.runtime.lastError;
        if (port === p) { port = undefined; schedule(); }
      });
      p.onMessage.addListener(async message => {
        if (message?.type === "migration-capabilities") {
          if (message.boot !== boot || message.build !== BUILD || port !== p) return;
          const hook=globalThis.extensionOpsLifecycle;
          try { p.postMessage({type:"migration-capabilities",boot,build:BUILD,
            activate:hook?.version===1&&typeof hook.activate==="function",
            health:hook?.version===1&&typeof hook.health==="function",
            resume:hook?.version===1&&typeof hook.resume==="function"}); } catch {}
          return;
        }
        if (message?.type === "application") {
          if (busy || message.boot !== boot || message.build !== BUILD ||
              !/^[a-f0-9]{32}$/.test(message.nonce || "") ||
              !/^[a-f0-9]{32}$/.test(message.transaction_id || "") ||
              !["prepare", "resume", "activate", "health"].includes(message.operation) ||
              !Number.isSafeInteger(message.expires) || Date.now() >= message.expires * 1000) return;
          busy = true;
          if (message.operation === "activate") {
            try {
              const hook = globalThis.extensionOpsLifecycle;
              if (hook?.version !== 1 || typeof hook.activate !== "function" ||
                  await hook.activate(Object.freeze({transactionId:message.transaction_id, expires:message.expires})) !== true ||
                  port !== p || Date.now() >= message.expires * 1000) return;
              await chrome.storage.local.set({[key]:message.nonce});
              if (port === p && Date.now() < message.expires * 1000) chrome.runtime.reload();
            } catch {} finally { busy = false; }
            return;
          }
          let outcome = "unsupported";
          try {
            const hook = globalThis.extensionOpsLifecycle;
            const action = hook?.version === 1 && hook[message.operation];
            if (typeof action === "function") {
              outcome = await action.call(hook, Object.freeze({transactionId:message.transaction_id, expires:message.expires})) === true
                ? ({prepare:"prepared",resume:"resumed",health:"healthy"}[message.operation]) : "failed";
            }
          } catch { outcome = "failed"; }
          try {
            if (port === p && Date.now() < message.expires * 1000) p.postMessage({type:"application-result",operation:message.operation,nonce:message.nonce,transaction_id:message.transaction_id,boot,build:BUILD,outcome});
          } catch {} finally { busy = false; }
          return;
        }
        if (busy || message?.type !== "reload" || message.boot !== boot ||
            !/^[a-f0-9]{32}$/.test(message.nonce || "") ||
            !/^[A-Za-z0-9._-]{1,128}$/.test(message.build || "")) return;
        busy = true;
        try {
          await chrome.storage.local.set({ [key]: message.nonce });
          chrome.runtime.reload();
        } catch { busy = false; }
      });
      p.postMessage({ type: "hello", boot, build: BUILD, ack });
    } catch { port = undefined; schedule(); }
    finally { connecting = false; }
  }
  chrome.runtime.onInstalled.addListener(() => void connect());
  chrome.runtime.onStartup.addListener(() => void connect());
  void connect();
})();
