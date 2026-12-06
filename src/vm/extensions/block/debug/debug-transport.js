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

const round2 = value => Math.round(value * 100) / 100;

const defaultNow = () => {
    if (typeof performance !== 'undefined' && typeof performance.now === 'function') {
        return performance.now();
    }
    return Date.now();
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
    if (window.location && window.location.search) {
        try {
            const params = new URLSearchParams(window.location.search);
            const value = params.get('mbitMoreDebug');
            return value === '1' || value === 'true';
        } catch (err) {
            return false;
        }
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
            error: data.error === undefined ? null : data.error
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
     * Clear all stored trace entries and counters.
     */
    clear () {
        this._entries = [];
        this._droppedEntries = 0;
        this._seq = 0;
        this._maxInFlight = 0;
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

const exposeGlobalApi = store => {
    if (typeof window === 'undefined') {
        return;
    }
    window.__MBIT_MORE_DEBUG__ = {
        enabled: true,
        version: 1,
        _store: store,
        getSummary: () => store.getSummary(),
        getEntries: filter => store.getEntries(filter),
        exportTrace: exportOptions => store.exportTrace(exportOptions),
        clear: () => store.clear()
    };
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
 * @returns {object} wrapped transport delegating all 7 BLE/Serial methods.
 */
export const wrapTransport = (transport, options = {}) => {
    if (!transport) {
        return transport;
    }
    const store = resolveSharedStore(options);
    if (options.exposeGlobal !== false) {
        exposeGlobalApi(store);
    }

    const now = typeof options.now === 'function' ? options.now : store._now;
    const getBleBusy = typeof options.getBleBusy === 'function' ? options.getBleBusy : null;
    const route = options.route || null;
    let inFlightCount = 0;

    const currentBleBusy = () => (getBleBusy ? Boolean(getBleBusy()) : null);

    return {
        connectPeripheral (id) {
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
                error: formatError(error)
            });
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
