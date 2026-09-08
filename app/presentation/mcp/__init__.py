"""The MCP surface: the resume builder as a tool inside an assistant.

Only ``run`` is re-exported. Lifting the ``MCPServer`` instance up here too would
shadow the ``server`` submodule that defines it -- ``from app.presentation.mcp
import server`` would hand back the object, not the module, and any attempt to
reach the tools through it fails with a confusing AttributeError.
"""

from .server import run

__all__ = ['run']
