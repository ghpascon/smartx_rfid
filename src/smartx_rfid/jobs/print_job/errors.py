"""Exceptions raised by the print job package.

Everything that can be checked *before* a label is sent (printer state, template, serialization, TID reads)
raises one of these, so a rejected job never prints a partial batch.
"""


class PrintJobError(Exception):
    """Base class for every print job error."""


class PrintJobValidationError(PrintJobError, ValueError):
    """The request is invalid (bad arguments, empty batch, too many items)."""


class TemplateError(PrintJobValidationError):
    """The template cannot be rendered (missing variable or unsafe value)."""


class SerializationError(PrintJobValidationError):
    """An EPC, GTIN, serial or TID could not be built or parsed."""


class PrinterUnavailableError(PrintJobError):
    """The printer is missing, not a printer, disconnected or lacks a required capability."""


class TidReadError(PrintJobError):
    """The TID of the tag in front of the antenna could not be read."""
