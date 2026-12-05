import asyncio
from pymobiledevice3.exceptions import MuxException
from pymobiledevice3.usbmux import PlistMuxConnection

_original = PlistMuxConnection.get_device_list


async def compatible_list(self, timeout=None):
    """Fallback listener when Windows Apple Mobile Device Service returns mux error 4294967295."""
    try:
        await _original(self, timeout)
        return
    except MuxException as exc:
        if "4294967295" not in str(exc):
            raise
    self.devices = []
    await self.listen()
    deadline = asyncio.get_running_loop().time() + 2
    while asyncio.get_running_loop().time() < deadline:
        try:
            await asyncio.wait_for(self.receive_device_state_update(), 0.4)
        except asyncio.TimeoutError:
            if self.devices:
                break
    self.devices = list({(d.serial, d.connection_type): d for d in self.devices}.values())


PlistMuxConnection.get_device_list = compatible_list
