import logging

from smartx_rfid.schemas import TagSchema

# Identifiers of the tag access commands sent by ``TagCommands`` (reported as the operation name)
_OPERATION_IDENTIFIERS = {"read_data", "tag_write", "erase", "lock"}
# Identifiers used by ``write_epc`` (aggregated into one ``write_epc`` operation)
_WRITE_EPC_IDENTIFIERS = {"1", "2", "3"}

SUCCESS = "success"


class OnEvent:
    """Handle R700 reader events."""

    async def on_start(self):
        """Called when reader starts reading tags."""
        self.is_reading = True

    async def on_stop(self):
        """Called when reader stops reading tags."""
        self.is_reading = False

    async def on_tag(self, tag):
        """Process detected RFID tag data.

        Args:
            tag: Raw tag data from reader API
        """
        current_tag = TagSchema(
            epc=tag.get("epcHex"),
            tid=tag.get("tidHex"),
            ant=tag.get("antennaPort"),
            rssi=int(tag.get("peakRssiCdbm", 0) / 100),
            protected=self.is_protected_inventory_active,
        )
        self.emit_event("tag", current_tag.model_dump())

        responses = tag.get("tagAccessResponses")
        if responses:
            self._emit_tag_operations(responses, tag)

        memory = tag.get("tagMemoryData")
        if memory:
            self.emit_event(
                "tag_memory",
                {
                    "epc": tag.get("epcHex"),
                    "tid": tag.get("tidHex"),
                    "ant": tag.get("antennaPort"),
                    "data": [
                        {
                            "memory": item.get("memoryBank"),
                            "address": item.get("wordOffset"),
                            "data": item.get("tagDataHex", ""),
                        }
                        for item in memory
                    ],
                },
            )

    def _emit_tag_operations(self, responses: list[dict], tag: dict) -> None:
        """Convert ``tagAccessResponses`` into ``tag_operation`` events (same shape as the X714)."""
        identifiers = {r.get("identifier") for r in responses}
        epc = tag.get("epcHex")

        if identifiers and identifiers <= _WRITE_EPC_IDENTIFIERS:
            failed = [r for r in responses if r.get("response") != SUCCESS]
            self.emit_event(
                "tag_operation",
                {
                    "operation": "write_epc",
                    "success": not failed,
                    "error": failed[0].get("response") if failed else None,
                    "data": None,
                    "epc": epc,
                },
            )
            return

        for response in responses:
            identifier = response.get("identifier")
            operation = identifier if identifier in _OPERATION_IDENTIFIERS else (identifier or response.get("command"))
            success = response.get("response") == SUCCESS
            data = None
            if success and response.get("dataHex") is not None:
                data = {**getattr(self, "_last_read", {}), "data": response.get("dataHex")}
            self.emit_event(
                "tag_operation",
                {
                    "operation": operation,
                    "success": success,
                    "error": None if success else response.get("response"),
                    "data": data,
                    "epc": epc,
                },
            )

    async def on_stream_event(self, event: dict):
        """Handle the other events of the data stream (GPI, antenna, overflow)."""
        if "gpiTransitionEvent" in event:
            gpi = event["gpiTransitionEvent"]
            transition = gpi.get("transition")
            self.emit_event(
                "gpi", {"pin": gpi.get("gpi"), "state": transition == "low-to-high", "transition": transition}
            )
        elif "antennaConnectedEvent" in event:
            self.emit_event("antenna_connected", {"antenna": event["antennaConnectedEvent"].get("antennaPort")})
        elif "antennaDisconnectedEvent" in event:
            antenna = event["antennaDisconnectedEvent"].get("antennaPort")
            logging.warning(f"{self.name} - Antenna {antenna} disconnected")
            self.emit_event("antenna_error", {"antenna": antenna, "error": "disconnected"})
        elif "antennaActivationEvent" in event:
            self.emit_event("antenna_activation", {"antenna": event["antennaActivationEvent"].get("antennaPort")})
        elif "overflowEvent" in event:
            overflow = event["overflowEvent"]
            logging.warning(f"{self.name} - Reader event buffer overflow: {overflow}")
            self.emit_event("overflow", overflow)
