from typing import Iterable

from .protocol import (
    DEFAULT_PASSWORD,
    LOCK_AREAS,
    LOCK_PROTECTIONS,
    PERMANENT_LOCKS,
    WRITABLE_BANKS,
    WRITE_LOCK_AREAS,
    validate_choice,
    validate_epc,
    validate_hex,
    validate_int,
    validate_memory_bank,
    validate_password,
    validate_target,
)


class TagCommands:
    """Tag memory operations for X714 (read/write block, erase, lock, kill).

    The tag is selected by ``target_type`` (``epc`` or ``tid``) and
    ``target_value``. Addresses and sizes are in 16-bit words. Every method only
    sends the command; the result arrives as a ``tag_operation`` event followed
    by a ``tag_info`` event (see ``OnReceive``). Tag operations are queued by the
    firmware and run outside the inventory window.
    """

    def read_data(
        self,
        memory: str,
        address: int,
        words: int,
        target_type: str,
        target_value: str,
        password: str = DEFAULT_PASSWORD,
    ) -> None:
        """Read a memory block. Answer: ``#READ_DATA:OK:[mem];[addr];[hex]``."""
        bank = validate_memory_bank(memory)
        address = validate_int(address, "address", 0)
        words = validate_int(words, "words", 1)
        password = validate_password(password)
        kind, value = validate_target(target_type, target_value)
        self.write(f"#read_data:{bank};{address};{words};{password};{kind};{value}", False)

    def write_block(
        self,
        memory: str,
        address: int,
        data: str,
        target_type: str,
        target_value: str,
        password: str = DEFAULT_PASSWORD,
    ) -> None:
        """Write a block (``data`` in hex, multiple of 4 characters) to reserved/epc/user."""
        bank = validate_memory_bank(memory, allowed=WRITABLE_BANKS)
        address = validate_int(address, "address", 0)
        data = validate_hex(data, "data", multiple_of=4)
        password = validate_password(password)
        kind, value = validate_target(target_type, target_value)
        self.write(f"#write_block:{bank};{address};{data};{password};{kind};{value}", False)

    def erase(
        self,
        memory: str,
        address: int,
        words: int,
        target_type: str,
        target_value: str,
        password: str = DEFAULT_PASSWORD,
    ) -> None:
        """Erase (zero) a memory block."""
        bank = validate_memory_bank(memory)
        address = validate_int(address, "address", 0)
        words = validate_int(words, "words", 1)
        password = validate_password(password)
        kind, value = validate_target(target_type, target_value)
        self.write(f"#erase:{bank};{address};{words};{password};{kind};{value}", False)

    def lock(
        self,
        area: str,
        protection: str,
        target_type: str,
        target_value: str,
        password: str = DEFAULT_PASSWORD,
        confirm: bool = False,
    ) -> None:
        """Lock/unlock a tag area.

        Args:
            area: ``kill``, ``access``, ``epc``, ``tid`` or ``user``
            protection: ``open``, ``permopen``, ``password`` or ``permlock``
            confirm: Required for the permanent (irreversible) ``permopen``/``permlock``
        """
        area = validate_choice(area, "area", LOCK_AREAS)
        protection = validate_choice(protection, "protection", LOCK_PROTECTIONS)
        password = validate_password(password)
        kind, value = validate_target(target_type, target_value)
        command = f"#lock:{area};{protection};{password};{kind};{value}"
        if protection in PERMANENT_LOCKS:
            if not confirm:
                raise ValueError(f"'{protection}' is permanent and irreversible; pass confirm=True to proceed")
            command += ";confirm"
        self.write(command, False)

    def kill(
        self,
        kill_password: str,
        target_type: str,
        target_value: str,
        confirm: bool = False,
    ) -> None:
        """Permanently kill a tag (IRREVERSIBLE). Requires ``confirm=True``."""
        kill_password = validate_password(kill_password, "kill_password")
        kind, value = validate_target(target_type, target_value)
        if not confirm:
            raise ValueError("kill is irreversible; pass confirm=True to proceed")
        self.write(f"#kill:{kill_password};{kind};{value};confirm", False)

    def write_lock(
        self,
        new_epc: str,
        current_password: str,
        target_type: str,
        target_value: str,
        new_password: str,
        areas: Iterable[str] = ("epc", "access"),
    ) -> None:
        """Write password + EPC and lock, in sequence.

        The firmware writes ``new_password`` as access password, writes the new
        EPC and applies a ``password`` lock on each area (using ``new_password``).
        ``new_password`` cannot be ``00000000``. Answer: ``#WRITE_LOCK:OK`` or
        ``#WRITE_LOCK:ERROR:step=n/total``.

        Args:
            areas: Subset of ``epc``, ``access``, ``user``
        """
        new_epc = validate_epc(new_epc, "new_epc")
        current_password = validate_password(current_password, "current_password")
        new_password = validate_password(new_password, "new_password")
        if new_password == DEFAULT_PASSWORD:
            raise ValueError(f"new_password must not be {DEFAULT_PASSWORD}")
        kind, value = validate_target(target_type, target_value)
        if isinstance(areas, str):
            areas = [areas]
        area_list = [validate_choice(a, "area", WRITE_LOCK_AREAS) for a in areas]
        if not area_list:
            raise ValueError("areas must contain at least one of " + ", ".join(WRITE_LOCK_AREAS))
        command = f"#write_lock:{new_epc};{current_password};{kind};{value};{new_password}"
        if tuple(area_list) != ("epc", "access"):
            command += ";" + ",".join(area_list)
        self.write(command, False)

    def change_password(self, epc: str, new_password: str, old_password: str = DEFAULT_PASSWORD) -> None:
        """Change the access password of a tag. ``epc`` must have 24 hex characters."""
        epc = validate_hex(epc, "epc", length=24)
        new_password = validate_password(new_password, "new_password")
        old_password = validate_password(old_password, "old_password")
        self.write(f"#change_password:{epc};{new_password};{old_password}", False)
