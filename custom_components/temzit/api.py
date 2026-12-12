"""Temzit API Client."""
from __future__ import annotations

import asyncio
import logging

from .const import DEFAULT_FLOW_COEFFICIENT
from .failures import decode_failures

_LOGGER = logging.getLogger(__name__)

PACKET_SIZE = 64
# WiFiControl RecvPacketType: DATA0 / DATA1 are state, SETTINGS is the config block.
STATE_PACKET_TYPES = frozenset({0x00, 0x01})
SETTINGS_PACKET_TYPE = 0x02
# WiFiControl SendPacketType.CHANGE_ONE_SETTING.
CHANGE_ONE_SETTING = 0x32


def packet_checksum_ok(data: bytes) -> bool:
    """Return True if the packet matches the WiFiControl checksum.

    SimpleClient.getData sums bytes 0..61 and compares that sum with the
    little-endian word at bytes 62..63.
    """
    if len(data) != PACKET_SIZE:
        return False
    calculated = sum(data[:62])
    received = data[62] | (data[63] << 8)
    return calculated == received


def change_one_setting_packet(param: int, value: int) -> bytes:
    """Build WiFiControl CHANGE_ONE_SETTING (0x32), 8 bytes.

    Layout: command, 0, 0, parameter index, 0, value, 0, checksum.
    Checksum is the low byte of the sum of the first 7 bytes.
    """
    if isinstance(param, bool) or not isinstance(param, int) or not 0 <= param <= 255:
        raise ValueError(f"Setting index must be 0..255, got {param!r}")
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 255:
        raise ValueError(f"Setting value must be 0..255, got {value!r}")
    packet = bytearray(8)
    packet[0] = CHANGE_ONE_SETTING
    packet[3] = param
    packet[5] = value
    packet[7] = sum(packet[:7]) & 0xFF
    return bytes(packet)


class TemzitApiClientError(Exception):
    """Exception to indicate a general API error."""


class TemzitApiClientCommunicationError(
    TemzitApiClientError
):
    """Exception to indicate a communication error."""


class TemzitApiClientAuthenticationError(
    TemzitApiClientError
):
    """Exception to indicate an authentication error."""



class TemzitApiClient:
    def __init__(
        self,
        ip,
        flow_coefficient: float = DEFAULT_FLOW_COEFFICIENT,
    ) -> None:
        self.ip = ip
        self.port = 333
        self.flow_coefficient = flow_coefficient

    async def _read_valid_packet(
        self,
        reader: asyncio.StreamReader,
        expected_types: frozenset[int],
        timeout: float = 5.0,
        allow_empty: bool = False,
    ) -> bytes | None:
        """Read a 64-byte frame of an expected type with a valid checksum.

        Frames with a bad checksum or a different type are skipped. The pump
        can answer with a leftover state, settings, schedule or Wi-Fi packet.
        """
        deadline = asyncio.get_running_loop().time() + timeout
        received_any = False
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            try:
                data = await asyncio.wait_for(
                    reader.readexactly(PACKET_SIZE),
                    timeout=remaining,
                )
            except asyncio.TimeoutError:
                break
            except asyncio.IncompleteReadError as err:
                if err.partial:
                    received_any = True
                break

            received_any = True
            if not packet_checksum_ok(data):
                _LOGGER.debug(
                    "Ignoring packet with bad checksum, type=0x%02X, sum=%s, crc=%s",
                    data[0],
                    sum(data[:62]),
                    data[62] | (data[63] << 8),
                )
                continue
            if data[0] not in expected_types:
                _LOGGER.debug(
                    "Ignoring packet type 0x%02X, expected %s",
                    data[0],
                    ", ".join(f"0x{item:02X}" for item in sorted(expected_types)),
                )
                continue
            _LOGGER.debug("Accepted packet type 0x%02X", data[0])
            return data

        if allow_empty and not received_any:
            return None
        expected = ", ".join(f"0x{item:02X}" for item in sorted(expected_types))
        raise TemzitApiClientCommunicationError(
            f"No valid packet with checksum (expected type {expected})"
        )

    async def _request(
        self,
        payload: bytes,
        expected_types: frozenset[int],
        *,
        allow_empty: bool = False,
    ) -> bytes | None:
        """Send one command and return the first valid response frame."""
        writer = None
        try:
            _LOGGER.debug("Connecting to %s:%s", self.ip, self.port)
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host=self.ip, port=self.port),
                timeout=5.0,
            )
            writer.write(payload)
            await writer.drain()
            return await self._read_valid_packet(
                reader,
                expected_types,
                allow_empty=allow_empty,
            )
        except TemzitApiClientCommunicationError:
            raise
        except (ConnectionError, OSError) as exception:
            raise TemzitApiClientCommunicationError(
                f"Error connecting to {self.ip}:{self.port}: {exception}"
            ) from exception
        except asyncio.TimeoutError as exception:
            raise TemzitApiClientCommunicationError(
                f"Timeout connecting to {self.ip}:{self.port}"
            ) from exception
        except Exception as exception:
            _LOGGER.exception(
                "Unexpected error talking to %s:%s: %s", self.ip, self.port, exception
            )
            raise TemzitApiClientCommunicationError(
                f"Unexpected error: {exception}"
            ) from exception
        finally:
            if writer:
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:
                    pass

    async def fetch_data(self) -> "temzit_state":
        """Fetch current state from the heat pump."""
        data = await self._request(b"\x30\x00", STATE_PACKET_TYPES)
        if data is None:
            raise TemzitApiClientCommunicationError("Empty response from device")
        _LOGGER.debug("Successfully fetched data from %s:%s", self.ip, self.port)
        return temzit_state(data, flow_coefficient=self.flow_coefficient)

    async def fetch_settings(self) -> "temzit_settings":
        """Fetch settings from the heat pump."""
        data = await self._request(
            b"\x34\x00",
            frozenset({SETTINGS_PACKET_TYPE}),
        )
        if data is None:
            raise TemzitApiClientCommunicationError("Empty settings response")
        return temzit_settings(data)

    async def _send_payload(
        self,
        payload: bytes,
        description: str,
        max_retries: int = 3,
        retry_delay: float = 2.0,
    ) -> None:
        """Send one command and accept a state frame as the acknowledgement."""
        last_exception = None
        for attempt in range(1, max_retries + 1):
            try:
                _LOGGER.debug(
                    "Attempt %d/%d: %s to %s:%s: %s",
                    attempt,
                    max_retries,
                    description,
                    self.ip,
                    self.port,
                    payload.hex(),
                )
                response = await self._request(
                    payload,
                    STATE_PACKET_TYPES,
                    allow_empty=True,
                )
                if response is None:
                    _LOGGER.warning(
                        "No response from device after %s, it may still have been applied",
                        description,
                    )
                    return
                _LOGGER.info(
                    "%s applied at %s:%s (attempt %d/%d), response type 0x%02X",
                    description,
                    self.ip,
                    self.port,
                    attempt,
                    max_retries,
                    response[0],
                )
                return
            except TemzitApiClientCommunicationError as exception:
                last_exception = exception
                _LOGGER.warning(
                    "Error sending %s to %s:%s (attempt %d/%d): %s",
                    description,
                    self.ip,
                    self.port,
                    attempt,
                    max_retries,
                    exception,
                )
                if attempt < max_retries:
                    await asyncio.sleep(retry_delay)
                    continue
                raise
            except Exception as exception:
                last_exception = exception
                _LOGGER.exception(
                    "Unexpected error sending %s (attempt %d/%d)",
                    description,
                    attempt,
                    max_retries,
                )
                if attempt < max_retries:
                    await asyncio.sleep(retry_delay)
                    continue
                raise TemzitApiClientCommunicationError(
                    f"Unexpected error after {max_retries} attempts: {exception}"
                ) from exception

        if last_exception:
            raise TemzitApiClientCommunicationError(
                f"Failed to send {description} after {max_retries} attempts"
            ) from last_exception

    async def _send_one_setting(self, param: int, value: int) -> None:
        """Change a single settings byte. Other settings stay on the device."""
        packet = change_one_setting_packet(param, value)
        await self._send_payload(packet, f"setting {param}={value}")

    async def _send_settings(self, settings: "temzit_settings") -> None:
        """Send the whole 26-byte settings block (WiFiControl SEND_SETTINGS, 0x35)."""
        settings_bytes = settings.to_bytes()
        if len(settings_bytes) != 32:
            raise ValueError(
                f"Invalid settings packet length: {len(settings_bytes)} (expected 32)"
            )
        await self._send_payload(settings_bytes, "settings block")

    async def set_target_temperature(self, temperature: float) -> None:
        """Set target water temperature (settings byte 2, degrees Celsius)."""
        temp_int = int(round(temperature))
        if not 0 <= temp_int <= 50:
            raise ValueError(f"Temperature must be between 0 and 50°C, got {temperature}")
        _LOGGER.info("Setting target heating temperature to %d°C", temp_int)
        await self._send_one_setting(2, temp_int)

    async def set_target_hotwater_temperature(self, temperature: float) -> None:
        """Set target hot water temperature (settings byte 7, degrees Celsius)."""
        temp_int = int(round(temperature))
        if not 0 <= temp_int <= 60:
            raise ValueError(
                f"Hot water temperature must be between 0 and 60°C, got {temperature}"
            )
        _LOGGER.info("Setting target hot water temperature to %d°C", temp_int)
        await self._send_one_setting(7, temp_int)

    async def set_operation_mode(self, mode: int) -> None:
        """Set the operating mode in settings byte 0.

        WiFiControl list: 0 stop, 1 heat, 2 fast heat, 3 heater only, 4 cool.
        """
        if isinstance(mode, bool) or not isinstance(mode, int) or not 0 <= mode <= 4:
            raise ValueError(
                "Operation mode must be 0..4 "
                "(stop, heat, fast heat, heater only, cool), "
                f"got {mode!r}"
            )
        _LOGGER.info("Setting operation mode to %s", mode)
        await self._send_one_setting(0, mode)

    async def set_compressor_power_limit(self, index: int) -> None:
        """Set compressor power limit.

        WiFiControl stores the KKBlimit list index in settings byte 9:
        0 is no limit, 1 is 10%, ..., 9 is 90%.
        """
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index <= 9:
            raise ValueError(
                "Compressor power limit index must be 0 (no limit) or 1..9 (10%..90%), "
                f"got {index!r}"
            )
        label = "no limit" if index == 0 else f"{index * 10}%"
        _LOGGER.info("Setting compressor power limit to %s", label)
        await self._send_one_setting(9, index)

class temzit_state:
    def __init__(
        self,
        data,
        flow_coefficient: float = DEFAULT_FLOW_COEFFICIENT,
    ) -> None:
        self.data = data[2:]
        self.flow_coefficient = flow_coefficient

    @property
    def state(self) -> int:
        return self.convert(0, 2)

    @property
    def schedule(self) -> int:
        return self.convert(2, 4)

    @property
    def outdoor_temp(self) -> float:
        return self.convert(4, 6) / 10

    @property
    def indoor_temp(self) -> float:
        return self.convert(6, 8) / 10

    @property
    def hotwater_temp(self) -> float:
        return self.convert(16, 18) / 10

    @property
    def supply_temp(self) -> float:
        return self.convert(8, 10) / 10

    @property
    def return_temp(self) -> float:
        return self.convert(10, 12) / 10

    @property
    def consumption(self) -> float:
        """Power consumption in W (Pin).
        
        Java: Pin = getWord(bArr, 30) / 10.0f
        Since we do data[2:], offset 30 in full packet = offset 28 in self.data
        """
        # Java: Pin = getWord(bArr, 30) / 10.0f
        # bArr[30,31] in full packet = data[28,29] after data[2:]
        return self.convert(28, 30) / 10

    @property
    def target_indoor_temp(self) -> float:
        """Target indoor temperature (TroomSet) from ACTUAL_STATE packet.
        
        Java: TroomSet = bArr[51] & 255
        Since we do data[2:], offset 51 in full packet = offset 49 in self.data
        """
        # bArr[51] in full packet = data[49] after data[2:]
        if len(self.data) > 49:
            return float(self.data[49])
        return 0.0

    @property
    def target_water_temp(self) -> float:
        """Target water temperature (TwaterSet) from ACTUAL_STATE packet.
        
        Java: TwaterSet = bArr[52] & 255
        Since we do data[2:], offset 52 in full packet = offset 50 in self.data
        """
        # bArr[52] in full packet = data[50] after data[2:]
        if len(self.data) > 50:
            return float(self.data[50])
        return 0.0

    @property
    def target_hotwater_temp(self) -> float:
        """Target hot water temperature (TgvsSet) from ACTUAL_STATE packet.
        
        Java: TgvsSet = bArr[53] & 255
        Since we do data[2:], offset 53 in full packet = offset 51 in self.data
        """
        # bArr[53] in full packet = data[51] after data[2:]
        if len(self.data) > 51:
            return float(self.data[51])
        return 0.0

    @property
    def heat_power(self) -> float:
        """Calculate output power in kW (from C#: OutputPower = (OutHeatT - InHeatT) * 4200 * LiquidSpeed / 60 / 1000)."""
        if self.flow == 0:
            return 0.0
        # LiquidSpeed is already in L/min, so formula is: (OutHeatT - InHeatT) * 4200 * LiquidSpeed / 60 / 1000
        return (self.supply_temp - self.return_temp) * 4200 * self.flow / 60 / 1000

    @property
    def flow(self) -> float:
        """Liquid speed in L/min.
        
        Java: Flow = getWord(bArr, 20) & 255
        Since we do data[2:], offset 20 in full packet = offset 18 in self.data
        Java takes only low byte, so we need to extract byte 18 (not 16-bit word).
        Scale with the configurable empirical coefficient (default 4.2).
        """
        # Java: Flow = getWord(bArr, 20) & 255 - takes only low byte
        # bArr[20] in full packet = data[18] after data[2:]
        if len(self.data) > 18:
            flow_raw = self.data[18] & 0xFF
            return flow_raw * self.flow_coefficient
        return 0.0

    @property
    def error(self) -> int:
        """Error code (Failures).
        
        Java: Failures = getWord(bArr, 32)
        Since we do data[2:], offset 32 in full packet = offset 30 in self.data
        """
        # Java: Failures = getWord(bArr, 32) stored as long; treat as unsigned bitmask.
        # bArr[32,33] in full packet = data[30,31] after data[2:]
        if len(self.data) < 32:
            return 0
        return int.from_bytes(self.data[30:32], byteorder="little", signed=False)

    @property
    def error_details(self) -> dict:
        """Decoded Failures bitmask from the WiFiControl app."""
        return decode_failures(self.error)

    @property
    def compressor1(self) -> int:
        """Compressor 1 frequency in Hz.
        
        Java: CompFreq = getWord(bArr, 24) & 255
        Since we do data[2:], offset 24 in full packet = offset 22 in self.data
        Java takes only low byte from 16-bit word
        """
        # Java: CompFreq = getWord(bArr, 24) & 255 - takes only low byte
        # bArr[24] in full packet = data[22] after data[2:]
        if len(self.data) > 22:
            return self.data[22] & 0xFF
        return 0

    @property
    def main_heater_is_on(self) -> bool:
        """Main heater (TEN) state.
        
        Protocol: Состояние ТЭНа at offset 24 (16-bit)
        Since we do data[2:], offset 24 in full packet = offset 22 in self.data
        """
        # bArr[24,25] in full packet = data[22,23] after data[2:]
        return self.convert(22, 24) > 0

    @property
    def boiler_heater_is_on(self) -> bool:
        """Boiler heater state.
        
        Protocol: Состояние нагревателя в БКН at offset 26 (16-bit)
        Since we do data[2:], offset 26 in full packet = offset 24 in self.data
        """
        # bArr[26,27] in full packet = data[24,25] after data[2:]
        return self.convert(24, 26) > 0

    @property
    def cop(self) -> float | None:
        """Coefficient of Performance (from C#: COP = InputPower == 0 ? null : OutputPower / InputPower)."""
        if self.consumption == 0:
            return None
        return self.heat_power / self.consumption

    def convert(self, s: int, e: int) -> int:
        return int.from_bytes(self.data[s:e], byteorder="little", signed=True)


class temzit_settings:
    def __init__(self, data) -> None:
        # Store full response including command byte
        self.raw_data = data
        # CONFIG_MAIN response: 0x02 | settings 30 bytes | reserve 31 bytes | CS 2 bytes
        # Java unpackData: for SETTINGS (0x02), extracts bytes 2-31 (30 bytes) into config string
        # Java sendPacket: for SEND_SETTINGS (0x35), uses only first 26 bytes from config
        if len(data) > 32:
            # Extract settings array: bytes 2-31 (30 bytes total)
            # But we'll only use first 26 bytes for sending (as Java does)
            full_settings = bytearray(data[2:32])  # bytes 2-31 (30 bytes)
            self.data = bytearray(full_settings[0:26])  # Only first 26 bytes for sending
        elif len(data) > 2:
            # Fallback: if response is shorter, take what we can
            available = min(26, len(data) - 2)
            self.data = bytearray(data[2:2+available])
            # Pad with zeros if needed
            if len(self.data) < 26:
                self.data.extend(bytearray(26 - len(self.data)))
        else:
            self.data = bytearray(26)  # Default: 26 zero bytes

    def convert(self, s: int, e: int) -> int:
        """Convert bytes to integer (for reading from response)."""
        return int.from_bytes(self.data[s:e], byteorder="little", signed=True)
    
    @property
    def mode(self) -> int:
        """Operating mode from settings byte 0."""
        return self.data[0] & 0xFF

    @property
    def compressor_limit_index(self) -> int:
        """KKBlimit index from settings byte 9. 0 means no limit."""
        return self.data[9] & 0xFF

    def set_byte(self, offset: int, value: int) -> None:
        """Set a single byte at offset (0-25 for settings array).
        
        Based on Java implementation, settings array is 26 bytes.
        """
        if 0 <= offset < 26:
            self.data[offset] = value & 0xFF
        else:
            raise ValueError(f"Offset {offset} out of range (0-25)")
    
    def set_short(self, offset: int, value: int) -> None:
        """Set a 16-bit signed integer at offset (little-endian)."""
        if 0 <= offset < 25:  # Need 2 bytes, so max offset is 25
            value_bytes = int.to_bytes(value, 2, byteorder="little", signed=True)
            self.data[offset:offset+2] = value_bytes
        else:
            raise ValueError(f"Offset {offset} out of range (0-24 for 16-bit value)")
    
    def to_bytes(self) -> bytes:
        """Convert settings to bytes for sending according to Java implementation.
        
        Java SimpleClient.sendPacket() for SEND_SETTINGS (0x35):
        - bArr[0] = 0x35 (command)
        - bArr[1] = 26 (data length)
        - bArr[2..27] = settings data (26 bytes)
        - bArr[28..30] = 0 (reserved, but not used in Java)
        - bArr[31] = checksum (CalcCRC calculates sum of bytes 0-30, writes to 31)
        Total: 32 bytes
        
        CalcCRC: sum of bytes 0 to i-1, write to byte i
        """
        # Build packet according to Java implementation
        packet = bytearray(32)
        packet[0] = 0x35  # Command SEND_SETTINGS
        packet[1] = 26    # Data length
        # Copy 26 bytes of settings data
        packet[2:28] = self.data[0:26]
        # Bytes 28-30 are zero (already initialized)
        # Calculate checksum: sum of bytes 0-30, write to byte 31
        checksum = sum(packet[0:31]) & 0xFF
        packet[31] = checksum
        
        _LOGGER.debug("Sending CFG packet (Java format): cmd=0x%02X, len=0x%02X, data_len=%d, checksum=0x%02X", 
                    0x35, 26, len(self.data), checksum)
        _LOGGER.debug("Packet hex: %s", packet.hex())
        
        return bytes(packet)
