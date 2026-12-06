/**
 * Priority levels for serialized GATT/transport operations.
 * @readonly
 * @enum {number}
 */
export const GattPriority = {
    HIGH: 0,
    LOW: 1
};

/**
 * Serialized, priority-aware async queue ensuring at most one in-flight
 * transport operation at a time and epoch-safe cancellation on disconnect.
 */
export class GattQueue {
    /**
     * @param {object} [options] - queue options.
     * @param {number} [options.maxQueueSize=64] - maximum pending task count.
     */
    constructor ({maxQueueSize = 64} = {}) {
        this._highQueue = [];
        this._lowQueue = [];
        this._active = false;
        this._activeCancel = null;
        this._epoch = 0;
        this._maxQueueSize = maxQueueSize;
    }

    /**
     * Current generation epoch incremented on every clear().
     * @returns {number}
     */
    get epoch () {
        return this._epoch;
    }

    /**
     * Number of queued tasks waiting to start.
     * @returns {number}
     */
    get pendingCount () {
        return this._highQueue.length + this._lowQueue.length;
    }

    /**
     * Whether an operation is currently active or waiting in queue.
     * @returns {boolean}
     */
    isBusy () {
        return this._active || this._highQueue.length > 0 || this._lowQueue.length > 0;
    }

    /**
     * Enqueue an async operation for exclusive execution.
     * @param {function(): Promise<*>} taskFn - async task factory.
     * @param {object} [options] - enqueue options.
     * @param {number} [options.priority=GattPriority.HIGH] - priority level.
     * @param {*} [options.onCancel] - value resolved if cancelled via clear() or overflow.
     * @returns {Promise<*>}
     */
    enqueue (taskFn, options = {}) {
        const priority = options.priority === undefined ? GattPriority.HIGH : options.priority;
        const onCancel = options.onCancel;
        if (this.pendingCount >= this._maxQueueSize) {
            return Promise.resolve(onCancel);
        }
        return new Promise((resolve, reject) => {
            const item = {
                taskFn,
                resolve,
                reject,
                onCancel
            };
            if (priority === GattPriority.LOW) {
                this._lowQueue.push(item);
            } else {
                this._highQueue.push(item);
            }
            this._drain();
        });
    }

    /**
     * Start the next queued operation if idle.
     * @private
     */
    _drain () {
        if (this._active) return;
        const item = this._highQueue.shift() || this._lowQueue.shift();
        if (!item) return;

        this._active = true;
        const taskEpoch = this._epoch;
        let settled = false;

        this._activeCancel = () => {
            if (!settled) {
                settled = true;
                item.resolve(item.onCancel);
            }
        };

        Promise.resolve()
            .then(() => item.taskFn())
            .then(
                val => {
                    if (taskEpoch !== this._epoch) return;
                    if (!settled) {
                        settled = true;
                        item.resolve(val);
                    }
                    this._active = false;
                    this._activeCancel = null;
                    this._drain();
                },
                err => {
                    if (taskEpoch !== this._epoch) return;
                    if (!settled) {
                        settled = true;
                        item.reject(err);
                    }
                    this._active = false;
                    this._activeCancel = null;
                    this._drain();
                }
            );
    }

    /**
     * Cancel active and queued tasks safely, resolving waiters with onCancel.
     */
    clear () {
        this._epoch += 1;
        if (this._activeCancel) {
            this._activeCancel();
        }
        this._active = false;
        this._activeCancel = null;

        const cancelled = this._highQueue.splice(0).concat(this._lowQueue.splice(0));
        for (let i = 0; i < cancelled.length; i++) {
            cancelled[i].resolve(cancelled[i].onCancel);
        }
    }
}
