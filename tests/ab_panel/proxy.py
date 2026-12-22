"""The agent containers' only way out: a CONNECT proxy that allows the Claude API and nothing else.

The repo is public, so an agent with open network access could fetch tasks.yaml (the answers) or
`pip install ankusdrive` into the control arm. Agent containers sit on a Docker network with no
route out, and this is the one host they can reach. TLS stays end to end: the proxy sees host
names, never the key or the traffic.
"""
import asyncio

ALLOWED = {"api.anthropic.com:443"}


async def pipe(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except OSError:
        pass
    finally:
        writer.close()


async def handle(reader, writer):
    try:
        method, target, _ = (await reader.readline()).decode("latin-1").split(" ", 2)
        while (await reader.readline()).strip():
            pass
    except (ValueError, OSError):
        return writer.close()
    allowed = method == "CONNECT" and target in ALLOWED
    print("allow" if allowed else "DENY", method, target, flush=True)
    if not allowed:
        writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()
        return writer.close()
    host, port = target.rsplit(":", 1)
    try:
        up_reader, up_writer = await asyncio.open_connection(host, int(port))
    except OSError:
        writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()
        return writer.close()
    writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
    await writer.drain()
    await asyncio.gather(pipe(reader, up_writer), pipe(up_reader, writer))


async def main():
    server = await asyncio.start_server(handle, "0.0.0.0", 3128)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
