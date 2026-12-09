import BLE from './ble';
import WebSerial from './serial-web';
import {parseStateData} from './parsers/state-parser';
import {parseMotionData} from './parsers/motion-parser';
import {wrapTransportIfDebug} from './debug/debug-transport';
import {GattQueue, GattPriority} from './gatt-queue';

const uint8ArrayToBase64 = array => window.btoa(String.fromCharCode(...array));

const base64ToUint8Array = base64 => {
    const raw = window.atob(base64);
    return Uint8Array.from(Array.prototype.map.call(raw, x => x.charCodeAt(0)));
};

/**
 * Enum for version of the hardware.
 * @readonly
 * @enum {number}
 */
const MbitMoreHardwareVersion =
{
    MICROBIT_V1: 1,
    MICROBIT_V2: 2
};

/**
 * Communication route between Scratch and micro:bit
 *
 */
const CommunicationRoute = {
    BLE: 0,
    SERIAL: 1
};

/**
 * Enum for micro:bit BLE command protocol.
 * https://github.com/LLK/scratch-microbit-firmware/blob/master/protocol.md
 * @readonly
 * @enum {number}
 */
const BLECommand = {
    CMD_CONFIG: 0x00,
    CMD_PIN: 0x01,
    CMD_DISPLAY: 0x02,
    CMD_AUDIO: 0x03,
    CMD_DATA: 0x04
};

/**
 * Enum for command about gpio pins.
 * @readonly
 * @enum {number}
 */
const MbitMorePinCommand =
{
    SET_OUTPUT: 0x01,
    SET_PWM: 0x02,
    SET_SERVO: 0x03,
    SET_PULL: 0x04,
    SET_EVENT: 0x05
};

/**
 * Enum for command about gpio pins.
 * @readonly
 * @enum {number}
 */
const MbitMoreDisplayCommand =
{
    CLEAR: 0x00,
    TEXT: 0x01,
    PIXELS_0: 0x02,
    PIXELS_1: 0x03
};

/**
 * Enum for data format.
 * @readonly
 * @enum {number}
 */
const MbitMoreDataFormat = {
    CONFIG: 0x10, // not used at this version
    PIN_EVENT: 0x11,
    ACTION_EVENT: 0x12,
    DATA_NUMBER: 0x13,
    DATA_TEXT: 0x14
};

/**
 * Enum for action event type.
 * @readonly
 * @enum {number}
 */
const MbitMoreActionEvent = {
    BUTTON: 0x01,
    GESTURE: 0x02
};

/**
 * Enum for ID of pin-mode
 * @readonly
 * @enum {string}
 */
const MbitMorePinMode = {
    INPUT: 'INPUT',
    OUTPUT: 'OUTPUT',
    PWM: 'PWM',
    SERVO: 'SERVO',
    TOUCH: 'TOUCH'
};

/**
 * Enum for componentID of buttons
 * @readonly
 * @enum {string}
 */
const MbitMoreButtonID = {
    1: 'A',
    2: 'B',
    100: 'P0',
    101: 'P1',
    102: 'P2',
    121: 'LOGO'
};

/**
 * Enum for index in data of button state
 * @readonly
 * @enum {number}
 */
const MbitMoreButtonStateIndex = {
    P0: 0,
    P1: 1,
    P2: 2,
    A: 3,
    B: 4,
    LOGO: 5
};

/**
 * Enum for ID of event from button
 * @readonly
 * @enum {string}
 */
const MbitMoreButtonEventID = {
    1: 'DOWN',
    2: 'UP',
    3: 'CLICK',
    4: 'LONG_CLICK',
    5: 'HOLD',
    6: 'DOUBLE_CLICK'
};

/**
 * Enum for ID of gesture.
 * @readonly
 * @enum {string}
 */
const MbitMoreGestureID =
{
    1: 'TILT_UP',
    2: 'TILT_DOWN',
    3: 'TILT_LEFT',
    4: 'TILT_RIGHT',
    5: 'FACE_UP',
    6: 'FACE_DOWN',
    7: 'FREEFALL',
    8: 'G3',
    9: 'G6',
    10: 'G8',
    11: 'SHAKE'
};

/**
 * Enum for data type of data-sending.
 * @readonly
 * @enum {number}
 */
const MbitMoreSendingDataType = {
    NUMBER: 1,
    TEXT: 2
};

/**
 * Enum for sub-command about configurations.
 * @readonly
 * @enum {number}
 */
const MbitMoreConfig =
{
    MIC: 0x01,
    TOUCH: 0x02
};

/**
 * Enum for sub-command about audio.
 * @readonly
 * @enum {number}
 */
const MbitMoreAudioCommand =
{
    STOP_TONE: 0x00,
    PLAY_TONE: 0x01
};

/**
 * Failsafe timeout (in milliseconds) when no peripheral data arrives and the OS
 * has not fired `gattserverdisconnected`. Link loss is normally reported
 * earlier by CoreBluetooth/WebBLE supervision timeout (~4s); 15000ms absorbs
 * transient browser-process CoreBluetooth XPC stalls (~12s under heavy tab
 * load) without spuriously tearing down an active BLE connection.
 */
const BLETimeout = 15000;

/**
 * A string to report to the BLE socket when the micro:bit has stopped receiving data.
 * @type {string}
 */
const BLEDataStoppedError = 'micro:bit extension stopped receiving data';

const MM_SERVICE = {
    ID: '0b50f3e4-607f-4151-9091-7d008d6ffc5c',
    COMMAND_CH: '0b500100-607f-4151-9091-7d008d6ffc5c',
    STATE_CH: '0b500101-607f-4151-9091-7d008d6ffc5c',
    MOTION_CH: '0b500102-607f-4151-9091-7d008d6ffc5c',
    PIN_EVENT_CH: '0b500110-607f-4151-9091-7d008d6ffc5c',
    ACTION_EVENT_CH: '0b500111-607f-4151-9091-7d008d6ffc5c',
    ANALOG_IN_CH: [
        '0b500120-607f-4151-9091-7d008d6ffc5c',
        '0b500121-607f-4151-9091-7d008d6ffc5c',
        '0b500122-607f-4151-9091-7d008d6ffc5c'
    ],
    MESSAGE_CH: '0b500130-607f-4151-9091-7d008d6ffc5c'
};

/**
 * Enum for axis menu options.
 * @readonly
 * @enum {string}
 */
const AxisSymbol = {
    X: 'x',
    Y: 'y',
    Z: 'z',
    Absolute: 'absolute'
};

/**
 * Manage communication with a MicroBit peripheral over a Scrath Link client socket.
 */
export class MicrobitMore {

    /**
     * Construct a MicroBit communication object.
     * @param {Runtime} runtime - the Scratch 3.0 runtime
     * @param {string} extensionId - the id of the extension
     */
    constructor (runtime, extensionId) {

        /**
         * The Scratch 3.0 runtime used to trigger the green flag button.
         * @type {Runtime}
         * @private
         */
        this.runtime = runtime;

        /**
         * The BluetoothLowEnergy connection socket for reading/writing peripheral data.
         * @type {BLE}
         * @private
         */
        this._ble = null;
        this.runtime.registerPeripheralExtension(extensionId, this);

        /**
         * The id of the extension this peripheral belongs to.
         */
        this._extensionId = extensionId;

        this.digitalLevel = {};
        this.lightLevel = 0;
        this.temperature = 0;
        this.soundLevel = 0;
        this.pitch = 0;
        this.roll = 0;
        this.acceleration = {
            x: 0,
            y: 0,
            z: 0
        };
        this.compassHeading = 0;
        this.magneticForce = {
            x: 0,
            y: 0,
            z: 0
        };

        this.buttonState = {};

        /**
         * The most recently received button events for each buttons.
         * @type {Object}
         * @private
         */
        this.buttonEvents = {};
        Object.keys(MbitMoreButtonStateIndex).forEach(name => {
            this.buttonEvents[name] = {};
        });

        /**
         * The most recently received gesture events: gesture ID to timestamp.
         * @type {Object.<number, number>}
         * @private
         */
        this.gestureEvents = {};


        /**
         * The most recently received events for each pin.
         * @type {Object}
         * @private
         */
        this._pinEvents = {};

        /**
         * The most recently received data from micro:bit.
         * @type {Object}
         * @private
         */
        this.receivedData = {};

        this.analogIn = [0, 1, 2];
        this.analogValue = [];
        this.analogIn.forEach(pinIndex => {
            this.analogValue[pinIndex] = 0;
        });

        this.gpio = [
            0, 1, 2,
            8,
            12, 13, 14, 15, 16
        ];
        this.gpio.forEach(pinIndex => {
            this.digitalLevel[pinIndex] = 0;
        });

        /**
         * Interval ID for data reading timeout.
         * @type {?number}
         * @private
         */
        this._timeoutID = null;

        /**
         * Serialized GATT/transport operation queue.
         * @type {GattQueue}
         * @private
         */
        this._gattQueue = new GattQueue();

        /**
         * Monotonically increasing connection generation ID used to invalidate
         * stale callbacks and queued tasks across disconnects/reconnects.
         * @type {number}
         * @private
         */
        this._connectionEpoch = 0;

        /**
         * Explicit busy flag used while disconnected or initializing a connection.
         * @type {boolean}
         * @private
         */
        this._manualBusy = true;

        /**
         * Count of consecutive transient transport errors.
         * @type {number}
         * @private
         */
        this._consecutiveErrors = 0;

        /**
         * Maximum consecutive transient errors tolerated before disconnecting.
         * @type {number}
         */
        this.maxConsecutiveErrors = 3;

        /**
         * Earliest wall-clock timestamp (ms) at which the next command packet may be written.
         * @type {number}
         * @private
         */
        this._nextCommandEarliestTime = 0;

        /**
         * Active pacing timers tracked for cancellation on disconnect.
         * @type {Map<number, function>}
         * @private
         */
        this._pacingTimers = new Map();

        /**
         * Maximum retries for a command set upon transient write failure.
         * @type {number}
         */
        this.maxCommandRetries = 1;

        this.bleAccessWaiting = false;

        this.onDisconnect = this.onDisconnect.bind(this);
        this._onConnect = this._onConnect.bind(this);
        this.onNotify = this.onNotify.bind(this);

        this.stopTone = this.stopTone.bind(this);
        if (this.runtime) {
            this.runtime.on('PROJECT_STOP_ALL', this.stopTone);
        }

        this.analogInUpdateInterval = 100; // milli-seconds
        this.analogInLastUpdated = [Date.now(), Date.now(), Date.now()];

        /**
         * A time interval to wait (in milliseconds) while a block that sends a BLE message is running.
         * @type {number}
         */
        this.sendCommandInterval = 30;

        this.initConfig();

        // keyboard state monitor
        this.keyState = {};
        document.body.addEventListener('keydown', e => {
            this.keyState[e.code] = {
                key: e.key,
                code: e.code,
                alt: e.altKey,
                ctrl: e.ctrlKey,
                meta: e.metaKey,
                shift: e.shiftKey
            };
        });
        document.body.addEventListener('keyup', e => {
            delete this.keyState[e.code];
        });
    }

    /**
     * Whether the transport is currently busy (disconnected, initializing, or queued).
     * @return {boolean}
     */
    get bleBusy () {
        return this._manualBusy || this._gattQueue.isBusy();
    }

    /**
     * Set the explicit busy flag (while disconnected or initializing).
     * @param {boolean} value - busy flag value.
     */
    set bleBusy (value) {
        this._manualBusy = Boolean(value);
    }

    /**
     * Determine whether an error indicates a fatal link disconnection rather
     * than a transient ATT/transport error.
     * @param {*} err - error thrown by transport.
     * @return {boolean}
     */
    isFatalDisconnectError (err) {
        if (!this.isConnected()) return true;
        if (err && err.name === 'NetworkError') return true;
        const msg = String((err && err.message) || err || '').toLowerCase();
        return (
            msg.includes('disconnected') ||
            msg.includes('not connected') ||
            msg.includes('connection lost') ||
            msg.includes('port is not opened') ||
            msg.includes('stopped receiving data')
        );
    }

    /**
     * Handle a transport error with epoch validation and transient-error tolerance.
     * @param {*} err - error from transport read/write.
     * @param {number} epoch - connection epoch when operation started.
     * @private
     */
    _handleTransportError (err, epoch) {
        if (epoch !== this._connectionEpoch || !this._ble) return;
        if (this.isFatalDisconnectError(err)) {
            this._ble.handleDisconnectError(err);
            return;
        }
        this._consecutiveErrors += 1;
        if (this._consecutiveErrors >= this.maxConsecutiveErrors) {
            this._ble.handleDisconnectError(err);
        }
    }

    /**
     * Wait for ms unless cancelled by disconnect/epoch advance.
     * @param {number} ms - delay in milliseconds.
     * @param {number} epoch - active connection epoch.
     * @return {Promise<void>}
     * @private
     */
    _delay (ms, epoch) {
        if (ms <= 0 || epoch !== this._connectionEpoch) {
            return Promise.resolve();
        }
        return new Promise(resolve => {
            const finish = () => {
                this._pacingTimers.delete(timerId);
                resolve();
            };
            const timerId = window.setTimeout(finish, ms);
            this._pacingTimers.set(timerId, finish);
        });
    }

    /**
     * Cancel and resolve all pending pacing timers on disconnect.
     * @private
     */
    _clearPacingTimers () {
        const entries = Array.from(this._pacingTimers.entries());
        this._pacingTimers.clear();
        for (let i = 0; i < entries.length; i++) {
            const [timerId, finish] = entries[i];
            window.clearTimeout(timerId);
            finish();
        }
    }

    /**
     * Initialize configuration of the micro:bit.
     */
    initConfig () {
        this.config = {};
        this.config.mic = false;
        this.config.pinMode = {};
    }

    /**
     * Start updating process for micro:bit state and motion.
     */
    startUpdater () {
        this.stopUpdater();
        if (!this.isConnected()) return;
        const epoch = this._connectionEpoch;
        this.updateState()
            .then(() => {
                if (epoch !== this._connectionEpoch || !this.isConnected()) {
                    return this;
                }
                return this.updateMotion();
            })
            .then(() => {
                if (epoch === this._connectionEpoch && this.isConnected()) {
                    this.updater = setTimeout(
                        () => this.startUpdater(),
                        this.microbitUpdateInterval
                    );
                }
            });
    }

    /**
     * Stop updating process for micro:bit state and motion.
     */
    stopUpdater () {
        if (this.updater) {
            clearTimeout(this.updater);
            this.updater = null;
        }
    }

    /**
     * @param {string} text - the text to display.
     * @param {number} delay - The time to delay between characters, in milliseconds.
     * @param {object} util - utility object provided by the runtime.
     * @return {?Promise} a Promise that resolves when command sending done or undefined if this process was yield.
     */
    displayText (text, delay, util) {
        const textLength = Math.min(18, text.length);
        const textData = new Uint8Array(textLength + 1);
        for (let i = 0; i < textLength; i++) {
            textData[i] = text.charCodeAt(i);
        }
        return this.sendCommandSet(
            [{
                id: (BLECommand.CMD_DISPLAY << 5) | MbitMoreDisplayCommand.TEXT,
                message: new Uint8Array([
                    Math.min(255, (Math.max(0, delay) / 10)),
                    ...textData
                ])
            }],
            util
        );
    }

    /**
     * Send display pixcels command to micro:bit.
     * @param {Array.<Array.<number>>} matrix - pattern to display.
     * @param {object} util - utility object provided by the runtime.
     * @return {?Promise} a Promise that resolves when command sending done or undefined if this process was yield.
     */
    displayPixels (matrix, util) {
        const cmdSet = [
            {
                id: (BLECommand.CMD_DISPLAY << 5) | MbitMoreDisplayCommand.PIXELS_0,
                message: new Uint8Array([
                    ...matrix[0],
                    ...matrix[1],
                    ...matrix[2]
                ])
            },
            {
                id: (BLECommand.CMD_DISPLAY << 5) | MbitMoreDisplayCommand.PIXELS_1,
                message: new Uint8Array([
                    ...matrix[3],
                    ...matrix[4]
                ])
            }
        ];
        return this.sendCommandSet(cmdSet, util);
    }

    /**
     * Set pull mode to the pin.
     * @param {number} pinIndex - index of the pin
     * @param {MbitMorePullModeID} pullMode - pull mode to set
     * @param {BlockUtility} util - utility object provided from the runtime
     * @return {?Promise} a Promise that resolves when command sending done or undefined if this process was yield.
     */
    setPullMode (pinIndex, pullMode, util) {
        this.config.pinMode[pinIndex] = MbitMorePinMode.INPUT;
        return this.sendCommandSet(
            [{
                id: (BLECommand.CMD_PIN << 5) | MbitMorePinCommand.SET_PULL,
                message: new Uint8Array([
                    pinIndex,
                    pullMode
                ])
            }],
            util
        );
    }

    /**
     * Set pin to digital output mode on the level.
     * @param {number} pinIndex - Index of pin.
     * @param {boolean} level - Value in digital (true = High)
     * @param {BlockUtility} util - utility object provided by the runtime.
     * @return {?Promise} a Promise that resolves when command sending done or undefined if this process was yield.
     */
    setPinOutput (pinIndex, level, util) {
        this.config.pinMode[pinIndex] = MbitMorePinMode.OUTPUT;
        return this.sendCommandSet(
            [{
                id: (BLECommand.CMD_PIN << 5) | MbitMorePinCommand.SET_OUTPUT,
                message: new Uint8Array(
                    [
                        pinIndex,
                        (level ? 1 : 0)
                    ]
                )
            }],
            util
        );
    }

    /**
     * Set the pin to PWM mode on the level.
     * @param {number} pinIndex - index of the pin
     * @param {number} level - value of analog output [0..1024].
     * @param {BlockUtility} util - utility object provided by the runtime.
     * @return {?Promise} a Promise that resolves when command sending done or undefined if this process was yield.
     */
    setPinPWM (pinIndex, level, util) {
        this.config.pinMode[pinIndex] = MbitMorePinMode.PWM;
        const dataView = new DataView(new ArrayBuffer(2));
        dataView.setUint16(0, level, true);
        return this.sendCommandSet(
            [{
                id: (BLECommand.CMD_PIN << 5) | MbitMorePinCommand.SET_PWM,
                message: new Uint8Array(
                    [
                        pinIndex,
                        dataView.getUint8(0),
                        dataView.getUint8(1)
                    ]
                )
            }],
            util
        );
    }


    /**
     * Set the pin to Servo mode on the angle in the range and center.
     * @param {number} pinIndex - index of the pin.
     * @param {number} angle - the level to set on the output pin, in the range 0 - 180.
     * @param {number} range - the span of possible values. '0' means default(2000).
     * @param {number} center - the center point from which to calculate the lower and upper bounds.
     *                          '0' means default(1500).
     * @param {BlockUtility} util - utility object provided by the runtime.
     * @return {?Promise} a Promise that resolves when command sending done or undefined if this process was yield.
     */
    setPinServo (pinIndex, angle, range, center, util) {
        this.config.pinMode[pinIndex] = MbitMorePinMode.SERVO;
        if (!range || range < 0) range = 0;
        if (!center || center < 0) center = 0;
        const dataView = new DataView(new ArrayBuffer(6));
        dataView.setUint16(0, angle, true);
        dataView.setUint16(2, range, true);
        dataView.setUint16(4, center, true);
        return this.sendCommandSet(
            [{
                id: (BLECommand.CMD_PIN << 5) | MbitMorePinCommand.SET_SERVO,
                message: new Uint8Array(
                    [
                        pinIndex,
                        dataView.getUint8(0),
                        dataView.getUint8(1),
                        dataView.getUint8(2),
                        dataView.getUint8(3),
                        dataView.getUint8(4),
                        dataView.getUint8(5)
                    ]
                )
            }],
            util);
    }

    /**
     * Read light level from the light sensor.
     * @param {object} util - utility object provided by the runtime.
     * @return {number} - value of the light level [0..255].
     */
    readLightLevel () {
        if (!this.isConnected()) {
            return 0;
        }
        return this.lightLevel;
    }

    /**
     * Update data of the analog input.
     * @param {number} pinIndex - index of the pin to get value.
     * Reads the pin when BLE is idle and resolves the new value.
     * Resolves the cached value when BLE is busy, without waiting.
     * @return {Promise<number>} a Promise that resolves the analog value of the pin.
     */
    readAnalogIn (pinIndex) {
        if (!this.isConnected()) {
            return Promise.resolve(0);
        }
        if ((Date.now() - this.analogInLastUpdated[pinIndex]) < this.analogInUpdateInterval) {
            return Promise.resolve(this.analogValue[pinIndex]);
        }
        // Analog reporters must not wait for BLE access. Returning the cached
        // value keeps a continuously running reporter from starving output
        // commands such as servo and motor control.
        if (this.bleBusy) return Promise.resolve(this.analogValue[pinIndex]);
        const epoch = this._connectionEpoch;
        return this._gattQueue.enqueue(
            () => {
                if (epoch !== this._connectionEpoch || !this.isConnected()) {
                    return Promise.resolve(this.analogValue[pinIndex]);
                }
                return this._ble.read(
                    MM_SERVICE.ID,
                    MM_SERVICE.ANALOG_IN_CH[pinIndex],
                    false
                )
                    .then(result => {
                        if (epoch !== this._connectionEpoch) return;
                        this._consecutiveErrors = 0;
                        if (!result || typeof result.message !== 'string') return;
                        const data = base64ToUint8Array(result.message);
                        if (data.byteLength < 2) return;
                        const dataView = new DataView(data.buffer, data.byteOffset, data.byteLength);
                        this.analogValue[pinIndex] = dataView.getUint16(0, true);
                        this.analogInLastUpdated[pinIndex] = Date.now();
                    })
                    .catch(err => {
                        this._handleTransportError(err, epoch);
                    })
                    .then(() => this.analogValue[pinIndex]);
            },
            {
                priority: GattPriority.HIGH,
                onCancel: this.analogValue[pinIndex]
            }
        );
    }

    /**
     * Update data of digital level, light level, temperature, sound level.
     * @return {Promise} - a Promise that resolves updated data holder.
     */
    updateState () {
        if (!this.isConnected() || this._manualBusy) {
            return Promise.resolve(this);
        }
        const epoch = this._connectionEpoch;
        return this._gattQueue.enqueue(
            () => {
                if (epoch !== this._connectionEpoch || !this.isConnected()) {
                    return Promise.resolve(this);
                }
                return this._ble.read(
                    MM_SERVICE.ID,
                    MM_SERVICE.STATE_CH,
                    false
                )
                    .then(result => {
                        if (epoch !== this._connectionEpoch) return this;
                        this._consecutiveErrors = 0;
                        if (result && typeof result.message === 'string') {
                            const data = base64ToUint8Array(result.message);
                            const dataView = new DataView(data.buffer, data.byteOffset, data.byteLength);
                            const parsed = parseStateData(dataView, this.gpio);
                            if (parsed) {
                                this.digitalLevel = parsed.digitalLevel;
                                this.buttonState = parsed.buttonState;
                                this.lightLevel = parsed.lightLevel;
                                this.temperature = parsed.temperature;
                                this.soundLevel = parsed.soundLevel;
                            }
                        }
                        this.resetConnectionTimeout();
                        return this;
                    })
                    .catch(err => {
                        this._handleTransportError(err, epoch);
                        return this;
                    });
            },
            {
                priority: GattPriority.LOW,
                onCancel: this
            }
        );
    }

    /**
     * Read temperature (integer in celsius) from the micro:bit cpu.
     * @return {number} - degrees of temperature [centigrade].
     */
    readTemperature () {
        if (!this.isConnected()) {
            return 0;
        }
        return this.temperature;
    }

    /**
     * Configure microphone.
     * @param {boolean} use - true to use microphone.
     * @param {object} util - utility object provided by the runtime.
     * @return {?Promise} - a Promise that resolves state of the microphone or undefined if the process was yield.
     */
    configMic (use, util) {
        use = (use === true);
        if (!this.isConnected()) {
            return Promise.resolve(false);
        }
        if (this.config.mic === use) {
            return Promise.resolve(this.config.mic);
        }
        const sendPromise = this.sendCommandSet(
            [{
                id: (BLECommand.CMD_CONFIG << 5) | MbitMoreConfig.MIC,
                message: new Uint8Array([(use ? 1 : 0)]) // use microphone
            }],
            util
        );
        if (sendPromise) {
            return sendPromise
                .then(() => {
                    this.config.mic = use;
                    return this.config.mic;
                });
        }
        return;
    }

    /**
     * Play tone on the speaker.
     * @param {number} frequency - wave frequency to play [Hz]
     * @param {number} volume laudness of tone [%]
     * @param {object} util - utility object provided by the runtime.
     * @return {?Promise} - a Promise that resolves to send command or undefined if this process was yield.
     */
    playTone (frequency, volume, util) {
        if (!this.isConnected()) {
            return Promise.resolve();
        }
        const frequencyData = new DataView(new ArrayBuffer(4));
        frequencyData.setUint32(0, Math.round(1000000 / frequency), true);
        volume = Math.round(volume * 0xff / 100);
        return this.sendCommandSet(
            [{
                id: (BLECommand.CMD_AUDIO << 5) | MbitMoreAudioCommand.PLAY_TONE,
                message: new Uint8Array([
                    frequencyData.getUint8(0),
                    frequencyData.getUint8(1),
                    frequencyData.getUint8(2),
                    frequencyData.getUint8(3),
                    volume
                ])
            }],
            util
        );
    }

    /**
     * Stop playing tone on the speaker.
     * @param {object} util - utility object provided by the runtime.
     * @return {?Promise} - a Promise that resolves to send command or undefined if this process was yield.
     */
    stopTone (util) {
        if (!this.isConnected()) {
            return Promise.resolve();
        }
        return this.sendCommandSet(
            [{
                id: (BLECommand.CMD_AUDIO << 5) | MbitMoreAudioCommand.STOP_TONE,
                message: new Uint8Array([])
            }],
            util
        );
    }

    /**
     * Read sound level.
     * @return {number} - level of loudness (0 .. 255).
     */
    readSoundLevel () {
        if (!this.isConnected()) {
            return 0;
        }
        return this.soundLevel;
    }

    /**
     * Update data of acceleration, magnetic force.
     * @return {Promise} - a Promise that resolves updated data holder.
     */
    updateMotion () {
        if (!this.isConnected() || this._manualBusy) {
            return Promise.resolve(this);
        }
        const epoch = this._connectionEpoch;
        return this._gattQueue.enqueue(
            () => {
                if (epoch !== this._connectionEpoch || !this.isConnected()) {
                    return Promise.resolve(this);
                }
                return this._ble.read(
                    MM_SERVICE.ID,
                    MM_SERVICE.MOTION_CH,
                    false
                )
                    .then(result => {
                        if (epoch !== this._connectionEpoch) return this;
                        this._consecutiveErrors = 0;
                        if (result && typeof result.message === 'string') {
                            const data = base64ToUint8Array(result.message);
                            const dataView = new DataView(data.buffer, data.byteOffset, data.byteLength);
                            const parsed = parseMotionData(dataView);
                            if (parsed) {
                                this.pitch = parsed.pitch;
                                this.roll = parsed.roll;
                                this.acceleration = parsed.acceleration;
                                this.compassHeading = parsed.compassHeading;
                                this.magneticForce = parsed.magneticForce;
                            }
                        }
                        this.resetConnectionTimeout();
                        return this;
                    })
                    .catch(err => {
                        this._handleTransportError(err, epoch);
                        return this;
                    });
            },
            {
                priority: GattPriority.LOW,
                onCancel: this
            }
        );
    }

    /**
     * Read pitch [degrees] of the micro:bit heading direction.
     * @return {number} - degree of pitch.
     */
    readPitch () {
        if (!this.isConnected()) {
            return 0;
        }
        return this.pitch;
    }

    /**
     * Read roll [degrees] of the micro:bit heading direction.
     * @return {number} - degree of roll.
     */
    readRoll () {
        if (!this.isConnected()) {
            return 0;
        }
        return this.roll;
    }

    /**
     * Read the value of gravitational acceleration [milli-g] for the axis.
     * @param {AxisSymbol} axis - direction of acceleration.
     * @return {number} - value of acceleration.
     */
    readAcceleration (axis) {
        if (!this.isConnected()) {
            return 0;
        }
        if (axis === AxisSymbol.Absolute) {
            return Math.round(
                Math.sqrt(
                    (this.acceleration.x ** 2) +
                            (this.acceleration.y ** 2) +
                            (this.acceleration.z ** 2)
                )
            );
        }
        return this.acceleration[axis];
    }

    /**
     * Read the angle (degrees) of heading direction from the north.
     * @return {number} - degree of compass heading.
     */
    readCompassHeading () {
        if (!this.isConnected()) {
            return 0;
        }
        return this.compassHeading;
    }


    /**
     * Read value of magnetic force [micro teslas] for the axis.
     * @param {AxisSymbol} axis - direction of magnetic force.
     * @return {number} - value of magnetic force.
     */
    readMagneticForce (axis) {
        if (!this.isConnected()) {
            return 0;
        }
        if (axis === AxisSymbol.Absolute) {
            return Math.round(
                Math.sqrt(
                    (this.magneticForce.x ** 2) +
                            (this.magneticForce.y ** 2) +
                            (this.magneticForce.z ** 2)
                )
            );
        }
        return this.magneticForce[axis];
    }

    /**
     * Start to scan Bluetooth LE devices to find micro:bit with MicroBit More service.
     */
    scanBLE () {
        const connectorClass = BLE;
        const ble = new connectorClass(
            this.runtime,
            this._extensionId,
            {
                filters: [
                    {namePrefix: 'BBC micro:bit'},
                    {services: [MM_SERVICE.ID]}
                ]
            },
            this._onConnect,
            this.onDisconnect
        );
        this._ble = wrapTransportIfDebug(ble, {
            route: 'ble',
            getBleBusy: () => this.bleBusy
        });
    }

    /**
     * Start to scan USB serial devices to find micro:bit v2.
     */
    scanSerial () {
        const serial = new WebSerial(
            this.runtime,
            this._extensionId,
            {
                filters: [
                    {usbVendorId: 0x0d28, usbProductId: 0x0204}
                ]
            },
            this._onConnect,
            this.onDisconnect
        );
        this._ble = wrapTransportIfDebug(serial, {
            route: 'serial',
            getBleBusy: () => this.bleBusy
        });
    }

    /**
     * Whether the key is pressed at this moment.
     * @param {string} key - key in keyboard event
     * @returns {boolean} - return true when the key is pressed
     */
    isKeyPressing (key) {
        return Object.values(this.keyState).find(state => state.key === key);
    }

    /**
     * Called by the runtime when user wants to scan for a peripheral.
     */
    scan () {
        if (this._ble) {
            this._ble.disconnect();
        }
        this.onDisconnect();
        if (('serial' in navigator) && this.isKeyPressing('Shift')) {
            this.scanSerial();
        } else {
            this.scanBLE();
        }
        // The key state is cleared because the keyup event will be dropped by the browser dialog.
        this.keyState = {};
    }

    /**
     * Called by the runtime when user wants to connect to a certain peripheral.
     * @param {number} id - the id of the peripheral to connect to.
     */
    connect (id) {
        if (this._ble) {
            this._ble.connectPeripheral(id);
        }
    }

    /**
     * Disconnect from the micro:bit.
     */
    disconnect () {
        if (this._ble) {
            this._ble.disconnect();
        }
        this.onDisconnect();
    }

    /**
     * Reset all the state, queued operations, and timeout/interval ids.
     */
    onDisconnect () {
        this._connectionEpoch += 1;
        this.stopUpdater();
        if (this._timeoutID) {
            window.clearTimeout(this._timeoutID);
            this._timeoutID = null;
        }
        this._clearPacingTimers();
        this._gattQueue.clear();
        this._consecutiveErrors = 0;
        this._nextCommandEarliestTime = 0;
        this._manualBusy = true;
        this.bleAccessWaiting = false;
        this.initConfig();
    }

    /**
     * Return true if connected to the micro:bit.
     * @return {boolean} - whether the micro:bit is connected.
     */
    isConnected () {
        let connected = false;
        if (this._ble) {
            connected = this._ble.isConnected();
        }
        return connected;
    }

    /**
     * Write a single command packet to COMMAND_CH without pacing delay.
     * @param {object} command - command to send.
     * @param {number} command.id - ID of the command.
     * @param {Uint8Array} command.message - contents of the command.
     * @return {Promise} a Promise that resolves when transport write completes.
     * @private
     */
    _writeCommandPacket (command) {
        const data = uint8ArrayToBase64(
            new Uint8Array([
                command.id,
                ...command.message
            ])
        );
        return this._ble.write(
            MM_SERVICE.ID,
            MM_SERVICE.COMMAND_CH,
            data,
            'base64',
            false
        );
    }

    /**
     * Send a command to micro:bit and enforce minimum command interval.
     * @param {object} command command to send.
     * @param {number} command.id ID of the command.
     * @param {Uint8Array} command.message Contents of the command.
     * @return {Promise} a Promise that resolves when the data was sent and after send command interval.
     */
    async sendCommand (command) {
        const epoch = this._connectionEpoch;
        const start = Date.now();
        await this._writeCommandPacket(command);
        const remaining = this.sendCommandInterval - (Date.now() - start);
        if (remaining > 0) {
            await this._delay(remaining, epoch);
        }
    }

    /**
     * Send multiple commands sequentially as an atomic high-priority transaction.
     * @param {Array.<{id: number, message: Uint8Array}>} commands array of command.
     * @param {BlockUtility} [util] - utility object provided by the runtime (kept for signature compatibility).
     * @return {Promise} a Promise that resolves when all commands were sent and paced.
     */
    // eslint-disable-next-line no-unused-vars
    sendCommandSet (commands, util) {
        if (!this.isConnected() || !commands || commands.length === 0) {
            return Promise.resolve();
        }
        const epoch = this._connectionEpoch;
        const queuedPromise = this._gattQueue.enqueue(
            async () => {
                if (epoch !== this._connectionEpoch || !this.isConnected()) return;
                const preGap = this._nextCommandEarliestTime - Date.now();
                if (preGap > 0) {
                    await this._delay(preGap, epoch);
                }
                let attempt = 0;
                while (attempt <= this.maxCommandRetries) {
                    if (epoch !== this._connectionEpoch || !this.isConnected()) return;
                    try {
                        for (let i = 0; i < commands.length; i++) {
                            if (epoch !== this._connectionEpoch || !this.isConnected()) return;
                            const packetStart = Date.now();
                            await this._writeCommandPacket(commands[i]);
                            this._consecutiveErrors = 0;
                            this._nextCommandEarliestTime = packetStart + this.sendCommandInterval;
                            if (i < commands.length - 1) {
                                const interGap = this._nextCommandEarliestTime - Date.now();
                                if (interGap > 0) {
                                    await this._delay(interGap, epoch);
                                }
                            }
                        }
                        break;
                    } catch (err) {
                        if (epoch !== this._connectionEpoch) return;
                        if (this.isFatalDisconnectError(err) || attempt >= this.maxCommandRetries) {
                            this._handleTransportError(err, epoch);
                            return;
                        }
                        attempt += 1;
                    }
                }
            },
            {
                priority: GattPriority.HIGH,
                onCancel: undefined
            }
        );

        return queuedPromise.then(() => {
            if (epoch !== this._connectionEpoch) return;
            const postGap = this._nextCommandEarliestTime - Date.now();
            if (postGap > 0) {
                return this._delay(postGap, epoch);
            }
        });
    }

    /**
     * Starts reading data from peripheral after BLE has connected to it.
     * @return {Promise}
     */
    _onConnect () {
        const epoch = this._connectionEpoch;
        this._manualBusy = true;
        this._consecutiveErrors = 0;
        this.resetConnectionTimeout();
        return this._gattQueue.enqueue(
            async () => {
                if (epoch !== this._connectionEpoch) return;
                const result = await this._ble.read(
                    MM_SERVICE.ID,
                    MM_SERVICE.COMMAND_CH,
                    false
                );
                if (epoch !== this._connectionEpoch) return;
                if (!result || typeof result.message !== 'string') {
                    throw new Error('Config is not readable');
                }
                const data = base64ToUint8Array(result.message);
                if (data.byteLength < 3) {
                    throw new Error('Config data is too short');
                }
                const dataView = new DataView(data.buffer, data.byteOffset, data.byteLength);
                this.hardware = dataView.getUint8(0);
                this.protocol = dataView.getUint8(1);
                this.route = dataView.getUint8(2);

                await this._ble.startNotifications(
                    MM_SERVICE.ID,
                    MM_SERVICE.ACTION_EVENT_CH,
                    this.onNotify
                );
                if (epoch !== this._connectionEpoch) return;

                await this._ble.startNotifications(
                    MM_SERVICE.ID,
                    MM_SERVICE.PIN_EVENT_CH,
                    this.onNotify
                );
                if (epoch !== this._connectionEpoch) return;

                if (this.hardware === MbitMoreHardwareVersion.MICROBIT_V1) {
                    this.microbitUpdateInterval = 100; // milliseconds
                } else {
                    await this._ble.startNotifications(
                        MM_SERVICE.ID,
                        MM_SERVICE.MESSAGE_CH,
                        this.onNotify
                    );
                    if (epoch !== this._connectionEpoch) return;
                    this.microbitUpdateInterval = 50; // milliseconds
                }
                if (this.route === CommunicationRoute.SERIAL) {
                    this.sendCommandInterval = 100; // milliseconds
                } else {
                    this.sendCommandInterval = 30; // milliseconds
                }
                this.initConfig();
                this._manualBusy = false;
                this.resetConnectionTimeout();
                this.startUpdater();
            },
            {
                priority: GattPriority.HIGH,
                onCancel: undefined
            }
        ).catch(err => {
            if (epoch === this._connectionEpoch) {
                if (this._timeoutID) {
                    window.clearTimeout(this._timeoutID);
                    this._timeoutID = null;
                }
                if (this._ble) {
                    this._ble.handleDisconnectError(err);
                }
            }
        });
    }

    /**
     * Process the data from the incoming BLE characteristic.
     * @param {string} msg - the incoming BLE data.
     * @private
     */
    onNotify (msg) {
        if (typeof msg !== 'string' || msg.length === 0) return;
        let data;
        try {
            data = base64ToUint8Array(msg);
        } catch (err) {
            return;
        }
        if (data.byteLength < 20) return;
        const dataView = new DataView(data.buffer, data.byteOffset, data.byteLength);
        const dataFormat = dataView.getUint8(19);
        let handled = false;
        if (dataFormat === MbitMoreDataFormat.ACTION_EVENT) {
            const actionEventType = dataView.getUint8(0);
            if (actionEventType === MbitMoreActionEvent.BUTTON) {
                const buttonName = MbitMoreButtonID[dataView.getUint16(1, true)];
                const eventName = MbitMoreButtonEventID[dataView.getUint8(3)];
                if (buttonName && eventName && this.buttonEvents[buttonName]) {
                    this.buttonEvents[buttonName][eventName] = dataView.getUint32(4, true); // Timestamp
                    handled = true;
                }
            } else if (actionEventType === MbitMoreActionEvent.GESTURE) {
                const gestureName = MbitMoreGestureID[dataView.getUint8(1)];
                if (gestureName) {
                    this.gestureEvents[gestureName] = dataView.getUint32(2, true); // Timestamp
                    handled = true;
                }
            }
        } else if (dataFormat === MbitMoreDataFormat.PIN_EVENT) {
            const pinIndex = dataView.getUint8(0);
            if (!this._pinEvents[pinIndex]) {
                this._pinEvents[pinIndex] = {};
            }
            const event = dataView.getUint8(1);
            this._pinEvents[pinIndex][event] =
            {
                value: dataView.getUint32(2, true), // timesamp of the edge or duration of the pulse
                timestamp: Date.now() // received time
            };
            handled = true;
        } else if (dataFormat === MbitMoreDataFormat.DATA_NUMBER) {
            const label = new TextDecoder().decode(data.slice(0, 8).filter(char => (char !== 0)));
            this.receivedData[label] =
            {
                content: dataView.getFloat32(8, true),
                timestamp: Date.now()
            };
            handled = true;
        } else if (dataFormat === MbitMoreDataFormat.DATA_TEXT) {
            const label = new TextDecoder().decode(data.slice(0, 8).filter(char => (char !== 0)));
            this.receivedData[label] =
            {
                content: new TextDecoder().decode(data.slice(8, 19).filter(char => (char !== 0))),
                timestamp: Date.now()
            };
            handled = true;
        }
        if (handled) {
            this.resetConnectionTimeout();
        }
    }

    /**
     * Cancel disconnect timeout and start counting again.
     */
    resetConnectionTimeout () {
        if (this._timeoutID) window.clearTimeout(this._timeoutID);
        const epoch = this._connectionEpoch;
        this._timeoutID = window.setTimeout(() => {
            if (epoch !== this._connectionEpoch) return;
            if (this._ble) {
                this._ble.handleDisconnectError(BLEDataStoppedError);
            }
        }, BLETimeout);
    }

    /**
     * Return whether the pin value is high.
     * @param {number} pin - the pin to check.
     * @return {boolean} - whether the pin is high or not.
     */
    isPinHigh (pin) {
        const level = this.readDigitalLevel(pin);
        return level === 1;
    }

    /**
     * Read digital input from the pin.
     * @param {number} pin - the pin to read.
     * @return {number} - digital input value of the pin [0|1].
     */
    readDigitalLevel (pin) {
        if (!this.isConnected()) {
            return 0;
        }
        return this.digitalLevel[pin];
    }

    /**
     * Return whether the button is pressed.
     * @param {string} buttonName - name of the button
     * @return {boolean} - true when it is pressed
     */
    isButtonPressed (buttonName) {
        if (!this.isConnected()) {
            return false;
        }
        return this.buttonState[buttonName] === 1;
    }

    /**
     * Return whether the pin is touch-mode.
     * @param {number} pinIndex - indesx of the pin
     * @return {boolean} - true when it is touch-mode
     */
    isPinTouchMode (pinIndex) {
        return this.config.pinMode[pinIndex] === MbitMorePinMode.TOUCH;
    }

    /**
     * Configurate touch mode of the pin.
     * @param {number} pinIndex - index of the pin as a button.
     * @param {object} util - utility object provided by the runtime.
     * @return {?Promise} - a Promise that resolves when configured or undefined if the process was yield.
     */
    configTouchPin (pinIndex, util) {
        if (!this.isConnected()) {
            return Promise.resolve();
        }
        if (this.isPinTouchMode(pinIndex)) {
            return Promise.resolve();
        }
        const sendPromise = this.sendCommandSet(
            [{
                id: (BLECommand.CMD_CONFIG << 5) | MbitMoreConfig.TOUCH,
                message: new Uint8Array([
                    pinIndex,
                    1
                ])
            }],
            util
        );
        if (sendPromise) {
            return sendPromise
                .then(() => {
                    this.config.pinMode[pinIndex] = MbitMorePinMode.TOUCH;
                });
        }
        return;
    }

    /**
     * Return whether the touche-pin is touched.
     * @param {string} buttonName - ID to check.
     * @return {boolean} - whether the id is high or not.
     */
    isTouched (buttonName) {
        if (!this.isConnected()) {
            return false;
        }
        return this.buttonState[buttonName] === 1;
    }

    /**
     * Return the last timestamp of the button event or undefined if the event is not received.
     * @param {MbitMoreButtonName} buttonName - name of the button to get the event.
     * @param {MbitMoreButtonEventName} eventName - name of event to get.
     * @return {?number} Timestamp of the last event or null.
     */
    getButtonEventTimestamp (buttonName, eventName) {
        if (this.buttonEvents[buttonName] && this.buttonEvents[buttonName][eventName]) {
            return this.buttonEvents[buttonName][eventName];
        }
        return null;
    }

    /**
     * Return the last timestamp of the gesture event or undefined if the event is not received.
     * @param {MbitMoreGestureName} gestureName - name of the event.
     * @return {?number} Timestamp of the last event or null.
     */
    getGestureEventTimestamp (gestureName) {
        if (this.gestureEvents[gestureName]) {
            return this.gestureEvents[gestureName];
        }
        return null;
    }

    /**
     * Return the last value of the pin event or undefined if the event was not received.
     * @param {number} pinIndex - index of the pin to get the event.
     * @param {MbitMorePinEvent} event - event to get.
     * @return {?number} Timestamp of the last event or null.
     */
    getPinEventValue (pinIndex, event) {
        if (this._pinEvents[pinIndex] && this._pinEvents[pinIndex][event]) {
            return this._pinEvents[pinIndex][event].value;
        }
        return null;
    }

    /**
     * Return the last timestamp of the pin event or undefined if the event was not received.
     * @param {number} pinIndex - index of the pin to get the event.
     * @param {MbitMorePinEvent} event - event to get.
     * @return {?number} Timestamp of the last event or null.
     */
    getPinEventTimestamp (pinIndex, event) {
        if (this._pinEvents[pinIndex] && this._pinEvents[pinIndex][event]) {
            return this._pinEvents[pinIndex][event].timestamp;
        }
        return null;
    }

    /**
     * Set event type to be get from the pin.
     * @param {number} pinIndex - Index of the pin to set.
     * @param {MbitMorePinEventType} eventType - Event type to set.
     * @param {BlockUtility} util - utility object provided by the runtime.
     * @return {?Promise} a Promise that resolves when command sending done or undefined if this process was yield.
     */
    listenPinEventType (pinIndex, eventType, util) {
        return this.sendCommandSet(
            [{
                id: (BLECommand.CMD_PIN << 5) | MbitMorePinCommand.SET_EVENT,
                message: new Uint8Array([
                    pinIndex,
                    eventType
                ])
            }],
            util
        );
    }

    /**
     * Send data to micro:bit.
     * @param {string} label - label of the data [ascii]
     * @param {string} content - content of the data [ascii | number]
     * @param {BlockUtility} util - utility object provided by the runtime.
     * @return {?Promise} a Promise that resolves when sending done or undefined if this process was yield.
     */
    sendData (label, content, util) {
        const labelData = new Array(8)
            .fill()
            .map((_value, index) => label.charCodeAt(index));
        const contentNumber = Number(content);
        let contentData;
        let type;
        if (Number.isNaN(contentNumber)) {
            type = MbitMoreSendingDataType.TEXT;
            contentData = content
                .split('')
                .map(ascii => ascii.charCodeAt(0))
                .slice(0, 11);
        } else {
            type = MbitMoreSendingDataType.NUMBER;
            const dataView = new DataView(new ArrayBuffer(4));
            dataView.setFloat32(0, contentNumber, true);
            contentData = [
                dataView.getUint8(0),
                dataView.getUint8(1),
                dataView.getUint8(2),
                dataView.getUint8(3)
            ];
        }
        return this.sendCommandSet(
            [{
                id: ((BLECommand.CMD_DATA << 5) | type),
                message: new Uint8Array([
                    ...labelData,
                    ...contentData])
            }],
            util);
    }

    /**
     * Return the last data with the label or undefined if no data received with the label.
     * @param {string} label - label to get.
     * @return {?(number | string)} data of the label or null.
     */
    getDataLabeled (label) {
        if (this.receivedData[label]) {
            return this.receivedData[label].content;
        }
        return null;
    }

    /**
     * Return the last timestamp of the data or undefined if the data is not received.
     * @param {string} label - label of the data.
     * @return {?number} Timestamp of the last data or null.
     */
    getDataTimestamp (label) {
        if (this.receivedData[label]) {
            return this.receivedData[label].timestamp;
        }
        return null;
    }
}
