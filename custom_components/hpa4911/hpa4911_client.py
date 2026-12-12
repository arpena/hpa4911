#!/usr/bin/env python3
"""
Async HPA4911 UDP Client
"""

import asyncio
import struct
from typing import Optional, Callable
from dataclasses import dataclass

@dataclass
class HVACStatus:
    mode: int  # 1=Cool, 2=Heat, 3=Dry, 4=Fan, 254=Auto
    fan_mode: int
    flags: int
    measured_temp: float  # Current room temperature
    desired_temp: float   # Target temperature
    timer_on_minutes: int
    timer_off_minutes: int

@dataclass
class DeviceStatus:
    rssi: Optional[int] = None
    battery_level: Optional[int] = None
    ir_mac_address: Optional[str] = None
    firmware: Optional[str] = None
    firmware_info: Optional[str] = None

@dataclass
class DeviceResponse:
    command_id: int
    payload: bytes = b''
    hvac_status: Optional[HVACStatus] = None
    device_status: Optional[DeviceStatus] = None

class HPA4911AsyncClient:
    """Async UDP client for HPA4911 devices"""
    
    PORT_SERVER = 20911
    PORT_CLIENT = 20910
    BROADCAST_IP = "255.255.255.255"
    
    def __init__(self):
        self.transport = None
        self.protocol = None
        self.sequence = 0
        self._climate_callback: Optional[Callable] = None
        self._sensor_callback: Optional[Callable] = None
        
        # Set up logger
        import logging
        self._logger = logging.getLogger(__name__)
    
    def set_climate_callback(self, callback: Callable):
        """Set callback for status updates"""
        self._climate_callback = callback
        
    def set_sensor_callback(self, callback: Callable):
        """Set callback for device info updates"""
        self._sensor_callback = callback
    
    async def connect(self):
        """Connect using asyncio UDP"""
        # We need to bind to server port, if not the integration will not receive all updates
        loop = asyncio.get_running_loop()
        
        # Log network interface information (helpful for Docker debugging)
        try:
            import socket
            hostname = socket.gethostname()
            local_ip = socket.gethostbyname(hostname)
            self._logger.debug("Network info - Hostname: %s, Local IP: %s", hostname, local_ip)
        except Exception as e:
            self._logger.debug("Could not determine network info: %s", e)
        
        try:
            self._logger.debug("Attempting to bind UDP socket to 0.0.0.0:%s", self.PORT_SERVER)
            # Pre-create the socket with SO_REUSEADDR + SO_REUSEPORT so the bind
            # succeeds even when another listener (e.g. a legacy integration) is
            # already bound to port 20911 with SO_REUSEADDR only.
            import socket as _socket
            sock = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
            sock.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
            sock.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEPORT, 1)
            sock.setsockopt(_socket.SOL_SOCKET, _socket.SO_BROADCAST, 1)
            sock.bind(("0.0.0.0", self.PORT_SERVER))
            sock.setblocking(False)
            # allow_broadcast is not valid with sock=; the flag is already set
            self.transport, self.protocol = await loop.create_datagram_endpoint(
                lambda: UDPProtocol(self._handle_response),
                sock=sock
            )
            sock = self.transport.get_extra_info('socket')
            self._logger.info("UDP client connected on port %s, socket: %s", self.PORT_SERVER, sock.getsockname())
            
            # Log socket options (helpful for debugging)
            try:
                import socket as sock_module
                so_broadcast = sock.getsockopt(sock_module.SOL_SOCKET, sock_module.SO_BROADCAST)
                so_reuseaddr = sock.getsockopt(sock_module.SOL_SOCKET, sock_module.SO_REUSEADDR)
                self._logger.debug("Socket options - SO_BROADCAST: %s, SO_REUSEADDR: %s", so_broadcast, so_reuseaddr)
            except Exception as e:
                self._logger.debug("Could not read socket options: %s", e)
                
        except OSError as e:
            self._logger.error("Failed to bind to port %s: %s", self.PORT_SERVER, e)
            raise

    def _handle_response(self, response: DeviceResponse, addr: str):
        """Handle decoded response"""
        if response.hvac_status and self._climate_callback:
            self._climate_callback(response.hvac_status, addr)
        elif response.device_status and self._sensor_callback:
            self._sensor_callback(response.device_status, addr)
    
    def _create_header(self, dest_mac: bytes, cmd_id: int, src_endpoint: int = 0, dest_endpoint: int = 0) -> bytes:
        """Create 17-byte UDP packet header"""
        header = bytearray(17)
        header[0] = 0  # Protocol version
        header[1:7] = b'\x00\x00\x00\x00\x00\x00'  # Source MAC
        header[7:13] = dest_mac  # Destination MAC
        header[13] = self.sequence  # Sequence number
        header[14] = src_endpoint  # Source endpoint
        header[15] = dest_endpoint  # Destination endpoint
        header[16] = cmd_id  # Command ID
        # add 1 to sequence number for next packet
        self.sequence = (self.sequence + 1) % 256
        return bytes(header)
    
    async def subscribe_hvac_status(self, device_mac: str, device_ip: str = None):
        """Request HVAC status from device"""
        if not self.transport:
            await self.connect()
        
        mac_bytes = bytes.fromhex(device_mac.replace(':', ''))
        target_ip = device_ip or self.BROADCAST_IP
        
        self._logger.debug("Subscribing to HVAC status: MAC=%s, IP=%s", device_mac, target_ip)
        
        # Step 1: Send JOIN command Subscribe
        join_header = self._create_header(mac_bytes, 161)  # CMD_JOIN
        join_data = bytes([12])  # JOIN subcommand 12 subscribe
        join_packet = join_header + join_data
        self._logger.debug("Sending JOIN subscribe packet to %s:%s, Packet=%s", target_ip, self.PORT_CLIENT, join_packet.hex())
        self.transport.sendto(join_packet, (target_ip, self.PORT_CLIENT))
        
        # Step 2: Poll HVAC endpoint for status
        broadcast_mac = b'\xff\xff\xff\xff\xff\xff'
        poll_header = self._create_header(broadcast_mac, 228, dest_endpoint=1)  # CMD_POLL to endpoint 1
        self._logger.debug("Sending POLL packet to %s:%s, Packet=%s", target_ip, self.PORT_CLIENT, poll_header.hex())
        self.transport.sendto(poll_header, (target_ip, self.PORT_CLIENT))

    async def trigger_hvac_status(self, device_mac: str, device_ip: str = None):
        """Trigger immediate HVAC status update (alias for subscribe_hvac_status)"""
        await self.subscribe_hvac_status(device_mac, device_ip)

    async def request_device_info(self, device_ip: str = None):
        """Send Join Enumerate request to get device firmware info"""
        if not self.transport:
            await self.connect()
        
        broadcast_mac = b'\xff\xff\xff\xff\xff\xff'
        target_ip = device_ip or self.BROADCAST_IP
        
        # Step 1: Send JOIN command Enumerate All
        join_header = self._create_header(broadcast_mac, 161)  # CMD_JOIN
        join_data = bytes([4])  # JOIN subcommand enumerate all
        join_packet = join_header + join_data
        self.transport.sendto(join_packet, (target_ip, self.PORT_CLIENT))

        # Step 2: Poll HVAC endpoint for status
        poll_header = self._create_header(broadcast_mac, 228, dest_endpoint=1)  # CMD_POLL to endpoint 1
        self.transport.sendto(poll_header, (target_ip, self.PORT_CLIENT))
    
    async def request_battery_status(self, device_mac: str, device_ip: str = None):
        """Request HPA4911 battery and signal status"""
        if not self.transport:
            await self.connect()
        
        mac_bytes = bytes.fromhex(device_mac.replace(':', ''))
        target_ip = device_ip or self.BROADCAST_IP
        
        # Step 1: Send CUSTOM command STATUS REQUEST
        header = self._create_header(mac_bytes, 162)  # CMD_CUSTOM
        packet = header + bytes([92])  # CUSTOM_STATUS_REQUEST
        self.transport.sendto(packet, (target_ip, self.PORT_CLIENT))
        
        # Step 2: Poll HVAC endpoint for status
        broadcast_mac = b'\xff\xff\xff\xff\xff\xff'
        poll_header = self._create_header(broadcast_mac, 228, dest_endpoint=1)  # CMD_POLL to endpoint 1
        self.transport.sendto(poll_header, (target_ip, self.PORT_CLIENT))
    
    async def set_hvac_mode(self, device_mac: str, mode: int, device_ip: str = None):
        """Set HVAC mode (1=Cool, 2=Heat, 3=Dry, 4=Fan, 254=Auto)"""
        if not self.transport:
            await self.connect()
        
        mac_bytes = bytes.fromhex(device_mac.replace(':', ''))
        header = self._create_header(mac_bytes, 97, dest_endpoint=1)  # CMD_HVAC_SET_MODE
        packet = header + bytes([mode])
        
        target_ip = device_ip or self.BROADCAST_IP
        self._logger.debug("Sending HVAC mode command: MAC=%s, Mode=%s, IP=%s, Packet=%s", device_mac, mode, target_ip, packet.hex())
        self.transport.sendto(packet, (target_ip, self.PORT_CLIENT))
    
    async def set_hvac_full(self, device_mac: str, mode: int, fan_mode: int, flags: int, temperature: float, device_ip: str = None):
        """Set HVAC mode, fan, and temperature in one command (like original app)"""
        if not self.transport:
            await self.connect()
        
        mac_bytes = bytes.fromhex(device_mac.replace(':', ''))
        header = self._create_header(mac_bytes, 97, dest_endpoint=1)  # CMD_HVAC_SET_MODE
        
        # Convert temperature to 16-bit little endian (temp * 100)
        temp_raw = int(temperature * 100)
        temp_bytes = struct.pack('<h', temp_raw)
        
        # Create 5-byte payload: mode, fan_mode, flags, temp_low, temp_high
        payload = bytes([mode, fan_mode, flags]) + temp_bytes
        packet = header + payload
        
        target_ip = device_ip or self.BROADCAST_IP
        self._logger.debug("Sending HVAC full command: MAC=%s, Mode=%s, Fan=%s, Flags=%s, Temp=%s°C, IP=%s, Packet=%s", device_mac, mode, fan_mode, flags, temperature, target_ip, packet.hex())
        self.transport.sendto(packet, (target_ip, self.PORT_CLIENT))
    
    async def set_hvac_with_swing(self, device_mac: str, mode: int, fan_mode: int, temperature: float, 
                                 horizontal_swing: bool = False, vertical_swing: bool = False, device_ip: str = None):
        """Set HVAC mode, fan, temperature and swing in one command (HPA4911 method)"""
        if not self.transport:
            await self.connect()
        
        mac_bytes = bytes.fromhex(device_mac.replace(':', ''))
        header = self._create_header(mac_bytes, 97, dest_endpoint=1)  # CMD_HVAC_SET_MODE
        
        # Convert temperature to 16-bit little endian (temp * 100)
        temp_raw = int(temperature * 100)
        temp_bytes = struct.pack('<h', temp_raw)
        
        # Set swing flags
        flags = 0
        if horizontal_swing:
            flags |= 16  # HVAC_FLAG_SWING_HORIZONTAL
        if vertical_swing:
            flags |= 32  # HVAC_FLAG_SWING_VERTICAL
        
        # Create 5-byte payload: mode, fan_mode, flags, temp_low, temp_high
        payload = bytes([mode, fan_mode, flags]) + temp_bytes
        packet = header + payload
        
        target_ip = device_ip or self.BROADCAST_IP
        self._logger.debug("Sending HVAC with swing command: MAC=%s, Mode=%s, Fan=%s, Temp=%s°C, H_Swing=%s, V_Swing=%s, Flags=%s, IP=%s, Packet=%s", device_mac, mode, fan_mode, temperature, horizontal_swing, vertical_swing, flags, target_ip, packet.hex())
        self.transport.sendto(packet, (target_ip, self.PORT_CLIENT))
    
    async def set_hvac_swing_off(self, device_mac: str, mode: int, fan_mode: int, temperature: float, device_ip: str = None):
        """Turn OFF horizontal swing without affecting other settings"""
        if not self.transport:
            await self.connect()
        
        mac_bytes = bytes.fromhex(device_mac.replace(':', ''))
        header = self._create_header(mac_bytes, 97, dest_endpoint=1)  # CMD_HVAC_SET_MODE
        
        # Convert temperature to 16-bit little endian (temp * 100)
        temp_raw = int(temperature * 100)
        temp_bytes = struct.pack('<h', temp_raw)
        
        # Use flags=231 (255-8-16) to clear both turbo and horizontal swing
        # This successfully turns off swing without activating turbo mode
        flags = 231
        
        # Create 5-byte payload: mode, fan_mode, flags, temp_low, temp_high
        payload = bytes([mode, fan_mode, flags]) + temp_bytes
        packet = header + payload
        
        target_ip = device_ip or self.BROADCAST_IP
        self._logger.debug("Sending HVAC swing OFF command: MAC=%s, Mode=%s, Fan=%s, Temp=%s°C, Flags=%s, IP=%s, Packet=%s", device_mac, mode, fan_mode, temperature, flags, target_ip, packet.hex())
        self.transport.sendto(packet, (target_ip, self.PORT_CLIENT))
    
    async def poll_broadcast_once(self, timeout: float = 3.0) -> dict:
        """Send a status poll (cmd 228) to broadcast and collect responses.

        Returns {MAC: IP} for every device that answered. The response header
        carries the source MAC (bytes 1-6), which lets callers map MACs to
        current IPs without static configuration.
        """
        if not self.transport:
            await self.connect()

        poll_packet = self._create_header(bytes([0xFF] * 6), 228, dest_endpoint=1)
        self.transport.sendto(poll_packet, (self.BROADCAST_IP, self.PORT_CLIENT))
        await asyncio.sleep(timeout)
        return dict(self.protocol.seen_devices)

    async def listen_for_responses(self, timeout: float = 30.0):
        """Listen for responses"""
        if not self.protocol:
            await self.connect()
        
        try:
            await asyncio.wait_for(self.protocol.wait_for_responses(), timeout=timeout)
        except asyncio.TimeoutError:
            pass
    
    def close(self):
        """Close connection"""
        if self.transport:
            self.transport.close()

class UDPProtocol(asyncio.DatagramProtocol):
    """UDP Protocol handler"""
    
    def __init__(self, response_handler: Callable):
        self.response_handler = response_handler
        self.seen_devices: dict[str, str] = {}  # srcMAC -> IP
        
        # Set up logger
        import logging
        self._logger = logging.getLogger(__name__)
    
    def datagram_received(self, data, addr):
        """Handle received data"""
        # Record source MAC for MAC-based discovery
        if len(data) >= 7:
            src_mac = ':'.join(f'{b:02X}' for b in data[1:7])
            if src_mac not in ('00:00:00:00:00:00', 'FF:FF:FF:FF:FF:FF'):
                self.seen_devices[src_mac] = addr[0]
        try:
            self._logger.debug("Received packet from %s:%s, Length=%s, Data=%s", addr[0], addr[1], len(data), data.hex())
            response = self._decode_response(data)
            if response:
                self.response_handler(response, addr[0])

                # Log otherwise unhandled messages 
                if response.command_id in [128, 129]:
                    self._logger.debug("Response from %s Command %s - ACK/NACK", addr[0], response.command_id)
                elif response.command_id in [245, 242, 251]:
                    # Try to decode ASCII parts
                    ascii_data = response.payload.decode('ascii', errors='ignore')
                    if ascii_data.strip():
                        self._logger.debug("Command %s ASCII: %r", response.command_id, ascii_data)
                    else:
                        self._logger.debug("Command %s HEX: %s", response.command_id, response.payload.hex())
            else:
                self._logger.debug("Unhandled packet from %s HEX: %s", addr[0], data.hex())
                
        except Exception as e:
            self._logger.error("Decode error from %s: %s", addr[0], e, exc_info=True)
    
    def _decode_response(self, data: bytes) -> Optional[DeviceResponse]:
        """Decode UDP response packet"""
        if len(data) < 17:
            return None
        
        # Extract MAC from packet header (bytes 4-10)
        mac_address = ':'.join(f'{b:02X}' for b in data[1:7])
        command_id = data[16]
        payload = data[17:] if len(data) > 17 else b''
        
        response = DeviceResponse(command_id=command_id, payload=payload)
        
        # Decode HVAC status (command 253)
        if command_id == 253 and len(payload) >= 12:
            status_type = payload[0]
            if status_type == 6:  # HVAC status type
                mode, fan_mode, flags = struct.unpack('<BBB', payload[1:4])
                measured_temp_raw = struct.unpack('<h', payload[4:6])[0]
                desired_temp_raw = struct.unpack('<h', payload[6:8])[0]
                timer_on = struct.unpack('<H', payload[8:10])[0]
                timer_off = struct.unpack('<H', payload[10:12])[0]
                
                response.hvac_status = HVACStatus(
                    mode=mode,
                    fan_mode=fan_mode,
                    flags=flags,
                    measured_temp=measured_temp_raw / 100.0,
                    desired_temp=desired_temp_raw / 100.0,
                    timer_on_minutes=timer_on,
                    timer_off_minutes=timer_off
                )
                self._logger.debug("HVAC Status Response from %s: %s", mac_address, response.hvac_status)
        
        # Decode HPA4911 status (command 162 response)
        elif command_id == 162 and len(payload) >= 8:
            custom_cmd = payload[0]
            if custom_cmd == 92:  # Battery status response
                rssi = payload[1]
                battery = (payload[3] << 8 | payload[2])
                ir_mac_formatted = ':'.join(f'{b:02X}' for b in payload[6:13])
                
                response.device_status = DeviceStatus(
                    rssi=rssi,
                    battery_level=battery,
                    ir_mac_address=ir_mac_formatted
                )
                self._logger.debug("Device Info Response from %s: %s", mac_address, response.device_status)
        
        # Decode Join Enumerate Response (command 161, subcommand 2)
        elif command_id == 161 and len(payload) >= 1:
            subcommand = payload[0]
            if subcommand == 2:  # Enumerate Response
                # Extract firmware info from payload[1:]
                try:
                    firmware_info = payload[1:].decode('utf-8', errors='ignore').rstrip('\x00')
                    if ',' in firmware_info:
                        parts = firmware_info.split(',')
                        firmware = parts[1] if len(parts) > 1 else ""
                        response.device_status = DeviceStatus(
                            firmware=firmware,
                            firmware_info=firmware_info
                        )
                        self._logger.debug("Device Info Response from %s: Firmware Info=%s", mac_address, firmware_info)
                except Exception as e:
                    self._logger.warning("Error decoding Join response: %s", e)
        
        return response