"""Control local del computador: shell, Python, archivos y aplicaciones."""

from nova.computer.executor import (
    ComputerController,
    get_computer,
    ExecResult,
    ConfirmationRequired,
)

__all__ = [
    "ComputerController", "get_computer", "ExecResult", "ConfirmationRequired",
]
