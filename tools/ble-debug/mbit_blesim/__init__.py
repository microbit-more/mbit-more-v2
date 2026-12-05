"""Bumble-based BLE debug simulator for Microbit More v2."""

from .device_model import VirtualMicrobitModel
from .gatt_server import VirtualMicrobitServer
from .protocol import HardwareVersion, SERVICE_UUID

__version__ = "0.1.0"
__all__ = [
    "HardwareVersion",
    "SERVICE_UUID",
    "VirtualMicrobitModel",
    "VirtualMicrobitServer",
    "__version__",
]
