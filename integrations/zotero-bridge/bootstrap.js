/* Redstart Bridge — Zotero bootstrap entry (prototype). */
/* global Zotero, Services, APP_SHUTDOWN, ShiliaoBridge:writable */

var ShiliaoBridge;

function install() {}

async function startup({ id, version, rootURI }, reason) {
  await Zotero.initializationPromise;
  Services.scriptloader.loadSubScript(rootURI + "src/bridge.js");
  ShiliaoBridge.init({ id, version, rootURI });
  await ShiliaoBridge.start();
}

async function shutdown(data, reason) {
  if (!ShiliaoBridge) return;
  try {
    await ShiliaoBridge.stop(reason === APP_SHUTDOWN);
  } finally {
    ShiliaoBridge = undefined;
  }
}

function uninstall() {}
