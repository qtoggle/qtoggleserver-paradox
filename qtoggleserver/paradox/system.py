from abc import ABCMeta

from qtoggleserver.core.typing import NullablePortValue

from .paradoxport import ParadoxPort
from .typing import Property


class SystemPort(ParadoxPort, metaclass=ABCMeta):
    def make_id(self) -> str:
        return f"system.{self.ID}"

    def get_property(self, name: str) -> Property:
        return self.get_peripheral().get_property("system", None, name)

    def get_properties(self) -> dict[str, Property]:
        return self.get_peripheral().get_properties("system", None)

    def get_read_value_time(self) -> int | None:
        return self.get_peripheral().get_properties_time("system", None)


# The panel properties of each trouble that can be ignored, for all kinds of panels
IGNORABLE_TROUBLES = {
    "battery": {"low_battery_trouble", "battery_failure_trouble"},
    "bell": {"bell_output_disconnected_trouble", "bell_absent_trouble"},
}

# These only tell that there is a trouble of some kind, which has a property of its own
GENERAL_TROUBLES = {"trouble", "power_trouble", "bell_trouble", "system_trouble"}


class SystemTroublePort(SystemPort):
    TYPE = "boolean"
    WRITABLE = False
    DISPLAY_NAME = "System Trouble"

    ID = "trouble"

    def __init__(self, *, ignored_troubles: list[str], **kwargs) -> None:
        self._ignored_troubles: list[str] = ignored_troubles

        super().__init__(**kwargs)

    async def read_value(self) -> NullablePortValue:
        value = self.get_property("trouble")
        if not value or not self._ignored_troubles:
            return value

        # All flags of the panel itself are troubles; its other properties are numbers and dates
        troubles = {name for name, on in self.get_properties().items() if on is True}
        ignored = {name for trouble in self._ignored_troubles for name in IGNORABLE_TROUBLES[trouble]}
        if troubles & ignored:
            troubles -= ignored | GENERAL_TROUBLES

        return bool(troubles)
