import asyncio
import json
from pymobiledevice3.service_connection import ServiceConnection


async def request(udid, method, path, payload=None, port=8100, timeout=25):
    """Send direct sessionless HTTP request to WDA over USB usbmuxd (port 8100)."""
    async def send():
        conn = await ServiceConnection.create_using_usbmux(udid, port, connection_type="USB")
        try:
            if not conn.mux_device or conn.mux_device.serial != udid:
                raise RuntimeError("WDA USB identity mismatch")
            reader, writer = await conn._ensure_started()
            body = json.dumps(payload).encode("utf-8") if payload is not None else b""
            head = (
                f"{method} {path} HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port}\r\n"
                f"Content-Type: application/json\r\n"
                f"Connection: close\r\n"
                f"Content-Length: {len(body)}\r\n\r\n"
            ).encode("ascii")
            writer.write(head + body)
            await writer.drain()
            rawhead = await reader.readuntil(b"\r\n\r\n")
            lines = rawhead.decode("iso-8859-1").split("\r\n")
            code = int(lines[0].split()[1])
            headers = {
                k.strip().lower(): v.strip()
                for line in lines[1:]
                if ":" in line
                for k, v in [line.split(":", 1)]
            }
            if "chunked" in headers.get("transfer-encoding", "").lower():
                chunks = []
                while True:
                    size = int((await reader.readline()).strip().split(b";")[0], 16)
                    if size == 0:
                        break
                    chunks.append(await reader.readexactly(size))
                    await reader.readexactly(2)
                body = b"".join(chunks)
            elif "content-length" in headers:
                body = await reader.readexactly(int(headers["content-length"]))
            else:
                body = await reader.read()
            data = json.loads(body)
            value = data.get("value", {})
            if code >= 400 or (isinstance(value, dict) and value.get("error")):
                error = value.get("error", "http_error") if isinstance(value, dict) else "http_error"
                raise RuntimeError(f"WDA {code}: {error}")
            return data
        finally:
            await conn.close()

    return await asyncio.wait_for(send(), timeout)


async def raw_post(udid, path, data, mime, port=8100):
    """Send raw binary payload (e.g. JPEG/MP4) to WDA endpoints such as /wda/importPhoto."""
    conn = await ServiceConnection.create_using_usbmux(udid, port, connection_type="USB")
    try:
        if not conn.mux_device or conn.mux_device.serial != udid:
            raise RuntimeError("WDA USB identity mismatch")
        reader, writer = await conn._ensure_started()
        head = (
            f"POST {path} HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            f"Content-Type: {mime}\r\n"
            f"Connection: close\r\n"
            f"Content-Length: {len(data)}\r\n\r\n"
        ).encode("ascii")
        writer.write(head + data)
        await writer.drain()
        rawhead = await reader.readuntil(b"\r\n\r\n")
        lines = rawhead.decode("iso-8859-1").split("\r\n")
        status = int(lines[0].split()[1])
        headers = {
            k.strip().lower(): v.strip()
            for line in lines[1:]
            if ":" in line
            for k, v in [line.split(":", 1)]
        }
        if "chunked" in headers.get("transfer-encoding", "").lower():
            chunks = []
            while True:
                size = int((await reader.readline()).strip().split(b";")[0], 16)
                if not size:
                    break
                chunks.append(await reader.readexactly(size))
                await reader.readexactly(2)
            body = b"".join(chunks)
        elif "content-length" in headers:
            body = await reader.readexactly(int(headers["content-length"]))
        else:
            body = await reader.read()
        try:
            response = json.loads(body)
        except Exception:
            response = body.decode("utf-8", errors="replace")[:2000]
        return {"http_status": status, "response": response}
    finally:
        await conn.close()
