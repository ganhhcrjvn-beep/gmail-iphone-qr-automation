import argparse
import asyncio
import base64
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from usb_ios import apple_mux_compat  # noqa: F401
from usb_ios.wda_http import request
from pymobiledevice3.lockdown import create_using_usbmux
from pymobiledevice3.services.screenshot import ScreenshotService

TOOLSURF_URL = "https://www.toolsurf.com/apps/qr-reader/"


async def prep_phone(udid: str, screenshot_dir: Path | None = None):
    """Initialize YouTube (signed out) and Safari (toolsurf QR reader at 50% zoom)."""
    await request(udid, "POST", "/wda/unlock", {}, timeout=6)
    sc = await request(udid, "GET", "/wda/screen", timeout=6)
    sz = (sc.get("value") or sc).get("screenSize") or {}
    sw, sh = sz.get("width", 375), sz.get("height", 667)
    sx, sy = sw / 375.0, sh / 667.0

    # 1. Open YouTube & dismiss initial prompts so deep links land cleanly
    await request(udid, "POST", "/wda/apps/launchUnattached", {"bundleId": "com.google.ios.youtube"}, timeout=8)
    await asyncio.sleep(2.0)
    await request(udid, "POST", "/wda/tap", {"x": round(187 * sx), "y": round(635 * sy)}, timeout=6)  # Use YouTube signed out
    await asyncio.sleep(1.5)
    await request(udid, "POST", "/wda/tap", {"x": round(255 * sx), "y": round(402 * sy)}, timeout=6)  # Notifications prompt
    await asyncio.sleep(1.2)
    await request(udid, "POST", "/wda/tap", {"x": round(187 * sx), "y": round(455 * sy)}, timeout=6)  # ATT prompt
    await asyncio.sleep(1.0)
    await request(udid, "POST", "/wda/tap", {"x": round(187 * sx), "y": round(631 * sy)}, timeout=6)  # Continue ads notice
    await asyncio.sleep(1.5)

    # 2. Set clipboard to toolsurf QR reader URL via Panda WDA
    await request(udid, "POST", "/wda/apps/launchUnattached", {"bundleId": "com.facebook.WebDriverAgentRunner.xctrunner"}, timeout=8)
    await asyncio.sleep(0.7)
    b64 = base64.b64encode(TOOLSURF_URL.encode("utf-8")).decode("ascii")
    await request(udid, "POST", "/wda/setPasteboard", {"content": b64, "contentType": "plaintext"}, timeout=6)

    # 3. Open Safari, Paste and Go, zoom out to 50% (4 taps on smaller-text button)
    await request(udid, "POST", "/wda/apps/launchUnattached", {"bundleId": "com.apple.mobilesafari"}, timeout=8)
    await asyncio.sleep(0.8)
    await request(udid, "POST", "/wda/tap", {"x": round(187 * sx), "y": round(345 * sy)}, timeout=6)  # Continue if splash
    await asyncio.sleep(0.8)
    await request(udid, "POST", "/wda/touchAndHold", {"x": round(150 * sx), "y": round(425 * sy), "duration": 0.8}, timeout=6)
    await asyncio.sleep(0.8)
    await request(udid, "POST", "/wda/tap", {"x": round(175 * sx), "y": round(380 * sy)}, timeout=6)  # Paste and Go
    await asyncio.sleep(4.5)
    await request(udid, "POST", "/wda/tap", {"x": round(60 * sx), "y": round(608 * sy)}, timeout=6)   # AA menu
    await asyncio.sleep(0.9)
    for _ in range(4):
        await request(udid, "POST", "/wda/tap", {"x": round(80 * sx), "y": round(556 * sy)}, timeout=6)  # Zoom out -> 50%
        await asyncio.sleep(0.25)
    await request(udid, "POST", "/wda/tap", {"x": round(330 * sx), "y": round(200 * sy)}, timeout=6)  # Dismiss AA menu
    await asyncio.sleep(0.8)

    if screenshot_dir is not None:
        screenshot_dir.mkdir(parents=True, exist_ok=True)
        c = await create_using_usbmux(serial=udid, connection_type="USB", autopair=True)
        try:
            async with ScreenshotService(c) as svc:
                (screenshot_dir / f"prep_{udid[-6:]}.png").write_bytes(await svc.take_screenshot())
        finally:
            await c.close()
    print(f"[{udid[-6:]}] YouTube + Safari toolsurf ready ({sw}x{sh})", flush=True)


async def _run_all(udids, screenshot_dir):
    await asyncio.gather(*(prep_phone(u, screenshot_dir) for u in udids))


def main():
    ap = argparse.ArgumentParser(description="Prepare iPhones with YouTube + Safari toolsurf QR reader.")
    ap.add_argument("--udids", nargs="+", required=True)
    ap.add_argument("--screenshot-dir", default="")
    args = ap.parse_args()
    shot_dir = Path(args.screenshot_dir) if args.screenshot_dir else None
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.run(_run_all(args.udids, shot_dir))


if __name__ == "__main__":
    main()
