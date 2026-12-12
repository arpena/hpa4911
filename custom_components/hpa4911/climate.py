"""Climate platform for Local BGH Smart."""
import logging
from typing import Any

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
    HVACAction,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import HPA4911Coordinator
from .entity import HPA4911Entity

_LOGGER = logging.getLogger(__name__)

# Local protocol mode mapping (matches cloud implementation)
HPA4911_TO_HA_MODE = {
    0: HVACMode.OFF,
    1: HVACMode.COOL,
    2: HVACMode.HEAT,
    3: HVACMode.DRY,
    4: HVACMode.FAN_ONLY,
    254: HVACMode.AUTO,
}

HA_TO_HPA4911_MODE = {v: k for k, v in HPA4911_TO_HA_MODE.items()}

# Fan mode mapping (matches cloud implementation)
HPA4911_TO_HA_FAN = {
    1: "low",
    2: "medium", 
    3: "high",
    254: "auto"
}

HA_TO_HPA4911_FAN = {v: k for k, v in HPA4911_TO_HA_FAN.items()}

# status subscriptions are maintained for 2 minutes by the device
from datetime import timedelta
SCAN_INTERVAL = timedelta(minutes=2)

async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up HPA4911 climate entities."""
    coordinator = config_entry.runtime_data
    mac = config_entry.data["mac"]
    
    # Create climate entity
    async_add_entities([HPA4911Climate(coordinator, mac)])
    _LOGGER.debug("HPA4911 climate entity setup completed for %s", config_entry.data["name"])

class HPA4911Climate(HPA4911Entity, ClimateEntity):
    """HPA4911 climate entity."""
    
    def __init__(self, coordinator: HPA4911Coordinator, mac: str) -> None:
        """Initialize the climate entity."""
        super().__init__(coordinator, mac)
        
        self._attr_name = None  # Use device name
        self._attr_unique_id = f"{mac}_climate"
        
        # Initialize state attributes
        self._attr_current_temperature = None
        self._attr_target_temperature = None
        self._attr_hvac_mode = HVACMode.OFF
        self._attr_hvac_action = HVACAction.OFF
        self._attr_fan_mode = "auto"
        
        # Supported features
        # NOTE: swing is intentionally NOT exposed. The HPA4911 UDP protocol
        # does not report the swing state (the status packet's flags byte stays
        # 0x00 even when the louver is physically moving, toggled from the
        # remote), and no UDP command was found that toggles it. Advertising
        # swing support would show a state that does not reflect the device.
        # See PR notes for the protocol tests backing this decision.
        self._attr_supported_features = (
            ClimateEntityFeature.TARGET_TEMPERATURE |
            ClimateEntityFeature.FAN_MODE
        )
        
        self._attr_hvac_modes = [
            HVACMode.OFF,
            HVACMode.COOL,
            HVACMode.HEAT,
            HVACMode.DRY,
            HVACMode.FAN_ONLY,
            HVACMode.AUTO,
        ]
        
        self._attr_fan_modes = ["low", "medium", "high", "auto"]
        self._attr_temperature_unit = UnitOfTemperature.CELSIUS
        self._attr_min_temp = 16
        self._attr_max_temp = 30
        self._attr_target_temperature_step = 1
    
    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        device_data = self.coordinator.get_device_data(self.mac)
        if not device_data:
            return
            
        hvac_status = device_data.get("hvac_status")
        if hvac_status:
            # The IR module has no ambient sensor of its own: the AC transmits
            # room temperature over IR. When no valid reading was received the
            # firmware reports a -51.0C placeholder; show unknown instead.
            if hvac_status.measured_temp is not None and -10 <= hvac_status.measured_temp <= 50:
                self._attr_current_temperature = hvac_status.measured_temp
            else:
                self._attr_current_temperature = None
            self._attr_target_temperature = hvac_status.desired_temp
            self._attr_hvac_mode = HPA4911_TO_HA_MODE.get(hvac_status.mode, HVACMode.OFF)
            
            # Determine HVAC action
            if hvac_status.mode == 0:
                self._attr_hvac_action = HVACAction.OFF
            elif hvac_status.mode == 1:  # Cool
                self._attr_hvac_action = HVACAction.COOLING
            elif hvac_status.mode == 2:  # Heat
                self._attr_hvac_action = HVACAction.HEATING
            elif hvac_status.mode == 3:  # Dry
                self._attr_hvac_action = HVACAction.DRYING
            elif hvac_status.mode == 4:  # Fan
                self._attr_hvac_action = HVACAction.FAN
            elif hvac_status.mode == 254:  # Auto
                self._attr_hvac_action = HVACAction.HEATING if hvac_status.desired_temp > hvac_status.measured_temp else HVACAction.COOLING
            else:
                self._attr_hvac_action = HVACAction.IDLE
            
            # Update fan mode
            self._attr_fan_mode = HPA4911_TO_HA_FAN.get(hvac_status.fan_mode, "auto")
            
            # Swing state is not reported by the UDP protocol (flags byte
            # stays 0x00 even with the louver moving); nothing to update.
        
        super()._handle_coordinator_update()
    
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target hvac mode."""
        if hvac_mode in HA_TO_HPA4911_MODE:
            mode = HA_TO_HPA4911_MODE[hvac_mode]
            await self.coordinator.async_set_hvac_mode(self.mac, mode)
    
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature."""
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is not None:
            # Use complete HVAC command with current mode and fan settings
            current_mode = HA_TO_HPA4911_MODE.get(self._attr_hvac_mode, 1)
            current_fan = HA_TO_HPA4911_FAN.get(self._attr_fan_mode, 1)
            
            await self.coordinator.async_set_hvac_with_swing(
                self.mac,
                current_mode,
                current_fan, 
                float(temperature),
                False,  # horizontal_swing
                False,  # vertical_swing
            )
    
    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set new fan mode."""
        if fan_mode in HA_TO_HPA4911_FAN:
            # Use current mode and temperature, only change fan
            current_mode = HA_TO_HPA4911_MODE.get(self._attr_hvac_mode, 1)
            current_temp = self._attr_target_temperature or 24
            
            await self.coordinator.async_set_hvac_full(
                self.mac,
                current_mode,
                HA_TO_HPA4911_FAN[fan_mode],
                0,  # flags
                float(current_temp),
            )
    
    async def async_set_swing_mode(self, swing_mode: str) -> None:
        """Set swing mode.

        Swing is not exposed (see __init__): the protocol does not report the
        louver state and no UDP command toggles it. Kept as a no-op with a
        warning in case HA calls it from a restored state.
        """
        _LOGGER.warning(
            "Swing control is not supported by the HPA4911 UDP protocol "
            "(swing_mode=%s ignored)", swing_mode
        )