/*
 * Redstart Bridge (prototype)
 *
 * - Bibliographic read/write endpoints on Zotero's existing loopback server,
 *   authenticated with a per-launch random token written to the per-user bridge dir.
 * - Prefill of a *new* citation session from a one-shot handoff file, with
 *   status write-back.
 *
 * Internal Zotero hooks are only enabled on verified Zotero versions.
 */
/* global Zotero, Services, Components, IOUtils, PathUtils, ShiliaoBridge:writable */

ShiliaoBridge = {
  PREF: "extensions.shiliao-bridge.",
  VERIFIED_ZOTERO_VERSIONS: ["9.0.5", "10.0.8", "10.0.11"],
  ENDPOINT_PREFIX: "/shiliao/v1/",
  SCHEMA: 1,

  id: null,
  version: null,
  rootURI: null,
  token: null,
  instanceId: null,
  bridgeDir: null,
  _endpoints: [],
  _patches: [],
  _activeCtx: null,
  _ifaceMarker: null,
  _writeChain: Promise.resolve(),

  init({ id, version, rootURI }) {
    this.id = id;
    this.version = version;
    this.rootURI = rootURI;
  },

  // ---------------------------------------------------------------- prefs ---

  pref(name, fallback) {
    const value = Zotero.Prefs.get(this.PREF + name, true);
    return value === undefined ? fallback : value;
  },

  setPref(name, value) {
    Zotero.Prefs.set(this.PREF + name, value, true);
  },

  testEnabled() {
    return this.pref("test.enabled", false) === true;
  },

  zoteroVersion() {
    if (this.testEnabled()) {
      const pretend = this.pref("test.pretendZoteroVersion", "");
      if (pretend) return pretend;
    }
    return Zotero.version;
  },

  isVerified() {
    return this.VERIFIED_ZOTERO_VERSIONS.includes(this.zoteroVersion());
  },

  writeEnabled() {
    return this.pref("writeEnabled", true) === true;
  },

  // ------------------------------------------------------------ lifecycle ---

  async start() {
    this.instanceId = this.pref("instanceId", "");
    if (!this.instanceId) {
      this.instanceId = this._uuid();
      this.setPref("instanceId", this.instanceId);
    }
    this.bridgeDir = this.pref("bridgeDir", "") || this._defaultBridgeDir();
    await IOUtils.makeDirectory(PathUtils.join(this.bridgeDir, "status"), { createAncestors: true, ignoreExisting: true });
    await IOUtils.makeDirectory(PathUtils.join(this.bridgeDir, "claimed"), { createAncestors: true, ignoreExisting: true });

    this.token = this._uuid().replace(/-/g, "") + this._uuid().replace(/-/g, "");
    this._registerEndpoints();
    this._installIntegrationPatches();
    await this._writeTokenFile();
    this.log(`started plugin=${this.version} zotero=${Zotero.version} verified=${this.isVerified()} dir=${this.bridgeDir}`);
  },

  async stop(appShutdown) {
    if (this._activeCtx && !this._activeCtx.finished) {
      try {
        await this._status(this._activeCtx, "interrupted", { reason: appShutdown ? "zotero_exit" : "plugin_shutdown" });
      } catch (e) {}
    }
    this._uninstallIntegrationPatches();
    for (const path of this._endpoints) {
      delete Zotero.Server.Endpoints[path];
    }
    this._endpoints = [];
    try {
      const tokenPath = PathUtils.join(this.bridgeDir, "token.json");
      const current = await IOUtils.readJSON(tokenPath);
      if (current && current.token === this.token) {
        await IOUtils.remove(tokenPath);
      }
    } catch (e) {}
    this.log("stopped");
  },

  _defaultBridgeDir() {
    let base;
    try {
      base = Services.dirsvc.get("LocalAppData", Components.interfaces.nsIFile).path;
    } catch (e) {
      base = Services.env.get("LOCALAPPDATA");
    }
    return PathUtils.join(base, "shiliao-kb", "zotero-bridge");
  },

  _uuid() {
    return Services.uuid.generateUUID().toString().slice(1, -1);
  },

  async _writeTokenFile() {
    const data = {
      schema: this.SCHEMA,
      token: this.token,
      instanceId: this.instanceId,
      pluginVersion: this.version,
      zoteroVersion: Zotero.version,
      verified: this.isVerified(),
      port: Zotero.Prefs.get("httpServer.port") || 23119,
      pid: Services.appinfo.processID,
      startedAt: new Date().toISOString(),
    };
    await this._atomicWriteJSON(PathUtils.join(this.bridgeDir, "token.json"), data);
  },

  async _atomicWriteJSON(path, data) {
    await IOUtils.writeJSON(path, data, { tmpPath: path + ".tmp" });
  },

  log(message) {
    const line = `${new Date().toISOString()} ${message}\n`;
    Zotero.debug(`[shiliao-bridge] ${message}`);
    if (!this.bridgeDir) return;
    this._writeChain = this._writeChain
      .then(() => IOUtils.writeUTF8(PathUtils.join(this.bridgeDir, "bridge.log"), line, { mode: "appendOrCreate" }))
      .catch(() => {});
  },

  // ------------------------------------------------------------ endpoints ---

  _registerEndpoints() {
    const routes = {
      "status": { handler: (d) => this.apiStatus(d) },
      "collections/list": { handler: (d) => this.apiCollections(d) },
      "collections/check": { handler: (d) => this.apiCheckCollection(d) },
      "collections/add": { handler: (d) => this.apiAddToCollection(d), write: true },
      "collections/create-item": { handler: (d) => this.apiCreate(d, true), write: true },
      "search": { handler: (d) => this.apiSearch(d) },
      "item/get": { handler: (d) => this.apiGet(d) },
      "item/create": { handler: (d) => this.apiCreate(d), write: true },
      "item/update": { handler: (d) => this.apiUpdate(d), write: true },
      "item/open": { handler: (d) => this.apiOpen(d) },
      "test/create-group": { handler: (d) => this.apiTestCreateGroup(d), test: true },
      "test/set-pref": { handler: (d) => this.apiTestSetPref(d), test: true },
      "test/quit": { handler: (d) => this.apiTestQuit(d), test: true },
    };
    for (const [name, route] of Object.entries(routes)) {
      const path = this.ENDPOINT_PREFIX + name;
      const bridge = this;
      const Endpoint = function () {};
      Endpoint.prototype = {
        supportedMethods: ["POST"],
        supportedDataTypes: ["application/json"],
        permitBookmarklet: false,
        init: function (request) {
          return bridge._handle(request, route);
        },
      };
      Zotero.Server.Endpoints[path] = Endpoint;
      this._endpoints.push(path);
    }
  },

  _json(status, body) {
    return [status, "application/json; charset=UTF-8", JSON.stringify(body)];
  },

  _error(status, code, message, extra = {}) {
    const err = new Error(message);
    err.bridgeStatus = status;
    err.bridgeCode = code;
    err.bridgeExtra = extra;
    return err;
  },

  async _handle(request, route) {
    const headers = request.headers || {};
    if ("origin" in headers) {
      return this._json(403, { ok: false, error: { code: "origin_rejected", message: "browser origin rejected" } });
    }
    const supplied = headers["x-shiliao-token"] || "";
    if (!this._tokenEquals(supplied)) {
      return this._json(401, { ok: false, error: { code: "bad_token", message: "missing or invalid token" } });
    }
    if (route.test && !this.testEnabled()) {
      return this._json(404, { ok: false, error: { code: "not_found", message: "test endpoints disabled" } });
    }
    try {
      if (route.write) this._requireWrite();
      const result = await route.handler(request.data || {});
      return this._json(200, Object.assign({ ok: true }, result));
    } catch (e) {
      if (e.bridgeStatus) {
        return this._json(e.bridgeStatus, { ok: false, error: Object.assign({ code: e.bridgeCode, message: e.message }, e.bridgeExtra) });
      }
      Zotero.logError(e);
      this.log(`internal error: ${e && e.stack || e}`);
      return this._json(500, { ok: false, error: { code: "internal", message: String(e && e.message || e) } });
    }
  },

  _tokenEquals(supplied) {
    const expected = this.token || "";
    if (typeof supplied !== "string" || supplied.length !== expected.length || !expected) return false;
    let diff = 0;
    for (let i = 0; i < expected.length; i++) diff |= supplied.charCodeAt(i) ^ expected.charCodeAt(i);
    return diff === 0;
  },

  _requireWrite() {
    if (!this.isVerified()) {
      throw this._error(403, "version_unverified", `Zotero ${this.zoteroVersion()} is not a verified version`);
    }
    if (!this.writeEnabled()) {
      throw this._error(403, "write_disabled", "writes are disabled in plugin settings");
    }
  },

  // ------------------------------------------------------- library helpers ---

  _resolveLibrary(library) {
    if (!library || library.type === "user") {
      return Zotero.Libraries.userLibraryID;
    }
    if (library.type === "group") {
      const libraryID = Zotero.Groups.getLibraryIDFromGroupID(Number(library.groupID));
      if (!libraryID) throw this._error(404, "library_not_found", `group ${library.groupID} not found`);
      return libraryID;
    }
    throw this._error(400, "bad_library", "library.type must be user or group");
  },

  _libraryDescriptor(libraryID) {
    const lib = Zotero.Libraries.get(libraryID);
    if (lib.libraryType === "group") {
      return { type: "group", groupID: lib.groupID, name: lib.name, editable: !!lib.editable };
    }
    return { type: "user", name: lib.name, editable: !!lib.editable };
  },

  _snapshot(item) {
    return {
      key: item.key,
      library: this._libraryDescriptor(item.libraryID),
      itemType: item.itemType,
      version: item.version,
      synced: item.synced,
      deleted: item.deleted,
      dateModified: item.dateModified,
      clientDateModified: item.clientDateModified,
      data: item.toJSON(),
    };
  },

  async _getItem(library, key) {
    const libraryID = this._resolveLibrary(library);
    if (!Zotero.DataObjectUtilities.checkKey(key)) throw this._error(400, "bad_key", "invalid item key");
    const item = await Zotero.Items.getByLibraryAndKeyAsync(libraryID, key);
    return { libraryID, item };
  },

  _collectionPath(collection) {
    const names = [];
    const seen = new Set();
    while (collection) {
      if (collection.deleted || seen.has(collection.key)) return null;
      seen.add(collection.key);
      names.unshift(collection.name);
      if (!collection.parentKey) return names;
      collection = Zotero.Collections.getByLibraryAndKey(collection.libraryID, collection.parentKey);
    }
    return null;
  },

  _checkedCollection(libraryID, expected) {
    if (!expected || !Zotero.DataObjectUtilities.checkKey(expected.key) || !Array.isArray(expected.path)) {
      throw this._error(400, "bad_collection", "请选择有效的 Zotero 分类。");
    }
    const collection = Zotero.Collections.getByLibraryAndKey(libraryID, expected.key);
    const path = this._collectionPath(collection);
    if (!path || JSON.stringify(path) !== JSON.stringify(expected.path)) {
      throw this._error(409, "collection_changed", "目标分类已删除、移动或改名，请刷新预览后重新选择。");
    }
    return collection;
  },

  _validateFields(itemTypeID, fields) {
    const invalid = [];
    for (const field of Object.keys(fields || {})) {
      const fieldID = Zotero.ItemFields.getID(field);
      const ok = fieldID && (Zotero.ItemFields.isValidForType(fieldID, itemTypeID)
        || Zotero.ItemFields.getFieldIDFromTypeAndBase(itemTypeID, field));
      if (!ok) invalid.push(field);
    }
    return invalid;
  },

  _validateCreators(itemTypeID, creators) {
    const invalid = [];
    (creators || []).forEach((creator, index) => {
      const typeID = Zotero.CreatorTypes.getID(creator.creatorType);
      if (!typeID || !Zotero.CreatorTypes.isValidForItemType(typeID, itemTypeID)) {
        invalid.push({ index, creatorType: creator.creatorType, reason: "creator_type" });
      }
      const single = typeof creator.name === "string";
      const split = typeof creator.lastName === "string";
      if (single === split) invalid.push({ index, reason: "name_shape" });
    });
    return invalid;
  },

  // ------------------------------------------------------------- handlers ---

  async apiStatus() {
    const libraries = [this._libraryDescriptor(Zotero.Libraries.userLibraryID)];
    for (const group of Zotero.Groups.getAll()) {
      libraries.push({ type: "group", groupID: group.id, name: group.name, editable: !!group.editable });
    }
    return {
      schema: this.SCHEMA,
      pluginVersion: this.version,
      zoteroVersion: this.zoteroVersion(),
      verified: this.isVerified(),
      writeEnabled: this.writeEnabled(),
      collectionsEnabled: true,
      prefillEnabled: this.isVerified(),
      instanceId: this.instanceId,
      libraries,
    };
  },

  apiCollections(data) {
    const id = this._resolveLibrary(data.library);
    const collections = [];
    for (const collection of Zotero.Collections.getByLibrary(id, true)) {
      const path = this._collectionPath(collection);
      if (path) collections.push({ key: collection.key, path });
    }
    return { instanceId: this.instanceId, library: this._libraryDescriptor(id), collections };
  },

  async apiCheckCollection(data) {
    const id = this._resolveLibrary(data.library);
    const collection = this._checkedCollection(id, data.collection);
    const members = {};
    for (const key of data.itemKeys || []) {
      const { item } = await this._getItem(data.library, key);
      if (!item || item.deleted || !item.isRegularItem()) {
        members[key] = "missing";
        continue;
      }
      await item.loadDataType("collections");
      members[key] = item.inCollection(collection.id) ? "included" : "available";
    }
    return { collectionKey: collection.key, members };
  },

  async apiAddToCollection(data) {
    const { libraryID, item } = await this._getItem(data.library, data.key);
    let added = false;
    await Zotero.DB.executeTransaction(async () => {
      if (!Zotero.Libraries.get(libraryID).editable) {
        throw this._error(403, "library_read_only", "当前 Zotero 文库只读。");
      }
      if (!item || item.deleted || !item.isRegularItem()) {
        throw this._error(404, "item_not_found", "原书目已失效，请核对关联。");
      }
      await item.loadDataType("collections");
      const collection = this._checkedCollection(libraryID, data.collection);
      if (item.inCollection(collection.id)) return;
      if (item.hasChanged()) {
        throw this._error(409, "item_busy", "请先在 Zotero 中完成当前书目的编辑。");
      }
      item.addToCollection(collection.id);
      await item.save({ skipDateModifiedUpdate: true });
      added = true;
    });
    return { key: item.key, collectionKey: data.collection.key, added };
  },

  async apiSearch(data) {
    const libraryID = this._resolveLibrary(data.library);
    const search = new Zotero.Search();
    search.libraryID = libraryID;
    if (data.q) search.addCondition("quicksearch-titleCreatorYear", "contains", String(data.q));
    if (data.isbn) search.addCondition("ISBN", "contains", String(data.isbn));
    if (data.title) search.addCondition("title", "contains", String(data.title));
    search.addCondition("noChildren", "true");
    const ids = await search.search();
    const items = (await Zotero.Items.getAsync(ids)).filter((item) => item.isRegularItem() && !item.deleted);
    const limit = Math.min(Number(data.limit) || 50, 200);
    return {
      total: items.length,
      items: items.slice(0, limit).map((item) => ({
        key: item.key,
        itemType: item.itemType,
        title: item.getField("title"),
        creators: item.getCreatorsJSON(),
        date: item.getField("date"),
        dateModified: item.dateModified,
      })),
    };
  },

  async apiGet(data) {
    const { item } = await this._getItem(data.library, data.key);
    if (!item) throw this._error(404, "item_not_found", "item not found");
    return { item: this._snapshot(item) };
  },

  async apiCreate(data, inCollection = false) {
    const libraryID = this._resolveLibrary(data.library);
    const library = Zotero.Libraries.get(libraryID);
    if (!library.editable) throw this._error(403, "library_read_only", "library is read-only");
    const key = Zotero.DataObjectUtilities.checkKey(data.key);
    if (!key) throw this._error(400, "bad_key", "a valid pre-allocated key is required");
    if (!data.requestId) throw this._error(400, "bad_request", "requestId is required");

    const existing = await Zotero.Items.getByLibraryAndKeyAsync(libraryID, key);
    if (existing) {
      if (inCollection) {
        await existing.loadDataType("collections");
        const collection = this._checkedCollection(libraryID, data.collection);
        if (!existing.inCollection(collection.id)) {
          throw this._error(409, "collection_conflict", "同键书目已存在，请核对其分类。");
        }
      }
      this.log(`create ${data.requestId}: key ${key} already exists`);
      return { created: false, existing: true, item: this._snapshot(existing) };
    }

    const itemTypeID = Zotero.ItemTypes.getID(data.itemType);
    if (!itemTypeID) throw this._error(400, "invalid_item_type", `unknown item type ${data.itemType}`);
    const invalidFields = this._validateFields(itemTypeID, data.fields);
    const invalidCreators = this._validateCreators(itemTypeID, data.creators);
    if (invalidFields.length || invalidCreators.length) {
      throw this._error(400, "invalid_fields", "fields not valid for item type", { invalidFields, invalidCreators });
    }

    let item;
    await Zotero.DB.executeTransaction(async () => {
      item = new Zotero.Item(data.itemType);
      item.libraryID = libraryID;
      item.key = key;
      item._markAllDataTypeLoadStates(true);
      for (const [field, value] of Object.entries(data.fields || {})) {
        item.setField(field, value);
      }
      if (data.creators && data.creators.length) item.setCreators(data.creators);
      if (inCollection) {
        item.addToCollection(this._checkedCollection(libraryID, data.collection).id);
      }
      await item.save();
    });
    this.log(`create ${data.requestId}: created ${libraryID}/${key}`);
    return { created: true, existing: false, item: this._snapshot(item) };
  },

  async apiUpdate(data) {
    const libraryID = this._resolveLibrary(data.library);
    const library = Zotero.Libraries.get(libraryID);
    if (!library.editable) throw this._error(403, "library_read_only", "library is read-only");
    const key = Zotero.DataObjectUtilities.checkKey(data.key);
    if (!key) throw this._error(400, "bad_key", "invalid item key");
    const changes = data.changes || {};
    const expected = data.expected || {};
    const changeFields = changes.fields || {};

    let result;
    await Zotero.DB.executeTransaction(async () => {
      const item = await Zotero.Items.getByLibraryAndKeyAsync(libraryID, key);
      if (!item) throw this._error(404, "item_not_found", "item not found");
      await item.loadAllData();
      if (item.deleted) throw this._error(409, "item_deleted", "item is in trash");

      const invalidFields = this._validateFields(item.itemTypeID, changeFields);
      const invalidCreators = changes.creators ? this._validateCreators(item.itemTypeID, changes.creators) : [];
      if (invalidFields.length || invalidCreators.length) {
        throw this._error(400, "invalid_fields", "fields not valid for item type", { invalidFields, invalidCreators });
      }

      // Field-level optimistic check: every field we are about to change must still
      // hold the value the user previewed. Item `version` is a sync version and does
      // not change on local edits, so it is not used as the precondition.
      const conflicts = [];
      const expectedFields = expected.fields || {};
      for (const field of Object.keys(changeFields)) {
        if (!(field in expectedFields)) {
          conflicts.push({ field, reason: "missing_expected" });
          continue;
        }
        const current = item.getField(field);
        if (current !== expectedFields[field]) conflicts.push({ field, expected: expectedFields[field], current });
      }
      if (changes.creators) {
        const current = JSON.stringify(item.getCreatorsJSON());
        if (!("creators" in expected) || JSON.stringify(expected.creators) !== current) {
          conflicts.push({ field: "creators", reason: "changed", current: item.getCreatorsJSON() });
        }
      }
      if (conflicts.length) {
        throw this._error(409, "conflict", "target changed since preview", { conflicts, item: this._snapshot(item) });
      }

      const before = { version: item.version, dateModified: item.dateModified, synced: item.synced };
      for (const [field, value] of Object.entries(changeFields)) item.setField(field, value);
      if (changes.creators) item.setCreators(changes.creators);
      const changed = item.hasChanged();
      if (changed) await item.save();
      result = {
        changed,
        before,
        dateModifiedChangedElsewhere: !!expected.dateModified && expected.dateModified !== before.dateModified,
        item: this._snapshot(item),
      };
    });
    this.log(`update ${libraryID}/${key}: changed=${result.changed}`);
    return result;
  },

  async apiOpen(data) {
    const { item } = await this._getItem(data.library, data.key);
    if (!item) throw this._error(404, "item_not_found", "item not found");
    let win = Zotero.getMainWindow();
    if (!win) {
      Zotero.openMainWindow();
      win = Zotero.getMainWindow();
    }
    const pane = win && win.ZoteroPane;
    if (!pane) throw this._error(503, "no_window", "Zotero main window not available");
    await pane.selectItem(item.id);
    Zotero.Utilities.Internal.activate(win);
    return { opened: true };
  },

  async apiTestCreateGroup(data) {
    const groupID = Number(data.groupID);
    if (Zotero.Groups.exists(groupID)) {
      const group = Zotero.Groups.get(groupID);
      return { groupID, created: false, editable: !!group.editable };
    }
    const group = new Zotero.Group();
    group.id = groupID;
    group.name = String(data.name || `Test group ${groupID}`);
    group.description = "";
    group.version = 0;
    group.editable = !!data.editable;
    group.filesEditable = !!data.editable;
    await group.saveTx();
    return { groupID, created: true, editable: !!group.editable };
  },

  async apiTestSetPref(data) {
    const allowed = ["test.autoAction", "test.autoActionUnclaimed", "test.pretendZoteroVersion", "writeEnabled"];
    if (!allowed.includes(data.name)) throw this._error(400, "bad_pref", "pref not allowed");
    if (data.value === null || data.value === undefined) {
      Zotero.Prefs.clear(this.PREF + data.name, true);
    } else {
      this.setPref(data.name, data.value);
    }
    return { name: data.name, value: this.pref(data.name, null) };
  },

  async apiTestQuit() {
    Zotero.Promise.delay(200).then(() => {
      Services.startup.quit(Components.interfaces.nsIAppStartup.eAttemptQuit);
    });
    return { quitting: true };
  },

  // -------------------------------------------------- integration patches ---

  _patch(target, name, makeWrapper) {
    const original = target[name];
    if (typeof original !== "function") throw new Error(`cannot patch ${name}`);
    target[name] = makeWrapper(original);
    this._patches.push({ target, name, original });
  },

  _installIntegrationPatches() {
    if (!this.isVerified()) {
      // Never touch Zotero internals on an unverified build. Bibliographic reads keep
      // working; the client sees verified=false in token.json / status.
      this.log(`integration patches skipped: Zotero ${this.zoteroVersion()} unverified`);
      return;
    }
    const bridge = this;
    const I = Zotero.Integration;

    for (const name of ["addEditCitation", "addCitation"]) {
      this._patch(I.Interface.prototype, name, (original) => async function (...args) {
        const marker = { ctx: null };
        bridge._ifaceMarker = marker;
        try {
          const result = await original.apply(this, args);
          if (marker.ctx && marker.ctx.accepted) {
            await bridge._status(marker.ctx, "inserted", { command: name });
            marker.ctx.finished = true;
          }
          return result;
        } catch (e) {
          if (marker.ctx && marker.ctx.accepted) {
            await bridge._status(marker.ctx, "failed", { stage: "update_document", error: String(e && e.message || e) });
            marker.ctx.finished = true;
          }
          throw e;
        } finally {
          if (bridge._ifaceMarker === marker) bridge._ifaceMarker = null;
        }
      });
    }

    this._patch(I.Session.prototype, "cite", (original) => async function (field, addNote = false, addAnnotations = false) {
      let ctx = null;
      if (!field && !addNote && !addAnnotations) {
        try {
          ctx = await bridge._claimForCitation();
        } catch (e) {
          bridge.log(`claim error: ${e && e.stack || e}`);
          ctx = null;
        }
      }
      if (!ctx) return original.apply(this, arguments);

      if (bridge._ifaceMarker) bridge._ifaceMarker.ctx = ctx;
      bridge._activeCtx = ctx;
      try {
        const citations = await original.apply(this, arguments);
        ctx.accepted = true;
        await bridge._status(ctx, "accepted", { citations: citations ? citations.length : 0 });
        return citations;
      } catch (e) {
        ctx.finished = true;
        if (e instanceof Zotero.Exception.UserCancelled) {
          await bridge._status(ctx, "canceled");
        } else {
          await bridge._status(ctx, "failed", { stage: "cite", error: String(e && e.message || e) });
        }
        throw e;
      } finally {
        if (bridge._activeCtx === ctx) bridge._activeCtx = null;
      }
    });

    this._patch(I, "displayDialog", (original) => function (url, options, io, windowType) {
      const ctx = bridge._activeCtx;
      let watch = null;
      if (ctx && !ctx.injected && windowType === "citation" && io && io.citation
          && io.citation.citationItems.length === 0 && !io.isCitingNotes && !io.isAddingAnnotations) {
        io.citation.citationItems = ctx.resolved.map((r) => ({ id: r.itemID }));
        ctx.injected = true;
        bridge._status(ctx, "prefilled", { items: ctx.resolved.map((r) => r.key) });
        watch = { ctx, action: bridge.testEnabled() ? bridge.pref("test.autoAction", "") : "" };
      } else if (bridge.testEnabled()) {
        const action = windowType === "documentPreferences"
          ? bridge.pref("test.autoAcceptDocPrefs", true) && "accept-docprefs"
          : bridge.pref("test.autoActionUnclaimed", "");
        if (action) watch = { ctx: null, action, windowType };
      }
      const promise = original.apply(this, arguments);
      if (watch) bridge._watchDialog(watch);
      return promise;
    });

    this.log(`integration patches installed (verified=${this.isVerified()})`);
  },

  _uninstallIntegrationPatches() {
    while (this._patches.length) {
      const { target, name, original } = this._patches.pop();
      target[name] = original;
    }
  },

  async _watchDialog({ ctx, action, windowType }) {
    const started = Date.now();
    while (Date.now() - started < 30000) {
      await Zotero.Promise.delay(200);
      const win = Zotero.Integration.currentWindow;
      if (!win || win.closed || !win.document || win.document.readyState !== "complete") continue;
      const href = String(win.location && win.location.href || "");
      const wanted = action === "accept-docprefs" ? "integrationDocPrefs" : "citationDialog";
      if (!href.includes(wanted)) continue;
      if (action === "accept-docprefs") {
        const dialog = win.document.querySelector("dialog");
        if (!dialog) continue;
        await Zotero.Promise.delay(500);
        this.log("test: auto-accepting document preferences");
        dialog.acceptDialog();
        return;
      }
      const state = win.DIALOG_STATE;
      const manager = win.CitationDataManager;
      if (!state || !state.loaded || !manager) continue;
      await Zotero.Promise.delay(400);
      const displayed = manager.items.map((bubble) => bubble.item && bubble.item.key);
      const typeSwitch = win.document.getElementById("dialog-type-setting");
      const dialogTypeSwitchHidden = !!(typeSwitch && typeSwitch.hidden);
      if (ctx) {
        await this._status(ctx, "dialog_loaded", { displayedKeys: displayed, dialogTypeSwitchHidden });
      } else {
        this.log(`test: unclaimed citation dialog loaded with ${displayed.length} items`);
        this._lastUnclaimedDialog = { at: new Date().toISOString(), displayedKeys: displayed, dialogTypeSwitchHidden };
      }
      if (action === "accept" || action === "cancel") {
        const button = win.document.getElementById(action === "accept" ? "accept-button" : "cancel-button");
        this.log(`test: auto ${action}`);
        if (button && !button.disabled && !button.hidden) button.click();
        else if (action === "accept" && typeof win.accept === "function") win.accept();
        else if (typeof win.cancel === "function") win.cancel();
      }
      return;
    }
    this.log(`test: dialog watch timed out (${action})`);
  },

  // ------------------------------------------------------------- handoff ---

  async _claimForCitation() {
    const pendingPath = PathUtils.join(this.bridgeDir, "pending.json");
    if (!(await IOUtils.exists(pendingPath))) return null;

    if (!this.isVerified()) {
      // Do not consume the selection; report why it was not used.
      try {
        const req = await IOUtils.readJSON(pendingPath);
        if (req && req.requestId) {
          await this._statusRaw(req.requestId, "version_unverified", { zoteroVersion: this.zoteroVersion() }, []);
        }
      } catch (e) {}
      return null;
    }

    const tmpClaim = PathUtils.join(this.bridgeDir, "claimed", `claim-${Date.now()}-${this._uuid()}.json`);
    try {
      await IOUtils.move(pendingPath, tmpClaim, { noOverwrite: true });
    } catch (e) {
      return null; // someone else claimed or revoked it
    }
    let req;
    try {
      req = await IOUtils.readJSON(tmpClaim);
    } catch (e) {
      this.log(`claim: unreadable selection ${tmpClaim}`);
      return null;
    }
    const requestId = String(req.requestId || "");
    if (!/^[A-Za-z0-9_-]{8,80}$/.test(requestId)) {
      this.log("claim: invalid requestId");
      return null;
    }
    try {
      await IOUtils.move(tmpClaim, PathUtils.join(this.bridgeDir, "claimed", `${requestId}.json`));
    } catch (e) {}

    const ctx = { requestId, req, resolved: [], history: [], injected: false, accepted: false, finished: false };
    if (req.schema !== this.SCHEMA) {
      await this._status(ctx, "invalid_request", { reason: "schema" });
      return null;
    }
    if (!req.expiresAt || Date.parse(req.expiresAt) <= Date.now()) {
      await this._status(ctx, "expired", { expiresAt: req.expiresAt });
      return null;
    }
    if (req.instanceId !== this.instanceId) {
      await this._status(ctx, "instance_mismatch", { expected: req.instanceId, actual: this.instanceId });
      return null;
    }
    const problems = [];
    for (const entry of req.items || []) {
      try {
        const { libraryID, item } = await this._getItem(entry.library, entry.key);
        if (!item) problems.push({ key: entry.key, reason: "not_found" });
        else if (item.deleted) problems.push({ key: entry.key, reason: "deleted" });
        else if (!item.isRegularItem()) problems.push({ key: entry.key, reason: "not_regular_item" });
        else ctx.resolved.push({ key: item.key, libraryID, itemID: item.id });
      } catch (e) {
        problems.push({ key: entry.key, reason: e.bridgeCode || "error" });
      }
    }
    if (!ctx.resolved.length || problems.length) {
      await this._status(ctx, "invalid_items", { problems });
      return null;
    }
    await this._status(ctx, "claimed", { items: ctx.resolved.map((r) => r.key) });
    return ctx;
  },

  async _status(ctx, state, detail = {}) {
    ctx.history.push(Object.assign({ state, at: new Date().toISOString() }, detail));
    await this._statusRaw(ctx.requestId, state, detail, ctx.history);
  },

  _statusRaw(requestId, state, detail, history) {
    const path = PathUtils.join(this.bridgeDir, "status", `${requestId}.json`);
    const body = {
      schema: this.SCHEMA,
      requestId,
      state,
      detail,
      instanceId: this.instanceId,
      updatedAt: new Date().toISOString(),
      history: history.length ? history : [Object.assign({ state, at: new Date().toISOString() }, detail)],
    };
    this.log(`status ${requestId} -> ${state}`);
    const next = this._writeChain.then(() => this._atomicWriteJSON(path, body));
    this._writeChain = next.catch(() => {});
    return next;
  },
};
