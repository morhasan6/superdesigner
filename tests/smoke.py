"""Talks to the connector the way Claude does.  python smoke.py <command> [args...]
Checks that it starts, is closed without a key, and reaches the live license server."""
import asyncio
import os
import sys
import tempfile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    home = tempfile.mkdtemp()
    env = {**os.environ, "LOCALAPPDATA": home, "XDG_STATE_HOME": home, "LICENSE_KEY": "${user_config.license_key}"}
    async with stdio_client(StdioServerParameters(command=sys.argv[1], args=sys.argv[2:], env=env)) as (r, w):
        async with ClientSession(r, w) as s:
            info = await s.initialize()
            tools = {t.name for t in (await s.list_tools()).tools}
            print(info.serverInfo.name, len(tools), "tools")
            assert {"activate_license", "license_status", "full_check", "view_drawing", "open_working_copy"} <= tools
            assert "run_command" not in tools

            async def call(name, **a):
                x = await s.call_tool(name, a)
                return x.isError, " ".join(c.text for c in x.content if c.type == "text")

            err, text = await call("distance", x1=0, y1=0, x2=3, y2=4)
            print(err, text); assert err and "מפתח" in text
            err, text = await call("activate_license", license_key="AAAAA-AAAAA-AAAAA-AAAAA")
            print(err, text); assert err and "לא מוכר" in text, "the live license server did not answer"
            key = os.environ.get("SMOKE_KEY")
            if key:
                err, text = await call("activate_license", license_key=key); print(err, text); assert not err
                err, text = await call("distance", x1=0, y1=0, x2=3, y2=4); print(err, text); assert not err and "5" in text
                err, text = await call("get_drawing_info"); print(err, text); assert err and "AutoCAD" in text
    print("smoke test passed")


asyncio.run(main())
