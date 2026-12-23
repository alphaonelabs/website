import assert from "node:assert/strict";
import test from "node:test";
import { indexedDB } from "fake-indexeddb";
import {
  LEARN_DATABASE_NAME,
  StorageInitializationError,
  StorageMigrationError,
  StorageQuotaError,
  StorageSecurityError,
  StorageTransactionError,
  StorageUnavailableError,
  openLearnStorage,
} from "../public/js/learn-storage.js";

function freshIndexedDB() {
  return indexedDB;
}

async function deleteDatabase() {
  await new Promise((resolve, reject) => {
    const request = freshIndexedDB().deleteDatabase(LEARN_DATABASE_NAME);
    request.onsuccess = () => resolve();
    request.onerror = () => reject(request.error);
    request.onblocked = () => reject(new Error("Test IndexedDB cleanup is blocked by an open connection."));
  });
}

test.beforeEach(deleteDatabase);
test.afterEach(deleteDatabase);

test("initializes the metadata store and supports CRUD after a real commit", async () => {
  const storage = await openLearnStorage({ indexedDB: freshIndexedDB() });
  await storage.put({ key: "schema-version", value: 1 });
  assert.deepEqual(await storage.get("schema-version"), { key: "schema-version", value: 1 });
  assert.deepEqual(await storage.list(), [{ key: "schema-version", value: 1 }]);
  await storage.delete("schema-version");
  assert.deepEqual(await storage.list(), []);
  await storage.put({ key: "temporary", value: true });
  await storage.clear();
  assert.deepEqual(await storage.list(), []);
  storage.close();
});

test("repeated initialization is safe and reopens the same database", async () => {
  const first = await openLearnStorage({ indexedDB: freshIndexedDB() });
  await first.put({ key: "persisted", value: "yes" });
  first.close();
  const second = await openLearnStorage({ indexedDB: freshIndexedDB() });
  assert.deepEqual(await second.get("persisted"), { key: "persisted", value: "yes" });
  second.close();
});

test("runs ordered migrations during a version upgrade", async () => {
  const order = [];
  const first = await openLearnStorage({ indexedDB: freshIndexedDB() });
  first.close();
  const upgraded = await openLearnStorage({
    indexedDB: freshIndexedDB(),
    version: 3,
    migrations: [
      { version: 2, migrate() { order.push(2); } },
      { version: 3, migrate() { order.push(3); } },
    ],
  });
  assert.deepEqual(order, [2, 3]);
  upgraded.close();
});

test("failed migrations reject initialization", async () => {
  const first = await openLearnStorage({ indexedDB: freshIndexedDB() });
  first.close();
  await assert.rejects(
    openLearnStorage({
      indexedDB: freshIndexedDB(),
      version: 2,
      migrations: [{ version: 2, migrate() { throw new Error("broken migration"); } }],
    }),
    StorageMigrationError,
  );
});

test("reports unavailable IndexedDB", async () => {
  await assert.rejects(openLearnStorage({ indexedDB: null }), StorageUnavailableError);
});

test("rejects explicit invalid versions", async () => {
  for (const version of [0, null, false, "", 1.5]) {
    await assert.rejects(openLearnStorage({ indexedDB, version }), StorageInitializationError);
  }
});

test("rolls back asynchronously failing and already-aborted migrations", async () => {
  const initial = await openLearnStorage({ indexedDB });
  initial.close();
  for (const migrate of [
    async (db) => {
      db.createObjectStore("unsaved");
      throw new Error("asynchronous failure");
    },
    (_db, transaction) => {
      transaction.abort();
      throw new Error("explicit abort");
    },
  ]) {
    await assert.rejects(
      openLearnStorage({ indexedDB, version: 2, migrations: [{ version: 2, migrate }] }),
      StorageMigrationError,
    );
    const unchanged = await openLearnStorage({ indexedDB });
    assert.equal(unchanged.database.objectStoreNames.contains("unsaved"), false);
    unchanged.close();
  }
});

test("a rejected blocked open never runs its migration or holds another connection", async () => {
  const initial = await openLearnStorage({ indexedDB });
  initial.database.onversionchange = null;
  let blockedMigrationRan = false;
  try {
    await assert.rejects(
      openLearnStorage({
        indexedDB,
        version: 2,
        migrations: [{ version: 2, migrate() { blockedMigrationRan = true; } }],
      }),
      /upgrade is blocked/,
    );
  } finally {
    initial.close();
  }
  const upgraded = await openLearnStorage({ indexedDB, version: 2 });
  assert.equal(blockedMigrationRan, false);
  upgraded.close();
});

test("classifies quota failures and transaction failures", async () => {
  const storage = await openLearnStorage({ indexedDB: freshIndexedDB() });
  const originalTransaction = storage.database.transaction.bind(storage.database);
  storage.database.transaction = () => {
    const error = new DOMException("quota", "QuotaExceededError");
    throw error;
  };
  await assert.rejects(storage.put({ key: "quota", value: true }), StorageQuotaError);
  storage.database.transaction = originalTransaction;
  await assert.rejects(storage.get("missing", "unknown"), StorageTransactionError);
  storage.close();
});

test("preserves the cause of a write rejected by an active transaction", async () => {
  const storage = await openLearnStorage({
    indexedDB,
    version: 2,
    migrations: [{
      version: 2,
      migrate(database) {
        const store = database.createObjectStore("unique-meta", { keyPath: "key" });
        store.createIndex("unique-value", "value", { unique: true });
      },
    }],
  });
  try {
    await storage.put({ key: "first", value: "unique" }, "unique-meta");
    await assert.rejects(
      storage.put({ key: "second", value: "unique" }, "unique-meta"),
      (error) => error instanceof StorageTransactionError && error.cause?.name === "ConstraintError",
    );
    assert.deepEqual(await storage.list("unique-meta"), [{ key: "first", value: "unique" }]);
  } finally {
    storage.close();
  }
});

test("rejects credential-like metadata and never writes it", async () => {
  const storage = await openLearnStorage({ indexedDB: freshIndexedDB() });
  await assert.rejects(storage.put({ key: "edu_token", value: "secret" }), StorageSecurityError);
  await assert.rejects(storage.put({ key: "safe", value: { password: "secret" } }), StorageSecurityError);
  await assert.rejects(
    storage.put({ key: "safe", value: new Map([["password", "secret"]]) }),
    StorageSecurityError,
  );
  const nested = new Set();
  nested.add(nested);
  nested.add({ refreshToken: "secret" });
  await assert.rejects(storage.put({ key: "safe", value: nested }), StorageSecurityError);
  assert.deepEqual(await storage.list(), []);
  const ordinary = { key: "quiz-session-count", value: { tokenizerVersion: 2, sessionCount: 1 } };
  await storage.put(ordinary);
  assert.deepEqual(await storage.get(ordinary.key), ordinary);
  storage.close();
});

test("reopening at a newer version preserves metadata", async () => {
  const first = await openLearnStorage({ indexedDB: freshIndexedDB() });
  await first.put({ key: "keep", value: { retained: true } });
  first.close();
  const second = await openLearnStorage({
    indexedDB: freshIndexedDB(),
    version: 2,
    migrations: [{ version: 2, migrate() {} }],
  });
  assert.deepEqual(await second.get("keep"), { key: "keep", value: { retained: true } });
  second.close();
});
