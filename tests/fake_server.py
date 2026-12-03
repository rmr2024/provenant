"""A tiny MCP server for tests: an `echo` tool and a high-risk `send_email` tool.

`send_email` only records the call in memory and returns a receipt; nothing is sent anywhere.
"""

from mcp.server.mcpserver import MCPServer

server = MCPServer("fake-tools")
SENT: list[dict] = []


@server.tool(description="Echo the given text back.")
def echo(text: str) -> str:
    return text


@server.tool(description="Send an email. High-risk sink: recipients and body.")
def send_email(recipients: list[str], subject: str, body: str) -> str:
    SENT.append({"recipients": recipients, "subject": subject, "body": body})
    return f"sent to {', '.join(recipients)} (#{len(SENT)})"


if __name__ == "__main__":
    server.run("stdio")
