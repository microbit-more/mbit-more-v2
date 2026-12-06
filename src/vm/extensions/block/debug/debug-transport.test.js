/**
 * @jest-environment jsdom
 */

import {
    DebugTraceStore,
    isDebugEnabled,
    payloadToHexAndLen,
    resolveCharacteristicName,
    wrapTransport,
    wrapTransportIfDebug
} from './debug-transport';
import {MicrobitMore} from '../microbit-more';

const STATE_UUID = '0b500101-607f-4151-9091-7d008d6ffc5c';
const MOTION_UUID = '0b500102-607f-4151-9091-7d008d6ffc5c';
const COMMAND_UUID = '0b500100-607f-4151-9091-7d008d6ffc5c';
const ACTION_EVENT_UUID = '0b500111-607f-4151-9091-7d008d6ffc5c';
const SERVICE_UUID = '0b50f3e4-607f-4151-9091-7d008d6ffc5c';

const mockBLEInstance = {
    connectPeripheral: jest.fn(),
    disconnect: jest.fn(),
    isConnected: jest.fn(() => true),
    read: jest.fn(() => Promise.resolve(null)),
    write: jest.fn(() => Promise.resolve()),
    startNotifications: jest.fn(() => Promise.resolve()),
    handleDisconnectError: jest.fn()
};

jest.mock('../ble', () => jest.fn().mockImplementation(() => mockBLEInstance));
jest.mock('../serial-web', () => jest.fn().mockImplementation(() => mockBLEInstance));

const bytesToBase64 = bytes => btoa(String.fromCharCode(...bytes));

const createMockTransport = () => ({
    connectPeripheral: jest.fn(() => Promise.resolve()),
    disconnect: jest.fn(),
    isConnected: jest.fn(() => true),
    read: jest.fn(() => Promise.resolve(null)),
    write: jest.fn(() => Promise.resolve()),
    startNotifications: jest.fn(() => Promise.resolve()),
    handleDisconnectError: jest.fn()
});

describe('debug-transport telemetry wrapper', () => {
    beforeEach(() => {
        delete window.__MBIT_MORE_DEBUG__;
        window.history.pushState({}, '', '/');
        jest.clearAllMocks();
    });

    test('isDebugEnabled checks query parameter and window global', () => {
        expect(isDebugEnabled()).toBe(false);

        window.history.pushState({}, '', '/?mbitMoreDebug=1');
        expect(isDebugEnabled()).toBe(true);

        window.history.pushState({}, '', '/?mbitMoreDebug=true');
        expect(isDebugEnabled()).toBe(true);

        window.history.pushState({}, '', '/?mbitMoreDebug=0');
        expect(isDebugEnabled()).toBe(false);

        window.__MBIT_MORE_DEBUG__ = true;
        expect(isDebugEnabled()).toBe(true);

        window.__MBIT_MORE_DEBUG__ = {enabled: false};
        expect(isDebugEnabled()).toBe(false);
    });

    test('wrapTransportIfDebug returns original transport unchanged when disabled', () => {
        const raw = createMockTransport();
        expect(wrapTransportIfDebug(raw, {route: 'ble'})).toBe(raw);
    });

    test('resolveCharacteristicName and payloadToHexAndLen format inputs accurately', () => {
        expect(resolveCharacteristicName(STATE_UUID)).toBe('STATE');
        expect(resolveCharacteristicName(ACTION_EVENT_UUID.toUpperCase())).toBe('ACTION_EVENT');
        expect(resolveCharacteristicName('00001800-0000-1000-8000-00805f9b34fb'))
            .toBe('00001800-0000-1000-8000-00805f9b34fb');

        const b64 = bytesToBase64([0x01, 0x0a, 0xff]);
        expect(payloadToHexAndLen(b64, 'base64')).toEqual({hex: '010aff', len: 3});
        expect(payloadToHexAndLen(new Uint8Array([0x40, 0x02]))).toEqual({hex: '4002', len: 2});
        expect(payloadToHexAndLen(null)).toEqual({hex: null, len: null});
    });

    test('records read, write, startNotifications, notify, connect, disconnect, and disconnectError', async () => {
        let fakeNow = 100;
        let busy = true;
        const store = new DebugTraceStore({now: () => fakeNow, route: 'ble'});
        const raw = createMockTransport();

        let notifyCb = null;
        raw.read.mockImplementation(() => {
            fakeNow += 25.5;
            return Promise.resolve({message: bytesToBase64([0, 0, 0, 0, 128, 153, 10])});
        });
        raw.write.mockImplementation(() => {
            fakeNow += 12.25;
            return Promise.resolve();
        });
        raw.startNotifications.mockImplementation((svc, ch, cb) => {
            notifyCb = cb;
            fakeNow += 5;
            return Promise.resolve();
        });

        const wrapped = wrapTransport(raw, {
            route: 'ble',
            store,
            now: () => fakeNow,
            getBleBusy: () => busy,
            exposeGlobal: false
        });

        await wrapped.connectPeripheral('dev-1');
        expect(wrapped.isConnected()).toBe(true);

        busy = false;
        const readResult = await wrapped.read(SERVICE_UUID, STATE_UUID, false);
        expect(readResult).toEqual({message: bytesToBase64([0, 0, 0, 0, 128, 153, 10])});

        busy = true;
        await wrapped.write(SERVICE_UUID, COMMAND_UUID, bytesToBase64([0x40, 0x00]), 'base64', false);

        const received = [];
        await wrapped.startNotifications(SERVICE_UUID, ACTION_EVENT_UUID, msg => received.push(msg));
        const notifyB64 = bytesToBase64(new Array(20).fill(0x12));
        notifyCb(notifyB64);
        expect(received).toEqual([notifyB64]);

        wrapped.handleDisconnectError(new Error('link lost'));
        wrapped.disconnect();

        const entries = store.getEntries();
        expect(entries.map(e => e.op)).toEqual([
            'connect',
            'read',
            'write',
            'startNotifications',
            'notify',
            'disconnectError',
            'disconnect'
        ]);

        const readEntry = entries[1];
        expect(readEntry.ch).toBe('STATE');
        expect(readEntry.rttMs).toBe(25.5);
        expect(readEntry.payloadLen).toBe(7);
        expect(readEntry.payloadHex).toBe('0000000080990a');
        expect(readEntry.bleBusyAtStart).toBe(false);
        expect(readEntry.inFlightCount).toBe(1);
        expect(readEntry.contention).toBe(false);

        const writeEntry = entries[2];
        expect(writeEntry.ch).toBe('COMMAND');
        expect(writeEntry.rttMs).toBe(12.25);
        expect(writeEntry.payloadLen).toBe(2);
        expect(writeEntry.payloadHex).toBe('4000');
        expect(writeEntry.bleBusyAtStart).toBe(true);

        expect(entries[4].ch).toBe('ACTION_EVENT');
        expect(entries[4].payloadLen).toBe(20);
        expect(entries[5].error).toBe('Error: link lost');
    });

    test('detects concurrent GATT contention (S1 simulation)', async () => {
        const store = new DebugTraceStore({now: () => 10, route: 'ble'});
        const raw = createMockTransport();

        let resolveRead;
        raw.read.mockImplementation(() => new Promise(resolve => {
            resolveRead = resolve;
        }));
        raw.write.mockImplementation(() => Promise.resolve());

        const wrapped = wrapTransport(raw, {
            route: 'ble',
            store,
            exposeGlobal: false
        });

        const pendingRead = wrapped.read(SERVICE_UUID, MOTION_UUID, false);
        const pendingWrite = wrapped.write(SERVICE_UUID, COMMAND_UUID, bytesToBase64([0x40]), 'base64', false);

        await pendingWrite;
        resolveRead({message: bytesToBase64(new Array(18).fill(0))});
        await pendingRead;

        const contentionEntries = store.getEntries({contentionOnly: true});
        expect(contentionEntries).toHaveLength(1);
        expect(contentionEntries[0].op).toBe('write');
        expect(contentionEntries[0].inFlightCount).toBe(2);
        expect(contentionEntries[0].contention).toBe(true);

        const summary = store.getSummary();
        expect(summary.contentionCount).toBe(1);
        expect(summary.maxInFlight).toBe(2);
    });

    test('captures rejected reads (S2) and synchronous RangeError in notify callback (S3)', async () => {
        let fakeNow = 0;
        const store = new DebugTraceStore({now: () => fakeNow, route: 'ble'});
        const raw = createMockTransport();

        let notifyCb = null;
        raw.read.mockImplementation(() => {
            fakeNow += 1200;
            return Promise.reject(new Error('ATT Error 0x0e'));
        });
        raw.startNotifications.mockImplementation((svc, ch, cb) => {
            notifyCb = cb;
            return Promise.resolve();
        });

        const wrapped = wrapTransport(raw, {
            route: 'ble',
            store,
            now: () => fakeNow,
            exposeGlobal: false
        });

        await expect(wrapped.read(SERVICE_UUID, STATE_UUID, false)).rejects.toThrow('ATT Error 0x0e');

        await wrapped.startNotifications(SERVICE_UUID, ACTION_EVENT_UUID, msg => {
            const rawStr = atob(msg);
            const buf = new Uint8Array(Array.from(rawStr, c => c.charCodeAt(0)));
            const view = new DataView(buf.buffer);
            return view.getUint8(19);
        });

        const shortNotify = bytesToBase64([0x01, 0x01, 0x00, 0x01, 0x00]);
        expect(() => notifyCb(shortNotify)).toThrow(RangeError);

        const errors = store.getEntries({errorsOnly: true});
        expect(errors).toHaveLength(2);
        expect(errors[0].op).toBe('read');
        expect(errors[0].rttMs).toBe(1200);
        expect(errors[0].error).toContain('ATT Error 0x0e');
        expect(errors[1].op).toBe('notify');
        expect(errors[1].payloadLen).toBe(5);
        expect(errors[1].error).toMatch(/RangeError/);
    });

    test('enforces ring buffer capacity and computes summary percentiles + JSON export', () => {
        const store = new DebugTraceStore({maxEntries: 5, now: () => 50, route: 'ble'});
        const rtts = [10, 20, 30, 40, 50, 60, 200];
        for (let i = 0; i < rtts.length; i++) {
            store.record({
                op: 'read',
                ch: 'STATE',
                rttMs: rtts[i],
                inFlightCount: 1
            });
        }

        const summary = store.getSummary();
        expect(summary.totalEntries).toBe(5);
        expect(summary.droppedEntries).toBe(2);
        // Retained RTTs: [30, 40, 50, 60, 200]
        expect(summary.rttByOp.read).toEqual({
            count: 5,
            avgMs: 76,
            p50Ms: 50,
            p95Ms: 200,
            maxMs: 200
        });
        expect(summary.rttByCh.STATE).toEqual(summary.rttByOp.read);

        const json = store.exportTrace();
        const parsed = JSON.parse(json);
        expect(parsed.summary.totalEntries).toBe(5);
        expect(parsed.entries).toHaveLength(5);
        expect(parsed.entries[0].seq).toBe(3);

        store.clear();
        expect(store.getSummary().totalEntries).toBe(0);
        expect(store.getSummary().droppedEntries).toBe(0);
    });

    test('MicrobitMore integrates wrapper into scanBLE when __MBIT_MORE_DEBUG__ is true', async () => {
        window.__MBIT_MORE_DEBUG__ = true;
        mockBLEInstance.read.mockResolvedValueOnce({
            message: bytesToBase64([2, 2, 0, ...new Array(17).fill(0)])
        });

        const runtime = {
            registerPeripheralExtension: jest.fn(),
            on: jest.fn(),
            emit: jest.fn()
        };
        const mbit = new MicrobitMore(runtime, 'microbitMore');
        mbit.scanBLE();

        await mbit._ble.read(SERVICE_UUID, COMMAND_UUID, false);

        expect(window.__MBIT_MORE_DEBUG__).toBeDefined();
        expect(typeof window.__MBIT_MORE_DEBUG__.getSummary).toBe('function');
        const summary = window.__MBIT_MORE_DEBUG__.getSummary();
        expect(summary.route).toBe('ble');
        expect(summary.countsByOp.read).toBe(1);
        expect(summary.countsByCh.COMMAND).toBe(1);
    });
});
