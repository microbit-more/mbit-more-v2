/**
 * @jest-environment jsdom
 */

jest.mock('../../util/log', () => ({
    log: jest.fn(),
    debug: jest.fn(),
    warn: jest.fn(),
    error: jest.fn()
}), {virtual: true});

if (typeof global.TransformStream === 'undefined') {
    const {ReadableStream, WritableStream, TransformStream} = require('stream/web');
    global.ReadableStream = ReadableStream;
    global.WritableStream = WritableStream;
    global.TransformStream = TransformStream;
}

const WebSerial = require('./serial-web');
const {ChValueTransformer} = WebSerial;

const STATE_UUID = '0b500101-607f-4151-9091-7d008d6ffc5c';
const MOTION_UUID = '0b500102-607f-4151-9091-7d008d6ffc5c';
const COMMAND_UUID = '0b500100-607f-4151-9091-7d008d6ffc5c';
const ACTION_EVENT_UUID = '0b500111-607f-4151-9091-7d008d6ffc5c';

const encodeSerialFrame = (type, ch, payload) => {
    const body = Array.from(payload || []);
    const header = [0xFF, type, (ch >> 8) & 0xFF, ch & 0xFF, body.length];
    const withoutChecksum = header.concat(body);
    const checksum = withoutChecksum.reduce((acc, cur) => acc + cur, 0) % 0xFF;
    return new Uint8Array(withoutChecksum.concat([checksum]));
};

const runTransformerChunks = async chunks => {
    const transformer = new ChValueTransformer();
    const ts = new TransformStream(transformer);
    const writer = ts.writable.getWriter();
    const reader = ts.readable.getReader();

    const outputs = [];
    const readAll = (async () => {
        for (;;) {
            const {value, done} = await reader.read();
            if (done) break;
            outputs.push(value);
        }
    })();

    for (let i = 0; i < chunks.length; i++) {
        await writer.write(chunks[i]);
    }
    await writer.close();
    await readAll;
    return outputs;
};

describe('ChValueTransformer (TransformStream harness)', () => {
    test('decodes single valid STATE, MOTION, NOTIFY, and WRITE_RESPONSE frames', async () => {
        const statePayload = new Uint8Array([1, 2, 3, 4, 128, 150, 10]);
        const motionPayload = new Uint8Array(18).fill(0x22);
        const notifyPayload = new Uint8Array(20).fill(0x12);
        const writeRespPayload = new Uint8Array([1]);

        const frames = await runTransformerChunks([
            encodeSerialFrame(0x01, 0x0101, statePayload),
            encodeSerialFrame(0x01, 0x0102, motionPayload),
            encodeSerialFrame(0x21, 0x0111, notifyPayload),
            encodeSerialFrame(0x11, 0x0100, writeRespPayload)
        ]);

        expect(frames).toHaveLength(4);
        expect(frames[0].ch).toBe(0x0101);
        expect(frames[0].data.type).toBe(0x01);
        expect(Array.from(frames[0].data.value)).toEqual(Array.from(statePayload));
        expect(frames[1].ch).toBe(0x0102);
        expect(frames[1].data.value).toHaveLength(18);
        expect(frames[2].ch).toBe(0x0111);
        expect(frames[2].data.type).toBe(0x21);
        expect(frames[3].ch).toBe(0x0100);
        expect(frames[3].data.type).toBe(0x11);
    });

    test('reassembles frames fragmented into 1-byte chunks', async () => {
        const payload = new Uint8Array([0x10, 0x20, 0x30, 0x40, 50, 148, 0]);
        const frame = encodeSerialFrame(0x01, 0x0101, payload);
        const byteChunks = Array.from(frame, b => new Uint8Array([b]));

        const outputs = await runTransformerChunks(byteChunks);

        expect(outputs).toHaveLength(1);
        expect(outputs[0].ch).toBe(0x0101);
        expect(Array.from(outputs[0].data.value)).toEqual(Array.from(payload));
    });

    test('decodes multiple concatenated frames delivered inside a single chunk', async () => {
        const f1 = encodeSerialFrame(0x01, 0x0101, new Uint8Array([1, 0, 0, 0, 40, 148, 0]));
        const f2 = encodeSerialFrame(0x01, 0x0102, new Uint8Array(18).fill(7));
        const f3 = encodeSerialFrame(0x21, 0x0111, new Uint8Array(20).fill(0x12));
        const combined = new Uint8Array(f1.length + f2.length + f3.length);
        combined.set(f1, 0);
        combined.set(f2, f1.length);
        combined.set(f3, f1.length + f2.length);

        const outputs = await runTransformerChunks([combined]);

        expect(outputs).toHaveLength(3);
        expect(outputs.map(o => o.ch)).toEqual([0x0101, 0x0102, 0x0111]);
    });

    test('recovers synchronization after leading noise, false SFD (0xFF), invalid type/channel, or oversized length', async () => {
        const valid = encodeSerialFrame(0x01, 0x0101, new Uint8Array([0, 0, 0, 0, 99, 150, 5]));
        // False SFD followed immediately by valid frame, plus invalid type (0x99), invalid ch (0x9999), len > 20
        const corruptedStream = new Uint8Array([
            0x12, 0x34, // leading noise
            0xFF, 0x99, 0x01, 0x01, 0x01, // false SFD with invalid type
            0xFF, 0x01, 0x99, 0x99, 0x01, // false SFD with invalid channel
            0xFF, 0x01, 0x01, 0x01, 99, // false SFD with valueLength > 20
            0xFF, // isolated false SFD immediately before valid SFD
            ...valid
        ]);

        const outputs = await runTransformerChunks([corruptedStream]);

        expect(outputs).toHaveLength(1);
        expect(outputs[0].ch).toBe(0x0101);
        expect(outputs[0].data.value[4]).toBe(99);
    });

    test('discards frame with bad checksum and decodes subsequent valid frame', async () => {
        const bad = encodeSerialFrame(0x01, 0x0101, new Uint8Array([1, 2, 3, 4, 5, 6, 7]));
        bad[bad.length - 1] ^= 0x01; // corrupt checksum
        const good = encodeSerialFrame(0x01, 0x0102, new Uint8Array(18).fill(0x55));

        const combined = new Uint8Array(bad.length + good.length);
        combined.set(bad, 0);
        combined.set(good, bad.length);

        const outputs = await runTransformerChunks([combined]);

        expect(outputs).toHaveLength(1);
        expect(outputs[0].ch).toBe(0x0102);
        expect(outputs[0].data.value[0]).toBe(0x55);
    });

    test('flushes cleanly when stream closes with incomplete trailing bytes', async () => {
        const incomplete = new Uint8Array([0xFF, 0x01, 0x01, 0x01, 0x07, 0x01]);
        const outputs = await runTransformerChunks([incomplete]);
        expect(outputs).toEqual([]);
    });
});

describe('WebSerial lifecycle and transport hardening', () => {
    const makeRuntime = () => {
        class MockRuntime {
            constructor () {
                this.connectPeripheral = jest.fn();
                this.emit = jest.fn();
            }
        }
        MockRuntime.PERIPHERAL_CONNECTED = 'PERIPHERAL_CONNECTED';
        MockRuntime.PERIPHERAL_DISCONNECTED = 'PERIPHERAL_DISCONNECTED';
        MockRuntime.PERIPHERAL_CONNECTION_LOST_ERROR = 'PERIPHERAL_CONNECTION_LOST_ERROR';
        MockRuntime.PERIPHERAL_REQUEST_ERROR = 'PERIPHERAL_REQUEST_ERROR';
        const rt = new MockRuntime();
        rt.constructor = MockRuntime;
        return rt;
    };

    const createMockPort = ({onWrite} = {}) => {
        let controller;
        const readable = new ReadableStream({
            start (ctrl) {
                controller = ctrl;
            }
        });
        const writable = new WritableStream({
            write (chunk) {
                if (onWrite) {
                    return onWrite(chunk);
                }
                return undefined;
            }
        });
        const listeners = {};
        return {
            readable,
            writable,
            open: jest.fn(() => Promise.resolve()),
            close: jest.fn(() => Promise.resolve()),
            addEventListener: jest.fn((evt, cb) => {
                listeners[evt] = cb;
            }),
            removeEventListener: jest.fn((evt, cb) => {
                if (listeners[evt] === cb) {
                    delete listeners[evt];
                }
            }),
            pushIncoming (bytes) {
                controller.enqueue(bytes);
            },
            closeIncoming () {
                controller.close();
            },
            triggerDisconnect () {
                if (listeners.disconnect) {
                    listeners.disconnect(new Event('disconnect'));
                }
            }
        };
    };

    let mockPort;

    beforeEach(() => {
        mockPort = createMockPort();
        Object.defineProperty(navigator, 'serial', {
            configurable: true,
            value: {
                requestPort: jest.fn(() => Promise.resolve(mockPort))
            }
        });
    });

    const createConnectedSerial = async ({port = mockPort, onConnect = jest.fn(), onReset = jest.fn()} = {}) => {
        navigator.serial.requestPort.mockResolvedValue(port);
        const runtime = makeRuntime();
        const serial = new WebSerial(runtime, 'microbitMore', {filters: []}, onConnect, onReset);
        serial.sendDataInterval = 1;
        serial.receivingInterval = 1;
        // Wait for requestPort microtask
        await Promise.resolve();
        await Promise.resolve();
        await serial.connectPeripheral(null);
        return {serial, runtime, onConnect, onReset};
    };

    test('read() safely returns null before STATE/MOTION frames arrive and returns Base64 once received', async () => {
        const {serial} = await createConnectedSerial();

        await expect(serial.read(null, STATE_UUID)).resolves.toBeNull();
        // Also guard when chValues[ch] exists but READ slot is null
        serial.chValues[0x0101] = {0x01: null};
        await expect(serial.read(null, STATE_UUID)).resolves.toBeNull();

        const stateBytes = new Uint8Array([0, 0, 0, 0, 88, 153, 12]);
        mockPort.pushIncoming(encodeSerialFrame(0x01, 0x0101, stateBytes));
        mockPort.pushIncoming(encodeSerialFrame(0x01, 0x0102, new Uint8Array(18).fill(3)));
        await new Promise(r => setTimeout(r, 30));

        const stateRes = await serial.read(null, STATE_UUID);
        const motionRes = await serial.read(null, MOTION_UUID);
        expect(stateRes).toEqual({message: btoa(String.fromCharCode(...stateBytes))});
        expect(motionRes.message).toBe(btoa(String.fromCharCode(...new Uint8Array(18).fill(3))));

        await serial.disconnect();
    });

    test('notify listener exception does not halt receiving loop', async () => {
        const {serial} = await createConnectedSerial();
        const received = [];
        await serial.startNotifications(null, ACTION_EVENT_UUID, msg => {
            if (received.length === 0) {
                received.push('threw');
                throw new Error('listener boom');
            }
            received.push(msg);
        });

        const notify1 = new Uint8Array(20).fill(0x12);
        const notify2 = new Uint8Array(20).fill(0x12);
        notify2[0] = 0x02;
        mockPort.pushIncoming(encodeSerialFrame(0x21, 0x0111, notify1));
        await new Promise(r => setTimeout(r, 25));
        mockPort.pushIncoming(encodeSerialFrame(0x21, 0x0111, notify2));
        await new Promise(r => setTimeout(r, 25));

        expect(received).toHaveLength(2);
        expect(received[0]).toBe('threw');
        expect(received[1]).toBe(btoa(String.fromCharCode(...notify2)));

        await serial.disconnect();
    });

    test('sendData() serializes concurrent writes and rejects when disconnected', async () => {
        let inFlight = 0;
        let maxInFlight = 0;
        const written = [];
        const slowPort = createMockPort({
            onWrite: async chunk => {
                inFlight += 1;
                maxInFlight = Math.max(maxInFlight, inFlight);
                await new Promise(r => setTimeout(r, 5));
                written.push(chunk[5]);
                inFlight -= 1;
            }
        });
        const {serial} = await createConnectedSerial({port: slowPort});

        await Promise.all([
            serial.write(null, COMMAND_UUID, btoa(String.fromCharCode(0x21, 1)), 'base64', false),
            serial.write(null, COMMAND_UUID, btoa(String.fromCharCode(0x22, 2)), 'base64', false),
            serial.write(null, COMMAND_UUID, btoa(String.fromCharCode(0x23, 3)), 'base64', false)
        ]);

        expect(maxInFlight).toBe(1);
        expect(written).toEqual([0x21, 0x22, 0x23]);

        await serial.disconnect();
        await expect(serial.sendData(new Uint8Array([1, 2]))).rejects.toThrow('port is not opened');
        await expect(serial.readCh(0x0100)).rejects.toThrow('port is not opened');
        await expect(serial.writeCh(0x0100, new Uint8Array([1]), false)).rejects.toThrow('port is not opened');
    });

    test('transitions cleanly to disconnected when readable stream reaches EOF (done: true)', async () => {
        const onReset = jest.fn();
        const {serial, runtime} = await createConnectedSerial({onReset});

        mockPort.closeIncoming();
        await new Promise(r => setTimeout(r, 30));

        expect(serial.state).toBe('close');
        expect(serial.isConnected()).toBe(false);
        expect(serial.port).toBeNull();
        expect(onReset).toHaveBeenCalledTimes(1);
        expect(runtime.emit).toHaveBeenCalledWith(runtime.constructor.PERIPHERAL_CONNECTION_LOST_ERROR, {
            message: 'Scratch lost connection to',
            extensionId: 'microbitMore'
        });
    });

    test('survives physical unplug errors during disconnect() and supports clean reconnection', async () => {
        const onReset = jest.fn();
        const unplugPort = createMockPort();
        const {serial, runtime} = await createConnectedSerial({port: unplugPort, onReset});

        // Simulate physical USB unplug where stream/port close operations reject with NetworkError
        const netErr = new Error('The device has been lost.');
        netErr.name = 'NetworkError';
        jest.spyOn(serial.reader, 'cancel').mockRejectedValue(netErr);
        jest.spyOn(serial.writer, 'close').mockRejectedValue(netErr);
        unplugPort.close.mockRejectedValue(netErr);

        unplugPort.triggerDisconnect();
        await new Promise(r => setTimeout(r, 150));

        expect(serial.state).toBe('close');
        expect(serial.port).toBeNull();
        expect(serial.reader).toBeNull();
        expect(serial.writer).toBeNull();
        expect(serial.chValues).toEqual({});
        expect(onReset).toHaveBeenCalledTimes(1);
        expect(runtime.emit).toHaveBeenCalledWith(runtime.constructor.PERIPHERAL_DISCONNECTED);
        expect(runtime.emit).toHaveBeenCalledWith(runtime.constructor.PERIPHERAL_CONNECTION_LOST_ERROR, {
            message: 'Scratch lost connection to',
            extensionId: 'microbitMore'
        });

        // Reconnect with a fresh port
        const freshPort = createMockPort();
        serial.port = freshPort;
        await serial.connectPeripheral(null);
        expect(serial.isConnected()).toBe(true);
        await serial.disconnect();
    });
});
