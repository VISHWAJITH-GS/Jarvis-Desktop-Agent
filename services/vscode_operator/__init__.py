"""VSCode Operator MCP transport adapter package."""

from services.vscode_operator.client import (
    VSCodeOperatorClient,
    VSCodeOperatorError,
    VSCodeOperatorUnreachable,
)

__all__ = [
    "VSCodeOperatorClient",
    "VSCodeOperatorError",
    "VSCodeOperatorUnreachable",
]
