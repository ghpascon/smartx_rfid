from typing import Any

from smartx_rfid.devices.RFID.X714.protocol import (
    DEFAULT_PASSWORD,
    LOCK_AREAS,
    LOCK_PROTECTIONS,
    PERMANENT_LOCKS,
    WRITABLE_BANKS,
    validate_choice,
    validate_hex,
    validate_int,
    validate_memory_bank,
    validate_password,
    validate_target,
)

# X714-compatible names -> Impinj Reader API names
LOCK_FIELDS = {
    "kill": "kill-password",
    "access": "access-password",
    "epc": "epc-memory",
    "tid": "tid-memory",
    "user": "user-memory",
}
LOCK_ACTIONS = {
    "open": "unlock",
    "permopen": "perma-unlock",
    "password": "lock",
    "permlock": "perma-lock",
}

# Operation names reported in the ``tag_operation`` event (same as X714)
OP_READ = "read_data"
OP_WRITE = "tag_write"
OP_ERASE = "erase"
OP_LOCK = "lock"
OP_WRITE_EPC = "write_epc"

MAX_READ_WORDS = 60  # AccessRead.wordCount
MAX_ERASE_WORDS = 32  # AccessBlockWrite.dataHex has at most 128 hex characters


class TagCommands:
    """Tag memory operations (``tag-access``) for the R700.

    The tag is selected by ``target_type`` (``epc`` or ``tid``) and ``target_value``. Addresses and
    sizes are in 16-bit words. The reader executes the command when it singulates the matching tag, so
    the inventory must be running. The result is published as a ``tag_operation`` event
    (``{operation, success, error, data}``), like on the X714. The Impinj Reader API has no kill command.
    """

    @staticmethod
    def _tag_selector(target_type: str, target_value: str) -> list[dict]:
        kind, value = validate_target(target_type, target_value)
        return [
            {
                "action": "include",
                "tagMemoryBank": kind,
                "bitOffset": 32 if kind == "epc" else 0,
                "mask": value,
                "maskLength": len(value) * 4,
            }
        ]

    async def _send_tag_access(
        self, command: dict, target_type: str, target_value: str, password: str = DEFAULT_PASSWORD
    ) -> bool:
        password = validate_password(password)
        selectors = self._tag_selector(target_type, target_value)
        if not self.is_connected:
            raise RuntimeError(f"{self.name} is not connected")
        if not (self.is_reading or self.is_gpi_trigger_on):
            raise RuntimeError("the inventory must be running to access tags")
        config: dict[str, Any] = {
            "accessCommands": [command],
            "tagAccessPasswordHex": password,
            "tagSelectors": selectors,
        }
        if not await self.send_write_command(config):
            raise RuntimeError(f"ERROR POSTING TAG ACCESS COMMAND ({command['identifier']})")
        return True

    async def read_data(
        self,
        memory: str,
        address: int,
        words: int,
        target_type: str,
        target_value: str,
        password: str = DEFAULT_PASSWORD,
    ) -> bool:
        """Read a memory block (max 60 words). Answer: ``tag_operation`` with ``data={memory, address, data}``."""
        bank = validate_memory_bank(memory)
        address = validate_int(address, "address", 0, 65535)
        words = validate_int(words, "words", 1, MAX_READ_WORDS)
        command = {"identifier": OP_READ, "read": {"memoryBank": bank, "wordOffset": address, "wordCount": words}}
        self._last_read = {"memory": bank, "address": address}
        return await self._send_tag_access(command, target_type, target_value, password)

    async def write_block(
        self,
        memory: str,
        address: int,
        data: str,
        target_type: str,
        target_value: str,
        password: str = DEFAULT_PASSWORD,
    ) -> bool:
        """Write a block (``data`` in hex, multiple of 4 characters, max 128) to reserved/epc/user."""
        bank = validate_memory_bank(memory, allowed=WRITABLE_BANKS)
        address = validate_int(address, "address", 0, 65535)
        data = validate_hex(data, "data", multiple_of=4)
        if len(data) > 128:
            raise ValueError(f"data must have at most 128 hex characters, got {len(data)}")
        command = {
            "identifier": OP_WRITE,
            "blockWrite": {"memoryBank": bank, "wordOffset": address, "dataHex": data},
        }
        return await self._send_tag_access(command, target_type, target_value, password)

    async def erase(
        self,
        memory: str,
        address: int,
        words: int,
        target_type: str,
        target_value: str,
        password: str = DEFAULT_PASSWORD,
    ) -> bool:
        """Erase (write zeros to) a memory block (max 32 words)."""
        bank = validate_memory_bank(memory, allowed=WRITABLE_BANKS)
        address = validate_int(address, "address", 0, 65535)
        words = validate_int(words, "words", 1, MAX_ERASE_WORDS)
        command = {
            "identifier": OP_ERASE,
            "blockWrite": {"memoryBank": bank, "wordOffset": address, "dataHex": "0" * (words * 4)},
        }
        return await self._send_tag_access(command, target_type, target_value, password)

    async def lock(
        self,
        area: str,
        protection: str,
        target_type: str,
        target_value: str,
        password: str = DEFAULT_PASSWORD,
        confirm: bool = False,
    ) -> bool:
        """Lock/unlock a tag area.

        Args:
            area: ``kill``, ``access``, ``epc``, ``tid`` or ``user``
            protection: ``open``, ``permopen``, ``password`` or ``permlock``
            confirm: Required for the permanent (irreversible) ``permopen``/``permlock``
        """
        area = validate_choice(area, "area", LOCK_AREAS)
        protection = validate_choice(protection, "protection", LOCK_PROTECTIONS)
        if protection in PERMANENT_LOCKS and not confirm:
            raise ValueError(f"'{protection}' is permanent and irreversible; pass confirm=True to proceed")
        command = {
            "identifier": OP_LOCK,
            "lock": {"lockOperations": [{"action": LOCK_ACTIONS[protection], "field": LOCK_FIELDS[area]}]},
        }
        return await self._send_tag_access(command, target_type, target_value, password)
