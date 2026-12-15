"""Label templates with ``{name}`` placeholders.

The template is the printer language (ZPL, SBPL, ...) with ``{epc}``, ``{serial}``, ``{description}`` and so on
where each label differs. Rendering is strict so that bad data is caught before anything is sent:

- every placeholder needs a value (missing ones are reported together);
- values cannot contain ``^`` or control characters (including ESC), which would inject printer commands;
- values are inserted in a single pass, so a value that looks like ``{other}`` is never expanded.
"""

from __future__ import annotations

import re
from typing import Any, Mapping

from .errors import PrintJobValidationError, TemplateError

_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_FORBIDDEN = re.compile(r"[\x00-\x1f\x7f^]")


class PrintTemplate:
    """A label template. Build it once and render it for every label."""

    def __init__(self, text: str):
        if not isinstance(text, str) or not text.strip():
            raise PrintJobValidationError("Template must be a non-empty string")
        self.text = text
        self.fields: frozenset[str] = frozenset(_PLACEHOLDER.findall(text))

    def render(self, values: Mapping[str, Any]) -> str:
        """Return the final label data or raise :class:`TemplateError`."""
        missing = sorted(name for name in self.fields if values.get(name) is None)
        if missing:
            raise TemplateError(f"Missing values for template fields: {', '.join(missing)}")

        def replace(match: re.Match) -> str:
            name = match.group(1)
            value = str(values[name])
            if _FORBIDDEN.search(value):
                raise TemplateError(f"Value for '{name}' contains '^' or control characters: {value!r}")
            return value

        return _PLACEHOLDER.sub(replace, self.text)

    def __repr__(self) -> str:
        return f"PrintTemplate(fields={sorted(self.fields)})"


def ensure_template(template: "str | PrintTemplate") -> PrintTemplate:
    """Accept a raw string or a :class:`PrintTemplate`."""
    return template if isinstance(template, PrintTemplate) else PrintTemplate(template)
