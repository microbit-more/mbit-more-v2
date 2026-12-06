import {GattQueue, GattPriority} from './gatt-queue';

const flushMicrotasks = () => new Promise(resolve => {
    setTimeout(resolve, 0);
});

describe('GattQueue', () => {
    test('executes tasks strictly one at a time (maxInFlight === 1)', async () => {
        const queue = new GattQueue();
        let inFlight = 0;
        let maxInFlight = 0;
        const order = [];
        const resolvers = [];

        const makeTask = name => () => new Promise(resolve => {
            inFlight += 1;
            maxInFlight = Math.max(maxInFlight, inFlight);
            order.push(`start:${name}`);
            resolvers.push(() => {
                inFlight -= 1;
                order.push(`end:${name}`);
                resolve(name);
            });
        });

        const p1 = queue.enqueue(makeTask('A'));
        const p2 = queue.enqueue(makeTask('B'));
        const p3 = queue.enqueue(makeTask('C'));

        expect(queue.isBusy()).toBe(true);
        expect(queue.pendingCount).toBe(2);

        await flushMicrotasks();
        expect(order).toEqual(['start:A']);
        expect(maxInFlight).toBe(1);

        resolvers[0]();
        expect(await p1).toBe('A');
        await flushMicrotasks();
        expect(order).toEqual(['start:A', 'end:A', 'start:B']);

        resolvers[1]();
        expect(await p2).toBe('B');
        await flushMicrotasks();
        expect(order).toEqual(['start:A', 'end:A', 'start:B', 'end:B', 'start:C']);

        resolvers[2]();
        expect(await p3).toBe('C');
        expect(maxInFlight).toBe(1);
        expect(queue.isBusy()).toBe(false);
    });

    test('prioritizes HIGH tasks ahead of LOW tasks and preserves FIFO within priority', async () => {
        const queue = new GattQueue();
        const order = [];
        let releaseFirst;

        const first = queue.enqueue(() => new Promise(resolve => {
            order.push('first');
            releaseFirst = resolve;
        }), {priority: GattPriority.LOW});

        await flushMicrotasks();
        const low1 = queue.enqueue(() => {
            order.push('low1');
            return 'low1';
        }, {priority: GattPriority.LOW});
        const high1 = queue.enqueue(() => {
            order.push('high1');
            return 'high1';
        }, {priority: GattPriority.HIGH});
        const low2 = queue.enqueue(() => {
            order.push('low2');
            return 'low2';
        }, {priority: GattPriority.LOW});
        const high2 = queue.enqueue(() => {
            order.push('high2');
            return 'high2';
        }, {priority: GattPriority.HIGH});

        releaseFirst();
        await Promise.all([first, low1, high1, low2, high2]);

        expect(order).toEqual(['first', 'high1', 'high2', 'low1', 'low2']);
    });

    test('propagates rejections and continues draining subsequent tasks', async () => {
        const queue = new GattQueue();
        const failing = queue.enqueue(() => Promise.reject(new Error('boom')));
        const following = queue.enqueue(() => Promise.resolve('ok'));

        await expect(failing).rejects.toThrow('boom');
        await expect(following).resolves.toBe('ok');
        expect(queue.isBusy()).toBe(false);
    });

    test('clear() resolves active and pending waiters with onCancel and ignores late settlements', async () => {
        const queue = new GattQueue();
        let resolveStuck;
        let rejectNext;
        let lateCompleted = false;

        const p1 = queue.enqueue(
            () => new Promise(resolve => {
                resolveStuck = () => {
                    lateCompleted = true;
                    resolve('late');
                };
            }),
            {onCancel: 'cancelled-1'}
        );
        const p2 = queue.enqueue(
            () => new Promise((_resolve, reject) => {
                rejectNext = reject;
            }),
            {priority: GattPriority.LOW, onCancel: 'cancelled-2'}
        );

        await flushMicrotasks();
        const prevEpoch = queue.epoch;
        queue.clear();

        expect(queue.epoch).toBe(prevEpoch + 1);
        expect(queue.isBusy()).toBe(false);
        expect(queue.pendingCount).toBe(0);
        await expect(p1).resolves.toBe('cancelled-1');
        await expect(p2).resolves.toBe('cancelled-2');

        // Late resolution of old active task must be ignored without corrupting new epoch
        resolveStuck();
        expect(lateCompleted).toBe(true);
        expect(rejectNext).toBeUndefined();

        // Queue remains usable after clear()
        const p3 = queue.enqueue(() => Promise.resolve('fresh'));
        await expect(p3).resolves.toBe('fresh');
    });

    test('ignores late rejection from cleared active task without unhandled rejection', async () => {
        const queue = new GattQueue();
        let rejectStuck;
        const p1 = queue.enqueue(
            () => new Promise((_resolve, reject) => {
                rejectStuck = reject;
            }),
            {onCancel: null}
        );

        await flushMicrotasks();
        queue.clear();
        await expect(p1).resolves.toBeNull();

        rejectStuck(new Error('late failure'));
        await flushMicrotasks();
        expect(queue.isBusy()).toBe(false);
    });

    test('resolves immediately with onCancel when maxQueueSize is reached', async () => {
        const queue = new GattQueue({maxQueueSize: 2});
        let release;
        const active = queue.enqueue(() => new Promise(resolve => {
            release = resolve;
        }));
        await flushMicrotasks();

        const q1 = queue.enqueue(() => 'q1', {onCancel: 'c'});
        const q2 = queue.enqueue(() => 'q2', {onCancel: 'c'});
        const overflow = queue.enqueue(() => 'overflow', {onCancel: 'dropped'});

        await expect(overflow).resolves.toBe('dropped');
        expect(queue.pendingCount).toBe(2);

        release('active');
        await expect(active).resolves.toBe('active');
        await expect(q1).resolves.toBe('q1');
        await expect(q2).resolves.toBe('q2');
    });
});
