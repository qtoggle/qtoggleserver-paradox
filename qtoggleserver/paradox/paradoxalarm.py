import asyncio
import logging
import time

from collections.abc import Iterator, Mapping
from types import MappingProxyType, SimpleNamespace
from typing import Any, cast

from qtoggleserver.core import main as core_main
from qtoggleserver.peripherals import Peripheral
from qtoggleserver.utils import json as json_utils

from paradox.config import config
from paradox.lib import encodings, ps
from paradox.paradox import Paradox

from . import constants, exceptions
from .typing import Property


class ParadoxAlarm(Peripheral):
    DISPLAY_NAME = "Paradox Alarm"
    DESCRIPTION = "Controls a Paradox alarm through a serial port or an IP module."

    SUPERVISOR_LOOP_INTERVAL = 5

    PARAMS = {
        "serial_port": {
            "display_name": "Serial Port",
            "description": "The path of the serial device, such as /dev/ttyUSB0. Set either this or the IP host.",
            "group": "Connection",
            "order": 10,
        },
        "serial_baud": {"display_name": "Baud Rate", "min": 1, "group": "Connection", "order": 20},
        "ip_host": {
            "display_name": "IP Host",
            "description": "The IP address or the host name of the IP module. Not used if there is a serial port.",
            "group": "Connection",
            "order": 30,
        },
        "ip_port": {"display_name": "IP Port", "min": 1, "max": 65535, "group": "Connection", "order": 40},
        "ip_password": {
            "display_name": "IP Password",
            "description": "The password of the IP module.",
            "sensitive": True,
            "group": "Connection",
            "order": 50,
        },
        "panel_password": {
            "display_name": "Panel Password",
            "description": "The PC password of the alarm panel.",
            "sensitive": True,
            "group": "Connection",
            "order": 60,
        },
        "areas": {
            "type": "list",
            "display_name": "Areas",
            "description": "The numbers of the areas in use.",
            "items": {"type": "number", "integer": True, "min": 1},
            "group": "Alarm",
            "order": 110,
        },
        "zones": {
            "type": "list",
            "display_name": "Zones",
            "description": "The numbers of the zones in use.",
            "items": {"type": "number", "integer": True, "min": 1},
            "group": "Alarm",
            "order": 120,
        },
        "outputs": {
            "type": "list",
            "display_name": "Outputs",
            "description": "The numbers of the outputs in use.",
            "items": {"type": "number", "integer": True, "min": 1},
            "group": "Alarm",
            "order": 130,
        },
        "remotes": {
            "type": "list",
            "display_name": "Remotes",
            "description": "The numbers of the remotes in use.",
            "items": {"type": "number", "integer": True, "min": 1},
            "group": "Alarm",
            "order": 140,
        },
        "remote_buttons": {
            "type": "object",
            "display_name": "Remote Buttons",
            "description": "The buttons that get a port, for each remote. Remote 0 stands for any remote.",
            "keys": {"type": "string", "display_name": "Remote", "pattern": "^[0-9]+$"},
            "values": {"type": "list", "display_name": "Buttons", "items": {"type": "string", "pattern": "^[a-z]$"}},
            "group": "Alarm",
            "order": 150,
        },
        "remote_buttons_timeout": {
            "display_name": "Remote Buttons Timeout",
            "description": "How long the port of a button stays true after the button is pressed.",
            "unit": "milliseconds",
            "min": 1,
            "group": "Alarm",
            "order": 160,
        },
        "ignored_troubles": {
            "type": "list",
            "display_name": "Ignored Troubles",
            "description": "What should not turn on the System Trouble port, such as a battery that you don't use.",
            "items": {
                "type": "string",
                "choices": [
                    {"value": "battery", "display_name": "Low or Missing Battery"},
                    {"value": "bell", "display_name": "Disconnected Bell"},
                ],
            },
            "group": "Alarm",
            "order": 170,
        },
    }

    logger = logging.getLogger(__name__)

    def __init__(
        self,
        *,
        areas: list[int] | None = None,
        zones: list[int] | None = None,
        outputs: list[int] | None = None,
        remotes: list[int] | None = None,
        remote_buttons: dict[str, list[str]] | None = None,
        remote_buttons_timeout: int = constants.DEFAULT_REMOTE_BUTTONS_TIMEOUT,
        ignored_troubles: list[str] | None = None,
        serial_port: str | None = None,
        serial_baud: int = constants.DEFAULT_SERIAL_BAUD,
        ip_host: str | None = None,
        ip_port: int = constants.DEFAULT_IP_PORT,
        ip_password: str = constants.DEFAULT_IP_PASSWORD,
        panel_password: str = constants.DEFAULT_PANEL_PASSWORD,
        **kwargs,
    ) -> None:
        self.setup_config()
        self.setup_logging()

        self._areas: list[int] = areas or []
        self._zones: list[int] = zones or []
        self._outputs: list[int] = outputs or []
        self._remotes: list[int] = remotes or []
        self._remote_buttons: dict[int, list[str]] = {int(k): v for k, v in (remote_buttons or {}).items()}
        self._remote_buttons_timeout: int = remote_buttons_timeout
        self._ignored_troubles: list[str] = ignored_troubles or []

        self._serial_port: str | None = serial_port
        self._serial_baud: int = serial_baud
        self._ip_host: str | None = ip_host
        self._ip_port: int = ip_port
        self._ip_password: str = ip_password
        self._panel_password: str = panel_password

        self._paradox = None
        self._panel_task = None
        self._supervisor_task = asyncio.create_task(self._supervisor_loop())

        ps.subscribe(self.handle_paradox_property_change, "changes")

        self._properties = {}
        self._properties_time: dict[tuple[str, str | int | None], int] = {}
        self._type_properties_time: dict[str, int] = {}

        super().__init__(**kwargs)

    @staticmethod
    def setup_config() -> None:
        config.CONFIG_LOADED = True
        for k, v in config.DEFAULTS.items():
            if isinstance(v, tuple):
                v = v[0]

            setattr(config, k, v)

        config.SYNC_TIME = True
        encodings.register_encodings()

    @staticmethod
    def setup_logging() -> None:
        logging.getLogger("PAI").setLevel(logging.ERROR)
        logging.getLogger("PAI.paradox.lib.async_message_manager").setLevel(logging.CRITICAL)
        logging.getLogger("PAI.paradox.lib.handlers").setLevel(logging.CRITICAL)

    def make_paradox(self) -> Paradox:
        if self._serial_port:
            config.CONNECTION_TYPE = "Serial"
            config.SERIAL_PORT = self._serial_port
            config.SERIAL_BAUD = self._serial_baud
            config.IO_TIMEOUT = 10
            config.LOGGING_DUMP_PACKETS = True
            config.LOGGING_DUMP_MESSAGES = True

            self.debug("using serial connection on %s:%s", config.SERIAL_PORT, config.SERIAL_BAUD)
        else:  # IP connection, e.g. 192.168.1.2:10000:paradox
            config.CONNECTION_TYPE = "IP"
            config.IP_CONNECTION_HOST = self._ip_host
            config.IP_CONNECTION_PORT = self._ip_port
            config.IP_CONNECTION_PASSWORD = self._ip_password.encode()
            config.IP_INTERFACE_PASSWORD = self._ip_password.encode()

            self.debug("using IP connection on %s:%s", config.IP_CONNECTION_HOST, config.IP_CONNECTION_PORT)

        config.PASSWORD = self._panel_password.encode()

        return Paradox()

    def parse_labels(self) -> None:
        for area in self._paradox.storage.data["partition"].values():
            self.debug("detected area id=%s, label=%s", area["id"], json_utils.dumps(area["label"]))

        for zone in self._paradox.storage.data["zone"].values():
            self.debug("detected zone id=%s, label=%s", zone["id"], json_utils.dumps(zone["label"]))

        for output in self._paradox.storage.data["pgm"].values():
            self.debug("detected output id=%s, label=%s", output["id"], json_utils.dumps(output["label"]))

        for type_, entries in self._paradox.storage.data.items():
            for entry in entries.values():
                if "label" in entry:
                    self._properties.setdefault(type_, {}).setdefault(entry["id"], {})["label"] = entry["label"]

    async def connect(self) -> None:
        self.debug("connecting to panel")

        if not self._paradox:
            self._paradox = self.make_paradox()

        if not await self._paradox.full_connect():
            raise exceptions.ParadoxConnectError()

        self.debug("connected to panel")
        await self.handle_connected()

    async def make_port_args(self) -> list[dict[str, Any]]:
        from .area import AreaAlarmPort, AreaArmedPort
        from .misc import NowAlarmZone, WasAlarmZone
        from .output import OutputTamperPort, OutputTroublePort
        from .remote import AnyRemoteButtonPort, RemoteButtonPort
        from .system import SystemTroublePort
        from .zone import ZoneAlarmPort, ZoneOpenPort, ZoneTamperPort, ZoneTroublePort, ZoneWasInAlarmPort

        port_args = []
        port_args += [{"driver": AreaAlarmPort, "area": area} for area in self._areas]
        port_args += [{"driver": AreaArmedPort, "area": area} for area in self._areas]
        port_args += [{"driver": OutputTamperPort, "output": output} for output in self._outputs]
        port_args += [{"driver": OutputTroublePort, "output": output} for output in self._outputs]
        port_args += [{"driver": ZoneAlarmPort, "zone": zone} for zone in self._zones]
        port_args += [{"driver": ZoneWasInAlarmPort, "zone": zone} for zone in self._zones]
        port_args += [{"driver": ZoneOpenPort, "zone": zone} for zone in self._zones]
        port_args += [{"driver": ZoneTamperPort, "zone": zone} for zone in self._zones]
        port_args += [{"driver": ZoneTroublePort, "zone": zone} for zone in self._zones]
        port_args += [{"driver": SystemTroublePort, "ignored_troubles": self._ignored_troubles}]
        port_args += [{"driver": WasAlarmZone}]
        port_args += [{"driver": NowAlarmZone}]

        for remote in self._remotes:
            for button in self._remote_buttons.get(remote, []):
                port_args.append(
                    {
                        "driver": RemoteButtonPort,
                        "remote": remote,
                        "button": button,
                        "timeout": self._remote_buttons_timeout,
                    }
                )

        any_remote_buttons = self._remote_buttons.get(0, [])
        for button in any_remote_buttons:
            port_args.append(
                {
                    "driver": AnyRemoteButtonPort,
                    "remotes": self._remotes,
                    "button": button,
                    "timeout": self._remote_buttons_timeout,
                }
            )

        return port_args

    async def handle_connected(self) -> None:
        self._panel_task = asyncio.create_task(self._paradox.loop())

        self.parse_labels()
        await self.trigger_port_update()

    async def disconnect(self) -> None:
        if self._panel_task is None:
            return

        self.debug("disconnecting")
        try:
            await self._paradox.disconnect()
        except ConnectionError as e:
            # PAI may raise ConnectionError when disconnecting, so we catch it here and ignore it
            self.error("failed to disconnect from panel: %s", e, exc_info=True)

        self._paradox = None

        await self.trigger_port_update()

        try:
            await asyncio.wait_for(self._panel_task, timeout=10)
        except TimeoutError:
            self.error("timeout waiting for panel task end")
            self._panel_task.cancel()
        else:
            self.debug("disconnected")

        self._panel_task = None

    async def _supervisor_loop(self) -> None:
        connect_succeeded = False

        while True:
            try:
                connected = (
                    self._paradox
                    and self._paradox.connection
                    and self._paradox.connection.connected
                    and connect_succeeded
                )

                self.set_online(connected)

                if self.is_enabled() and not connected:
                    try:
                        await self.connect()
                        connect_succeeded = True
                    except Exception as e:
                        self.error("failed to connect: %s", e, exc_info=True)
                elif not self.is_enabled() and connected:
                    connect_succeeded = False

                    try:
                        await self.disconnect()
                    except Exception as e:
                        self.error("failed to disconnect: %s", e, exc_info=True)

                if self._paradox:
                    await self._update_properties()

                await asyncio.sleep(self.SUPERVISOR_LOOP_INTERVAL)
            except Exception as e:
                self.error("supervisor loop error: %s", e, exc_info=True)
                await asyncio.sleep(self.SUPERVISOR_LOOP_INTERVAL)
            except asyncio.CancelledError:
                self.debug("supervisor task cancelled")
                break

    async def handle_cleanup(self) -> None:
        await super().handle_cleanup()
        try:
            await self.disconnect()
        except ConnectionError:
            # We might already be disconnected or not yet connected
            pass
        if self._supervisor_task:
            self._supervisor_task.cancel()
            try:
                await self._supervisor_task
            except asyncio.CancelledError:
                pass

    async def handle_paradox_property_change(self, change: Any, update_ports: bool = True) -> None:
        from .paradoxport import ParadoxPort

        if not self._paradox:
            return

        now_ms = int(time.time() * 1000)
        info = self._paradox.storage.data[change.type].get(change.key)
        if info and ("id" in info):
            id_ = info["id"]
            self.debug(
                "property change: %s[%s].%s: %s -> %s",
                change.type,
                id_,
                change.property,
                json_utils.dumps(change.old_value, extra_types=json_utils.ExtraTypes.EXTENDED),
                json_utils.dumps(change.new_value, extra_types=json_utils.ExtraTypes.EXTENDED),
            )
            obj = self._properties.setdefault(change.type, {}).setdefault(id_, {})
            obj[change.property] = change.new_value
            obj["label"] = info["label"]
            self._properties_time[(change.type, id_)] = now_ms
        else:
            id_ = None
            self.debug(
                "property change: %s.%s: %s -> %s",
                change.type,
                change.property,
                json_utils.dumps(change.old_value, extra_types=json_utils.ExtraTypes.EXTENDED),
                json_utils.dumps(change.new_value, extra_types=json_utils.ExtraTypes.EXTENDED),
            )
            self._properties.setdefault(change.type, {})[change.property] = change.new_value
            self._properties_time[(change.type, None)] = now_ms

        self._type_properties_time[change.type] = now_ms

        for port in self.get_ports():
            pai_port = cast(ParadoxPort, port)

            try:
                pai_port.on_property_change(change.type, id_, change.property, change.old_value, change.new_value)
            except Exception as e:
                self.error("property change handler execution failed: %s", e, exc_info=True)

        if update_ports:
            await core_main.read_ports(self.get_ports())

    def get_property(self, type_: str, id_: str | int | None, name: str) -> Property | None:
        if type_ == "system":
            return self._properties.get(type_, {}).get(name)
        else:
            return self._properties.get(type_, {}).get(id_, {}).get(name)

    def get_properties(self, type_: str, id_: str | int | None) -> dict[str, Property]:
        if type_ == "system":
            return self._properties.get(type_, {})
        else:
            return self._properties.get(type_, {}).get(id_, {})

    def get_properties_time(self, type_: str, id_: str | int | None) -> int | None:
        """Return when a property of the given object last changed, in milliseconds."""

        return self._properties_time.get((type_, None if type_ == "system" else id_))

    def get_type_properties_time(self, type_: str) -> int | None:
        """Return when a property of any object of the given type last changed, in milliseconds."""

        return self._type_properties_time.get(type_)

    async def _update_properties(self) -> None:
        changes = []

        for type_, properties in self._properties.items():
            type_info = self._paradox.storage.data.get(type_)
            if type_info is None:
                continue
            if isinstance(next(iter(self._properties[type_].values())), dict):  # properties with id
                for id_, props in properties.items():
                    id_info = type_info.get(id_)
                    if id_info is None:
                        continue
                    for prop, old_value in props.items():
                        new_value = id_info[prop]
                        if old_value != new_value:
                            changes.append(
                                SimpleNamespace(
                                    type=type_,
                                    key=id_,
                                    property=prop,
                                    old_value=old_value,
                                    new_value=new_value,
                                )
                            )
            else:
                # Flatten properties without id
                new_properties = {}
                for props in type_info.values():
                    new_properties.update(props)

                for prop, old_value in properties.items():
                    new_value = new_properties.get(prop)
                    if new_value is None:
                        continue
                    if old_value != new_value:
                        changes.append(
                            SimpleNamespace(
                                type=type_,
                                key=None,
                                property=prop,
                                old_value=old_value,
                                new_value=new_value,
                            )
                        )

            for change in changes:
                await self.handle_paradox_property_change(change, update_ports=False)

    def get_areas(self) -> Iterator[int]:
        return iter(self._areas)

    def get_zones(self) -> Iterator[int]:
        return iter(self._zones)

    def get_outputs(self) -> Iterator[int]:
        return iter(self._outputs)

    def get_remotes(self) -> Iterator[int]:
        return iter(self._remotes)

    def get_remote_buttons(self) -> Mapping[int, list[str]]:
        return MappingProxyType(self._remote_buttons)

    async def set_area_armed_mode(self, area: int, armed_mode: str) -> None:
        self.debug("area %s: set armed mode to %s", area, armed_mode)
        if not await self._paradox.panel.control_partitions([area], armed_mode):
            raise exceptions.ParadoxCommandError("Failed to set area armed mode")

    async def set_zone_bypass(self, zone: int, bypass: bool) -> None:
        self.debug("zone %s: %s bypass", zone, ["clear", "set"][bypass])
        if not await self._paradox.panel.control_zones([zone], constants.ZONE_BYPASS_MAPPING[bypass]):
            raise exceptions.ParadoxCommandError("Failed to set zone bypass")

    async def set_output_action(self, output: int, action: str) -> None:
        self.debug("output %s: set action to %s", output, action)
        if not await self._paradox.panel.control_outputs([output], action):
            raise exceptions.ParadoxCommandError("Failed to set output action")
