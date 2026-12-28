from abc import ABCMeta

from qtoggleserver.core.typing import NullablePortValue

from .paradoxport import ParadoxPort


class NowAlarmZone(ParadoxPort, metaclass=ABCMeta):
    TYPE = "number"
    WRITABLE = False
    ID = "now_alarm_zone"

    async def attr_get_default_display_name(self) -> str:
        return "Now In Alarm Zone"

    async def read_value(self) -> NullablePortValue:
        paradox_alarm = self.get_peripheral()
        for zone in paradox_alarm.get_zones():
            if paradox_alarm.get_property("zone", zone, "alarm"):
                return zone

        return 0

    def get_read_value_time(self) -> int | None:
        return self.get_peripheral().get_type_properties_time("zone")


class WasAlarmZone(ParadoxPort, metaclass=ABCMeta):
    TYPE = "number"
    WRITABLE = False
    ID = "was_alarm_zone"

    async def attr_get_default_display_name(self) -> str:
        return "Was In Alarm Zone"

    async def read_value(self) -> NullablePortValue:
        paradox_alarm = self.get_peripheral()
        for zone in paradox_alarm.get_zones():
            if paradox_alarm.get_property("zone", zone, "was_in_alarm"):
                return zone

        return 0

    def get_read_value_time(self) -> int | None:
        return self.get_peripheral().get_type_properties_time("zone")
