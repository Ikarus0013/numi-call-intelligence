// NUM-1591: install a fresh, in-memory IndexedDB implementation for tests.
// `fake-indexeddb/auto` wires globalThis.indexedDB + IDBKeyRange etc. Each test
// file resets the factory in a beforeEach so state never leaks between cases.
import "fake-indexeddb/auto";
