"""Bumble-based BLE debug simulator for Microbit More v2."""

from .control_api import ControlApiServer
from .device_model import VirtualMicrobitModel
from .fault_injector import FaultInjector, FaultProfile
from .gatt_server import VirtualMicrobitServer
from .protocol import HardwareVersion, SERVICE_UUID

__version__ = "0.1.0"
__all__ = [
    "ControlApiServer",
    "FaultInjector",
    "FaultProfile",
    "HardwareVersion",
    "SERVICE_UUID",
    "VirtualMicrobitModel",
    "VirtualMicrobitServer",
    "__version__",
]
