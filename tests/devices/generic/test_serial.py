import pytest

from smartx_rfid.devices import SERIAL


class TestSERIAL:
    """Simple test suite for SERIAL class"""

    def test_create_object_default(self):
        """Test creating SERIAL object with default parameters"""
        serial_device = SERIAL()

        # Check if object is instance of SERIAL class
        assert isinstance(serial_device, SERIAL)

        # Check basic default attributes
        assert serial_device.port == "AUTO"
        assert serial_device.is_auto is True

    def test_create_object_and_check_instance(self):
        """Test creating SERIAL object and verify it's the correct class"""
        serial_device = SERIAL(
            name="TEST_SERIAL",
            port="COM3",
        )

        # Check if object is instance of SERIAL class
        assert isinstance(serial_device, SERIAL)

        # Check basic default attributes
        assert serial_device.name == "TEST_SERIAL"
        assert serial_device.port == "COM3"
        assert serial_device.is_auto is False

    def test_event_type_default_and_invalid(self):
        assert SERIAL().event_type == "receive"
        assert SERIAL(event_type="").event_type == "receive"
        assert SERIAL(event_type=None).event_type == "receive"

    @pytest.mark.asyncio
    async def test_received_message_uses_event_type(self):
        events = []
        serial_device = SERIAL(event_type="scan")
        serial_device.on_event = lambda device, event_type, data=None: events.append((event_type, data))

        serial_device.data_received(b"ABC123\n#pong\nXYZ\r")
        await serial_device.shutdown()

        assert events == [("scan", "ABC123"), ("scan", "XYZ")]

    @pytest.mark.asyncio
    async def test_received_message_default_event_type(self):
        events = []
        serial_device = SERIAL()
        serial_device.on_event = lambda device, event_type, data=None: events.append((event_type, data))

        serial_device.data_received(b"hello\n")
        await serial_device.shutdown()

        assert events == [("receive", "hello")]


if __name__ == "__main__":
    pytest.main([__file__])
