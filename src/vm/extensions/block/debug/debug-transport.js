const CHAR_NAMES = {
    '0b500100-607f-4151-9091-7d008d6ffc5c': 'COMMAND',
    '0b500101-607f-4151-9091-7d008d6ffc5c': 'STATE',
    '0b500102-607f-4151-9091-7d008d6ffc5c': 'MOTION',
    '0b500110-607f-4151-9091-7d008d6ffc5c': 'PIN_EVENT',
    '0b500111-607f-4151-9091-7d008d6ffc5c': 'ACTION_EVENT',
    '0b500120-607f-4151-9091-7d008d6ffc5c': 'ANALOG_0',
    '0b500121-607f-4151-9091-7d008d6ffc5c': 'ANALOG_1',
    '0b500122-607f-4151-9091-7d008d6ffc5c': 'ANALOG_2',
    '0b500130-607f-4151-9091-7d008d6ffc5c': 'MESSAGE'
};

const DEFAULT_MAX_ENTRIES = 2000;
const DEFAULT_SNAPSHOT_DELAY_MS = 1000;

const attachedDevices = new WeakSet();
let activeVisibilityListener = null;
let activeVisibilityDoc = null;

const round2 = value => Math.round(value * 100) / 100;

const defaultNow = () => {
    if (typeof performance !== 'undefined' && typeof performance.now === 'function') {
        return performance.now();
    }
    return Date.now();
};

const getVisibilityState = () => (
    typeof document !== 'undefined' && document.visibilityState ? document.visibilityState : null
);

const getSearchParams = () => {
    if (typeof window === 'undefined' || !window.location || !window.location.search) {
        return null;
    }
    try {
        return new URLSearchParams(window.location.search);
    } catch (err) {
        return null;
    }
};

/**
 * Resolve a GATT characteristic UUID into a short human-readable name.
 * @param {?string} uuid - characteristic UUID string.
 * @returns {?string} short characteristic name or lowercased UUID.
 */
export const resolveCharacteristicName = uuid => {
    if (!uuid) return null;
    const normalized = String(uuid).toLowerCase();
    return CHAR_NAMES[normalized] || normalized;
};

/**
 * Read debug telemetry configuration from window.__MBIT_MORE_DEBUG__ and URL query params.
 * @returns {{collectorUrl: ?string, autoDownload: boolean, snapshotDelayMs: number}} resolved config.
 */
export const getDebugConfig = () => {
    const dbg = typeof window !== 'undefined' ? window.__MBIT_MORE_DEBUG__ : null;
    const dbgObj = (typeof dbg === 'object' && dbg !== null) ? dbg : {};
    const params = getSearchParams();

    let collectorUrl = null;
    if (typeof dbgObj.collectorUrl === 'string' && dbgObj.collectorUrl.length > 0) {
        collectorUrl = dbgObj.collectorUrl;
    } else if (params) {
        const queryCollector = params.get('mbitMoreCollector');
        if (queryCollector && queryCollector.length > 0) {
            collectorUrl = queryCollector;
        }
    }

    let autoDownload = false;
    if (typeof dbgObj.autoDownload === 'boolean') {
        autoDownload = dbgObj.autoDownload;
    } else if (params) {
        const queryAutoDownload = params.get('mbitMoreAutoDownload');
        autoDownload = queryAutoDownload === '1' || queryAutoDownload === 'true';
    }

    let snapshotDelayMs = DEFAULT_SNAPSHOT_DELAY_MS;
    if (typeof dbgObj.snapshotDelayMs === 'number' &&
        Number.isFinite(dbgObj.snapshotDelayMs) &&
        dbgObj.snapshotDelayMs >= 0) {
        snapshotDelayMs = dbgObj.snapshotDelayMs;
    } else if (params) {
        const rawDelay = params.get('mbitMoreSnapshotDelayMs');
        if (rawDelay !== null && rawDelay !== '') {
            const parsedDelay = Number(rawDelay);
            if (Number.isFinite(parsedDelay) && parsedDelay >= 0) {
                snapshotDelayMs = parsedDelay;
            }
        }
    }

    return {
        collectorUrl,
        autoDownload,
        snapshotDelayMs
    };
};

/**
 * Check whether browser-side BLE debug telemetry is enabled.
 * @returns {boolean} true if enabled via query string or window global.
 */
export const isDebugEnabled = () => {
    if (typeof window === 'undefined') {
        return false;
    }
    const dbg = window.__MBIT_MORE_DEBUG__;
    if (dbg === true) {
        return true;
    }
    if (typeof dbg === 'object' && dbg !== null) {
        return dbg.enabled !== false;
    }
    const params = getSearchParams();
    if (params) {
        const value = params.get('mbitMoreDebug');
        return value === '1' || value === 'true';
    }
    return false;
};

const bytesToHex = bytes => {
    const parts = [];
    for (let i = 0; i < bytes.length; i++) {
        parts.push(bytes[i].toString(16).padStart(2, '0'));
    }
    return parts.join('');
};

const decodeBase64Bytes = str => {
    if (typeof atob === 'function') {
        const raw = atob(str);
        const bytes = new Uint8Array(raw.length);
        for (let i = 0; i < raw.length; i++) {
            bytes[i] = raw.charCodeAt(i) & 0xff;
        }
        return bytes;
    }
    if (typeof Buffer !== 'undefined') {
        return new Uint8Array(Buffer.from(str, 'base64'));
    }
    return null;
};

/**
 * Convert a base64 string or binary buffer into hex string and byte length.
 * @param {*} payload - incoming or outgoing payload.
 * @param {string} [encoding] - payload encoding hint.
 * @returns {{hex: ?string, len: ?number}} hex representation and byte length.
 */
export const payloadToHexAndLen = (payload, encoding = 'base64') => {
    if (payload === null || payload === undefined) {
        return {hex: null, len: null};
    }
    try {
        let bytes = null;
        if (typeof payload === 'string') {
            if (!encoding || encoding === 'base64') {
                bytes = decodeBase64Bytes(payload);
            } else {
                const chars = new Uint8Array(payload.length);
                for (let i = 0; i < payload.length; i++) {
                    chars[i] = payload.charCodeAt(i) & 0xff;
                }
                bytes = chars;
            }
        } else if (payload instanceof ArrayBuffer) {
            bytes = new Uint8Array(payload);
        } else if (ArrayBuffer.isView(payload)) {
            bytes = new Uint8Array(payload.buffer, payload.byteOffset, payload.byteLength);
        } else if (Array.isArray(payload)) {
            bytes = new Uint8Array(payload);
        }
        if (!bytes) {
            return {hex: null, len: null};
        }
        return {
            hex: bytesToHex(bytes),
            len: bytes.length
        };
    } catch (err) {
        return {hex: null, len: null};
    }
};

const formatError = err => {
    if (err === null || err === undefined) return null;
    if (typeof err === 'string') return err;
    if (typeof err === 'object') {
        if (err.message) {
            return err.name ? `${err.name}: ${err.message}` : String(err.message);
        }
        if (err.name) {
            return String(err.name);
        }
    }
    return String(err);
};

const computeRttStats = values => {
    if (values.length === 0) {
        return null;
    }
    const sorted = values.slice().sort((a, b) => a - b);
    let sum = 0;
    for (let i = 0; i < sorted.length; i++) {
        sum += sorted[i];
    }
    const p50Index = Math.min(sorted.length - 1, Math.max(0, Math.ceil(0.5 * sorted.length) - 1));
    const p95Index = Math.min(sorted.length - 1, Math.max(0, Math.ceil(0.95 * sorted.length) - 1));
    return {
        count: sorted.length,
        avgMs: round2(sum / sorted.length),
        p50Ms: round2(sorted[p50Index]),
        p95Ms: round2(sorted[p95Index]),
        maxMs: round2(sorted[sorted.length - 1])
    };
};

/**
 * Ring-buffer telemetry store for browser-side BLE/Serial transport tracing.
 */
export class DebugTraceStore {
    /**
     * @param {object} [options] - configuration options.
     * @param {number} [options.maxEntries=2000] - maximum ring-buffer capacity.
     * @param {function(): number} [options.now] - high-resolution clock function in ms.
     * @param {?string} [options.route] - transport route name ('ble' | 'serial').
     */
    constructor (options = {}) {
        this.maxEntries = options.maxEntries > 0 ? options.maxEntries : DEFAULT_MAX_ENTRIES;
        this._now = typeof options.now === 'function' ? options.now : defaultNow;
        this._route = options.route || null;
        this._entries = [];
        this._droppedEntries = 0;
        this._seq = 0;
        this._maxInFlight = 0;
        this._lastSnapshot = null;
    }

    /**
     * Append an operation record to the ring buffer.
     * @param {object} data - telemetry fields.
     * @returns {object} stored entry object.
     */
    record (data) {
        this._seq += 1;
        const inFlightCount = typeof data.inFlightCount === 'number' ? data.inFlightCount : 0;
        if (inFlightCount > this._maxInFlight) {
            this._maxInFlight = inFlightCount;
        }
        const route = data.route || this._route || null;
        if (route) {
            this._route = route;
        }
        const entry = {
            seq: this._seq,
            ts: typeof data.ts === 'number' ? round2(data.ts) : round2(this._now()),
            wallTs: typeof data.wallTs === 'number' ? data.wallTs : Date.now(),
            route,
            op: data.op,
            ch: data.ch === undefined ? null : data.ch,
            rttMs: typeof data.rttMs === 'number' ? round2(data.rttMs) : null,
            payloadHex: data.payloadHex === undefined ? null : data.payloadHex,
            payloadLen: typeof data.payloadLen === 'number' ? data.payloadLen : null,
            bleBusyAtStart: data.bleBusyAtStart === undefined ? null : data.bleBusyAtStart,
            inFlightCount,
            contention: inFlightCount > 1,
            error: data.error === undefined ? null : data.error,
            meta: data.meta === undefined ? null : data.meta
        };
        this._entries.push(entry);
        if (this._entries.length > this.maxEntries) {
            this._entries.shift();
            this._droppedEntries += 1;
        }
        return entry;
    }

    /**
     * Return buffered trace entries, optionally filtered.
     * @param {object} [filter] - optional filter criteria.
     * @param {string} [filter.op] - filter by operation name.
     * @param {string} [filter.ch] - filter by characteristic short name.
     * @param {boolean} [filter.errorsOnly] - keep only entries with errors.
     * @param {boolean} [filter.contentionOnly] - keep only entries with inFlightCount > 1.
     * @param {number} [filter.limit] - keep only the trailing N entries.
     * @returns {Array<object>} shallow-copied trace entries.
     */
    getEntries (filter = {}) {
        const result = [];
        for (let i = 0; i < this._entries.length; i++) {
            const entry = this._entries[i];
            if (filter.op && entry.op !== filter.op) continue;
            if (filter.ch && entry.ch !== filter.ch) continue;
            if (filter.errorsOnly && !entry.error) continue;
            if (filter.contentionOnly && !entry.contention) continue;
            result.push({...entry});
        }
        if (typeof filter.limit === 'number' && filter.limit >= 0) {
            return filter.limit === 0 ? [] : result.slice(-filter.limit);
        }
        return result;
    }

    /**
     * Compute aggregate summary metrics over buffered entries.
     * @returns {object} summary metrics.
     */
    getSummary () {
        const countsByOp = {};
        const countsByCh = {};
        const rttValuesByOp = {};
        const rttValuesByCh = {};
        const errors = [];
        let contentionCount = 0;
        let maxInFlight = this._maxInFlight;

        for (let i = 0; i < this._entries.length; i++) {
            const e = this._entries[i];
            countsByOp[e.op] = (countsByOp[e.op] || 0) + 1;
            if (e.ch) {
                countsByCh[e.ch] = (countsByCh[e.ch] || 0) + 1;
            }
            if (typeof e.rttMs === 'number') {
                if (!rttValuesByOp[e.op]) rttValuesByOp[e.op] = [];
                rttValuesByOp[e.op].push(e.rttMs);
                if (e.ch) {
                    if (!rttValuesByCh[e.ch]) rttValuesByCh[e.ch] = [];
                    rttValuesByCh[e.ch].push(e.rttMs);
                }
            }
            if (e.contention) {
                contentionCount += 1;
            }
            if (e.inFlightCount > maxInFlight) {
                maxInFlight = e.inFlightCount;
            }
            if (e.error) {
                errors.push({...e});
            }
        }

        const rttByOp = {};
        const opKeys = Object.keys(rttValuesByOp);
        for (let i = 0; i < opKeys.length; i++) {
            const k = opKeys[i];
            rttByOp[k] = computeRttStats(rttValuesByOp[k]);
        }

        const rttByCh = {};
        const chKeys = Object.keys(rttValuesByCh);
        for (let i = 0; i < chKeys.length; i++) {
            const k = chKeys[i];
            rttByCh[k] = computeRttStats(rttValuesByCh[k]);
        }

        return {
            totalEntries: this._entries.length,
            droppedEntries: this._droppedEntries,
            route: this._route,
            countsByOp,
            countsByCh,
            rttByOp,
            rttByCh,
            contentionCount,
            maxInFlight,
            errorCount: errors.length,
            recentErrors: errors.slice(-10)
        };
    }

    /**
     * Export buffered trace and summary as a JSON string.
     * @param {object} [options] - export options.
     * @param {boolean} [options.download=false] - trigger browser JSON file download.
     * @param {boolean} [options.copy=false] - copy JSON string to clipboard if available.
     * @returns {string} formatted JSON string.
     */
    exportTrace (options = {}) {
        const payload = {
            exportedAt: new Date().toISOString(),
            userAgent: (typeof navigator !== 'undefined' && navigator.userAgent) || null,
            summary: this.getSummary(),
            entries: this.getEntries()
        };
        const json = JSON.stringify(payload, null, 2);

        if (
            options &&
            options.download === true &&
            typeof document !== 'undefined' &&
            typeof Blob !== 'undefined' &&
            typeof URL !== 'undefined' &&
            typeof URL.createObjectURL === 'function'
        ) {
            const stamp = payload.exportedAt.replace(/[:.]/g, '-');
            const blob = new Blob([json], {type: 'application/json'});
            const url = URL.createObjectURL(blob);
            const anchor = document.createElement('a');
            anchor.href = url;
            anchor.download = `mbit-more-trace-${stamp}.json`;
            document.body.appendChild(anchor);
            anchor.click();
            document.body.removeChild(anchor);
            if (typeof URL.revokeObjectURL === 'function') {
                URL.revokeObjectURL(url);
            }
        }

        if (
            options &&
            options.copy === true &&
            typeof navigator !== 'undefined' &&
            navigator.clipboard &&
            typeof navigator.clipboard.writeText === 'function'
        ) {
            navigator.clipboard.writeText(json).catch(() => null);
        }

        return json;
    }

    /**
     * Build a structured trace snapshot payload including browser environment context.
     * @param {object} [extra] - optional trigger metadata.
     * @returns {object} snapshot payload.
     */
    buildSnapshot (extra = {}) {
        return {
            exportedAt: new Date().toISOString(),
            wallTs: Date.now(),
            ts: round2(this._now()),
            userAgent: (typeof navigator !== 'undefined' && navigator.userAgent) || null,
            pageUrl: (typeof window !== 'undefined' && window.location && window.location.href) || null,
            visibilityState: getVisibilityState(),
            trigger: extra.trigger || null,
            triggers: Array.isArray(extra.triggers) ? extra.triggers.slice() : [],
            meta: extra.meta || null,
            summary: this.getSummary(),
            entries: this.getEntries()
        };
    }

    /**
     * Store the most recent captured snapshot.
     * @param {object} snapshot - snapshot payload.
     */
    setLastSnapshot (snapshot) {
        this._lastSnapshot = snapshot || null;
    }

    /**
     * Return the most recent captured snapshot, if any.
     * @returns {?object} snapshot payload or null.
     */
    getLastSnapshot () {
        return this._lastSnapshot;
    }

    /**
     * Clear all stored trace entries and counters.
     */
    clear () {
        this._entries = [];
        this._droppedEntries = 0;
        this._seq = 0;
        this._maxInFlight = 0;
        this._lastSnapshot = null;
    }
}

const resolveSharedStore = options => {
    if (options.store) {
        return options.store;
    }
    const existing = typeof window !== 'undefined' ? window.__MBIT_MORE_DEBUG__ : null;
    if (existing && typeof existing === 'object' && existing._store instanceof DebugTraceStore) {
        return existing._store;
    }
    const maxEntries = existing && typeof existing === 'object' && typeof existing.maxEntries === 'number'
        ? existing.maxEntries
        : options.maxEntries;
    return new DebugTraceStore({
        maxEntries,
        now: options.now,
        route: options.route
    });
};

const resolveRuntimeConfig = options => {
    const base = getDebugConfig();
    if (typeof options.collectorUrl === 'string' && options.collectorUrl.length > 0) {
        base.collectorUrl = options.collectorUrl;
    }
    if (typeof options.autoDownload === 'boolean') {
        base.autoDownload = options.autoDownload;
    }
    if (typeof options.snapshotDelayMs === 'number' &&
        Number.isFinite(options.snapshotDelayMs) &&
        options.snapshotDelayMs >= 0) {
        base.snapshotDelayMs = options.snapshotDelayMs;
    }
    return base;
};

const exposeGlobalApi = (store, config, sendSnapshotFn) => {
    if (typeof window === 'undefined') {
        return;
    }
    const api = {
        enabled: true,
        version: 1,
        _store: store,
        getSummary: () => store.getSummary(),
        getEntries: filter => store.getEntries(filter),
        exportTrace: exportOptions => store.exportTrace(exportOptions),
        clear: () => store.clear(),
        getLastSnapshot: () => store.getLastSnapshot(),
        setCollectorUrl: url => {
            config.collectorUrl = url || null;
        },
        sendSnapshot: (url, trigger = 'manual') => sendSnapshotFn(url, trigger)
    };
    Object.defineProperties(api, {
        collectorUrl: {
            enumerable: true,
            get: () => config.collectorUrl,
            set: val => {
                config.collectorUrl = val || null;
            }
        },
        autoDownload: {
            enumerable: true,
            get: () => config.autoDownload,
            set: val => {
                config.autoDownload = Boolean(val);
            }
        },
        snapshotDelayMs: {
            enumerable: true,
            get: () => config.snapshotDelayMs,
            set: val => {
                if (typeof val === 'number' && Number.isFinite(val) && val >= 0) {
                    config.snapshotDelayMs = val;
                }
            }
        }
    });
    window.__MBIT_MORE_DEBUG__ = api;
};

/**
 * Wrap a BLE or WebSerial transport instance with lightweight telemetry logging.
 * @param {object} transport - underlying transport instance (`BLE` or `WebSerial`).
 * @param {object} [options] - wrapper options.
 * @param {string} [options.route] - transport route ('ble' | 'serial').
 * @param {function(): boolean} [options.getBleBusy] - callback returning current bleBusy flag.
 * @param {DebugTraceStore} [options.store] - optional pre-created trace store.
 * @param {number} [options.maxEntries] - ring-buffer capacity if creating store.
 * @param {function(): number} [options.now] - high-res clock override for tests.
 * @param {boolean} [options.exposeGlobal=true] - whether to attach Console API to window.
 * @param {?string} [options.collectorUrl] - optional HTTP endpoint for auto-snapshots.
 * @param {boolean} [options.autoDownload] - whether to trigger JSON download on disconnect.
 * @param {number} [options.snapshotDelayMs] - delay before sending disconnect snapshot.
 * @param {function} [options.fetchImpl] - optional fetch implementation override for tests.
 * @returns {object} wrapped transport delegating all 7 BLE/Serial methods.
 */
export const wrapTransport = (transport, options = {}) => {
    if (!transport) {
        return transport;
    }
    const config = resolveRuntimeConfig(options);
    const store = resolveSharedStore(options);

    const now = typeof options.now === 'function' ? options.now : store._now;
    const getBleBusy = typeof options.getBleBusy === 'function' ? options.getBleBusy : null;
    const route = options.route || null;
    const fetchFn = typeof options.fetchImpl === 'function'
        ? options.fetchImpl
        : (typeof window !== 'undefined' && typeof window.fetch === 'function'
            ? window.fetch.bind(window)
            : (typeof fetch === 'function' ? fetch : null));
    let inFlightCount = 0;
    let snapshotTimer = null;
    let pendingTriggers = [];

    const currentBleBusy = () => (getBleBusy ? Boolean(getBleBusy()) : null);
    const getServerConnected = () => Boolean(transport && transport._server && transport._server.connected);

    const postSnapshot = (targetUrl, snapshot) => {
        if (!targetUrl || !fetchFn) {
            return Promise.resolve({ok: false, error: 'collector unavailable'});
        }
        return fetchFn(targetUrl, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json'
            },
            body: JSON.stringify(snapshot)
        }).then(
            res => ({ok: Boolean(res && res.ok), status: res ? res.status : null}),
            err => ({ok: false, error: formatError(err)})
        );
    };

    const sendSnapshotNow = (url, trigger = 'manual') => {
        const targetUrl = url || config.collectorUrl;
        const snapshot = store.buildSnapshot({
            trigger,
            triggers: [trigger],
            meta: {
                serverConnected: getServerConnected(),
                inFlightCount
            }
        });
        store.setLastSnapshot(snapshot);
        if (!targetUrl) {
            return Promise.resolve({ok: false, error: 'collectorUrl is not set'});
        }
        return postSnapshot(targetUrl, snapshot);
    };

    if (options.exposeGlobal !== false) {
        exposeGlobalApi(store, config, sendSnapshotNow);
    }

    const triggerDisconnectSnapshot = trigger => {
        if (pendingTriggers.indexOf(trigger) === -1) {
            pendingTriggers.push(trigger);
        }
        const immediate = store.buildSnapshot({
            trigger: pendingTriggers[0],
            triggers: pendingTriggers,
            meta: {
                serverConnected: getServerConnected(),
                inFlightCount
            }
        });
        store.setLastSnapshot(immediate);

        if (!config.collectorUrl && config.autoDownload !== true) {
            return;
        }
        if (snapshotTimer !== null) {
            return;
        }
        const delayMs = config.snapshotDelayMs;
        snapshotTimer = setTimeout(() => {
            snapshotTimer = null;
            const triggers = pendingTriggers.slice();
            pendingTriggers = [];
            const snap = store.buildSnapshot({
                trigger: triggers[0] || trigger,
                triggers,
                meta: {
                    serverConnected: getServerConnected(),
                    inFlightCount
                }
            });
            store.setLastSnapshot(snap);
            if (config.collectorUrl) {
                postSnapshot(config.collectorUrl, snap).catch(() => null);
            }
            if (config.autoDownload === true) {
                store.exportTrace({download: true});
            }
        }, delayMs);
    };

    const attachDeviceDisconnectListener = () => {
        const device = transport && transport._device;
        if (device && typeof device.addEventListener === 'function' && !attachedDevices.has(device)) {
            attachedDevices.add(device);
            device.addEventListener('gattserverdisconnected', () => {
                store.record({
                    route,
                    op: 'gattDisconnected',
                    ch: null,
                    rttMs: null,
                    payloadHex: null,
                    payloadLen: null,
                    bleBusyAtStart: currentBleBusy(),
                    inFlightCount,
                    error: 'gattserverdisconnected',
                    meta: {
                        serverConnected: getServerConnected(),
                        visibilityState: getVisibilityState()
                    }
                });
                triggerDisconnectSnapshot('gattDisconnected');
            });
        }
    };

    if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
        if (activeVisibilityListener && activeVisibilityDoc &&
            typeof activeVisibilityDoc.removeEventListener === 'function') {
            activeVisibilityDoc.removeEventListener('visibilitychange', activeVisibilityListener);
        }
        activeVisibilityListener = () => {
            store.record({
                route,
                op: 'visibility',
                ch: null,
                rttMs: null,
                payloadHex: null,
                payloadLen: null,
                bleBusyAtStart: currentBleBusy(),
                inFlightCount,
                error: null,
                meta: {
                    state: getVisibilityState()
                }
            });
        };
        activeVisibilityDoc = document;
        document.addEventListener('visibilitychange', activeVisibilityListener);
    }

    attachDeviceDisconnectListener();

    return {
        connectPeripheral (id) {
            attachDeviceDisconnectListener();
            const startTs = now();
            const entry = store.record({
                ts: startTs,
                route,
                op: 'connect',
                ch: null,
                rttMs: null,
                payloadHex: null,
                payloadLen: null,
                bleBusyAtStart: currentBleBusy(),
                inFlightCount,
                error: null
            });
            let result;
            try {
                result = transport.connectPeripheral(id);
            } catch (err) {
                entry.rttMs = round2(now() - startTs);
                entry.error = formatError(err);
                throw err;
            }
            if (result && typeof result.then === 'function') {
                return result.then(
                    value => {
                        entry.rttMs = round2(now() - startTs);
                        attachDeviceDisconnectListener();
                        return value;
                    },
                    err => {
                        entry.rttMs = round2(now() - startTs);
                        entry.error = formatError(err);
                        throw err;
                    }
                );
            }
            entry.rttMs = round2(now() - startTs);
            attachDeviceDisconnectListener();
            return result;
        },

        disconnect () {
            const startTs = now();
            const entry = store.record({
                ts: startTs,
                route,
                op: 'disconnect',
                ch: null,
                rttMs: null,
                payloadHex: null,
                payloadLen: null,
                bleBusyAtStart: currentBleBusy(),
                inFlightCount,
                error: null
            });
            try {
                const result = transport.disconnect();
                entry.rttMs = round2(now() - startTs);
                return result;
            } catch (err) {
                entry.rttMs = round2(now() - startTs);
                entry.error = formatError(err);
                throw err;
            }
        },

        isConnected () {
            return transport.isConnected();
        },

        read (serviceId, characteristicId, optStartNotifications, onCharacteristicChanged) {
            const startTs = now();
            const bleBusyAtStart = currentBleBusy();
            inFlightCount += 1;
            const entry = store.record({
                ts: startTs,
                route,
                op: 'read',
                ch: resolveCharacteristicName(characteristicId),
                rttMs: null,
                payloadHex: null,
                payloadLen: null,
                bleBusyAtStart,
                inFlightCount,
                error: null
            });

            let settled = false;
            const finishSuccess = result => {
                if (!settled) {
                    settled = true;
                    inFlightCount = Math.max(0, inFlightCount - 1);
                    entry.rttMs = round2(now() - startTs);
                    if (result && result.message !== undefined) {
                        const parsed = payloadToHexAndLen(result.message, 'base64');
                        entry.payloadHex = parsed.hex;
                        entry.payloadLen = parsed.len;
                    }
                }
                return result;
            };
            const finishError = err => {
                if (!settled) {
                    settled = true;
                    inFlightCount = Math.max(0, inFlightCount - 1);
                    entry.rttMs = round2(now() - startTs);
                    entry.error = formatError(err);
                }
                throw err;
            };

            let resultPromise;
            try {
                resultPromise = transport.read(
                    serviceId,
                    characteristicId,
                    optStartNotifications,
                    onCharacteristicChanged
                );
            } catch (syncErr) {
                finishError(syncErr);
            }
            return Promise.resolve(resultPromise).then(finishSuccess, finishError);
        },

        write (serviceId, characteristicId, message, encoding, withResponse) {
            const startTs = now();
            const bleBusyAtStart = currentBleBusy();
            const parsed = payloadToHexAndLen(message, encoding);
            inFlightCount += 1;
            const entry = store.record({
                ts: startTs,
                route,
                op: 'write',
                ch: resolveCharacteristicName(characteristicId),
                rttMs: null,
                payloadHex: parsed.hex,
                payloadLen: parsed.len,
                bleBusyAtStart,
                inFlightCount,
                error: null
            });

            let settled = false;
            const finishSuccess = result => {
                if (!settled) {
                    settled = true;
                    inFlightCount = Math.max(0, inFlightCount - 1);
                    entry.rttMs = round2(now() - startTs);
                }
                return result;
            };
            const finishError = err => {
                if (!settled) {
                    settled = true;
                    inFlightCount = Math.max(0, inFlightCount - 1);
                    entry.rttMs = round2(now() - startTs);
                    entry.error = formatError(err);
                }
                throw err;
            };

            let resultPromise;
            try {
                resultPromise = transport.write(
                    serviceId,
                    characteristicId,
                    message,
                    encoding,
                    withResponse
                );
            } catch (syncErr) {
                finishError(syncErr);
            }
            return Promise.resolve(resultPromise).then(finishSuccess, finishError);
        },

        startNotifications (serviceId, characteristicId, onCharacteristicChanged) {
            const startTs = now();
            const chName = resolveCharacteristicName(characteristicId);
            const startEntry = store.record({
                ts: startTs,
                route,
                op: 'startNotifications',
                ch: chName,
                rttMs: null,
                payloadHex: null,
                payloadLen: null,
                bleBusyAtStart: currentBleBusy(),
                inFlightCount,
                error: null
            });

            const wrappedCallback = typeof onCharacteristicChanged === 'function'
                ? msg => {
                    const parsed = payloadToHexAndLen(msg, 'base64');
                    const notifyEntry = store.record({
                        route,
                        op: 'notify',
                        ch: chName,
                        rttMs: null,
                        payloadHex: parsed.hex,
                        payloadLen: parsed.len,
                        bleBusyAtStart: currentBleBusy(),
                        inFlightCount,
                        error: null
                    });
                    try {
                        return onCharacteristicChanged(msg);
                    } catch (err) {
                        notifyEntry.error = formatError(err);
                        throw err;
                    }
                }
                : onCharacteristicChanged;

            let result;
            try {
                result = transport.startNotifications(serviceId, characteristicId, wrappedCallback);
            } catch (err) {
                startEntry.rttMs = round2(now() - startTs);
                startEntry.error = formatError(err);
                throw err;
            }
            if (result && typeof result.then === 'function') {
                return result.then(
                    value => {
                        startEntry.rttMs = round2(now() - startTs);
                        return value;
                    },
                    err => {
                        startEntry.rttMs = round2(now() - startTs);
                        startEntry.error = formatError(err);
                        throw err;
                    }
                );
            }
            startEntry.rttMs = round2(now() - startTs);
            return result;
        },

        handleDisconnectError (error) {
            store.record({
                route,
                op: 'disconnectError',
                ch: null,
                rttMs: null,
                payloadHex: null,
                payloadLen: null,
                bleBusyAtStart: currentBleBusy(),
                inFlightCount,
                error: formatError(error),
                meta: {
                    serverConnected: getServerConnected(),
                    visibilityState: getVisibilityState()
                }
            });
            triggerDisconnectSnapshot('disconnectError');
            return transport.handleDisconnectError(error);
        }
    };
};

/**
 * Wrap the transport only when debug telemetry is enabled; otherwise return it unchanged.
 * @param {object} transport - underlying transport instance.
 * @param {object} [options] - wrapper options passed to wrapTransport.
 * @returns {object} original transport or wrapped transport.
 */
export const wrapTransportIfDebug = (transport, options = {}) => {
    if (!isDebugEnabled()) {
        return transport;
    }
    return wrapTransport(transport, options);
};
