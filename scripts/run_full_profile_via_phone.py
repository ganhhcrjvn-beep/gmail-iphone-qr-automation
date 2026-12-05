import argparse
import asyncio
import base64
import io
import json
import os
import re
import secrets
import string
import subprocess
import sys
import time
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image
from playwright.sync_api import sync_playwright
import zxingcpp

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from usb_ios import apple_mux_compat  # noqa: F401
from usb_ios.wda_http import raw_post, request
from pymobiledevice3.lockdown import create_using_usbmux
from pymobiledevice3.services.afc import AfcService
from pymobiledevice3.services.screenshot import ScreenshotService

POST_QR = Path(__file__).resolve().parent / "post_qr_flow.py"
COMPLETE_SCRIPT = Path(__file__).resolve().parent / "complete_security_and_save.py"


@contextmanager
def file_lock(lock_dir: Path):
    while True:
        try:
            lock_dir.mkdir(parents=True, exist_ok=False)
            break
        except FileExistsError:
            time.sleep(0.15)
    try:
        yield
    finally:
        try:
            lock_dir.rmdir()
        except Exception:
            pass


def gen_password():
    upper = secrets.choice(string.ascii_uppercase)
    lower = secrets.choice(string.ascii_lowercase)
    digit = secrets.choice(string.digits)
    sym = secrets.choice("@#$%!")
    pool = string.ascii_letters + string.digits + "@#$%!"
    rest = [secrets.choice(pool) for _ in range(10)]
    chars = list(upper + lower + digit + sym + "".join(rest))
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def get_or_create_password(master_path: Path, lock_dir: Path, email: str) -> str:
    with file_lock(lock_dir):
        master_path.parent.mkdir(parents=True, exist_ok=True)
        raw = master_path.read_text(encoding="utf-8") if master_path.exists() else ""
        for line in raw.splitlines():
            parts = line.strip().split("|")
            if parts and parts[0] == email and len(parts) >= 2 and parts[1]:
                return parts[1]
        pw_str = gen_password()
        today_str = datetime.now().strftime("%Y-%m-%d")
        if raw and not raw.endswith("\n"):
            raw += "\n"
        master_path.write_text(raw + f"{email}|{pw_str}|{today_str}\n", encoding="utf-8")
        return pw_str


def reserve_name(source_path: Path | None, lock_dir: Path, uuid: str, profile: str, username: str, run_tag: str):
    if source_path is None or not source_path.exists():
        return
    with file_lock(lock_dir):
        data = json.loads(source_path.read_text(encoding="utf-8-sig"))
        existing = {r.get("source_name", "").lower() for r in data.get("gmail_name_reservations", [])}
        if username.lower() not in existing:
            data.setdefault("gmail_name_reservations", []).append(
                dict(
                    profile_id=uuid,
                    profile_name=profile,
                    source_name=username,
                    run=run_tag,
                    status="reserved",
                    reserved_at=datetime.now(timezone.utc).isoformat(),
                )
            )
            source_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def verification_url(value):
    url = urlsplit(value)
    return (
        url.scheme == "https"
        and url.netloc == "accounts.google.com"
        and "devicephoneverification" in url.path
    )


def extract_qr_jpeg(page, out_jpg: Path):
    main_loc = page.get_by_role("main")
    qr_im, qr_link = None, None
    for _ in range(8):
        for img in main_loc.locator("img:visible").all():
            src = img.get_attribute("src") or ""
            if not src.startswith("data:image/"):
                continue
            try:
                im = Image.open(io.BytesIO(base64.b64decode(src.split(",", 1)[1]))).convert("RGB")
                for code in zxingcpp.read_barcodes(im):
                    if verification_url(code.text):
                        qr_im, qr_link = im, code.text
                        break
            except Exception:
                continue
            if qr_im:
                break
        if qr_im:
            break
        try:
            page_im = Image.open(io.BytesIO(page.screenshot())).convert("RGB")
            for code in zxingcpp.read_barcodes(page_im):
                if verification_url(code.text):
                    pos = code.position
                    xs = [pos.top_left.x, pos.top_right.x, pos.bottom_right.x, pos.bottom_left.x]
                    ys = [pos.top_left.y, pos.top_right.y, pos.bottom_right.y, pos.bottom_left.y]
                    pad = 24
                    qr_im = page_im.crop((
                        max(0, min(xs) - pad),
                        max(0, min(ys) - pad),
                        min(page_im.width, max(xs) + pad),
                        min(page_im.height, max(ys) + pad),
                    ))
                    qr_link = code.text
                    break
        except Exception:
            pass
        if qr_im:
            break
        page.wait_for_timeout(1000)

    if qr_im is None:
        raise RuntimeError("Could not extract QR image")
    qr_big = qr_im.resize((520, 520), Image.Resampling.NEAREST)
    canvas = Image.new("RGB", (680, 680), (255, 255, 255))
    canvas.paste(qr_big, (80, 80))
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_jpg, format="JPEG", quality=95)
    return qr_link, out_jpg.read_bytes()


def create_to_qr1(
    profile,
    uuid,
    username,
    first,
    last,
    out_jpg: Path,
    status_json: Path,
    master_path: Path,
    source_path: Path | None,
    lock_dir: Path,
    pion_url: str,
    run_tag: str,
):
    email = username + "@gmail.com"
    reserve_name(source_path, lock_dir, uuid, profile, username, run_tag)
    password = get_or_create_password(master_path, lock_dir, email)

    with urllib.request.urlopen(f"{pion_url}/api/profiles/{uuid}/start", timeout=30) as r:
        st = json.loads(r.read().decode("utf-8"))
    cdp = st["data"]["remoteDebuggingAddress"]
    print(f"[{profile}] started at {cdp}", flush=True)

    with sync_playwright() as pw:
        b = pw.chromium.connect_over_cdp(f"http://{cdp}", timeout=15000)
        ctx = b.contexts[0]
        p = ctx.pages[0] if ctx.pages else ctx.new_page()
        p.goto("https://www.youtube.com/", wait_until="domcontentloaded", timeout=30000)
        p.wait_for_timeout(3000)

        if p.locator("button#avatar-btn").count():
            raise RuntimeError(f"[{profile}] already_signed_in_youtube")

        signin = p.locator('a[href*="accounts.google.com/ServiceLogin"]')
        signin.first.wait_for(timeout=15000)
        signin.first.click()
        p.wait_for_timeout(3000)

        def next_page():
            h = p.get_by_role("heading", level=1).inner_text()
            p.get_by_role("main").get_by_role("button", name=re.compile("Tiếp theo|Next", re.I)).click()
            try:
                p.get_by_role("heading", name=h, exact=True).wait_for(state="hidden", timeout=15000)
            except Exception:
                pass

        for _ in range(12):
            p.wait_for_timeout(800)
            if "/sessionexpired" in urlsplit(p.url).path:
                p.get_by_role("button", name=re.compile("Thử lại|Try again", re.I)).click()
                p.wait_for_timeout(2000)
                continue
            h = p.get_by_role("heading", level=1).inner_text()
            print(f"[{profile}] STEP: {h}", flush=True)
            if "xác minh" in h.lower() or "verify" in h.lower():
                break
            if h.lower().strip() in ("đăng nhập", "sign in"):
                btn = p.get_by_role("button", name=re.compile(r"Tạo tài khoản|Create account", re.I))
                if not btn.count():
                    btn = p.get_by_role("button", name=re.compile(r"^Ta", re.I))
                btn.first.click()
                p.get_by_role("menuitem").nth(0).click()
                p.wait_for_timeout(1500)
            elif h == "Tạo Tài khoản Google" or "create your google account" in h.lower():
                p.get_by_role("textbox").nth(0).fill(last)
                p.get_by_role("textbox").nth(1).fill(first)
                next_page()
            elif h == "Thông tin cơ bản" or "basic information" in h.lower():
                p.get_by_role("combobox").nth(0).click()
                p.get_by_role("option").nth(0).click()
                p.get_by_role("combobox").nth(1).click()
                p.get_by_role("option").nth(2).click()
                p.get_by_role("textbox").nth(0).fill("1")
                p.get_by_role("textbox").nth(1).fill("1999")
                next_page()
            elif h == "Sử dụng email hiện tại của bạn":
                p.get_by_role("button", name=re.compile("Gmail")).click()
                p.get_by_role("heading", name=h, exact=True).wait_for(state="hidden", timeout=15000)
            elif "địa chỉ" in h.lower() or "gmail" in h.lower() or "cách bạn" in h.lower():
                if p.get_by_role("radio").count():
                    p.get_by_role("radio").last.click()
                    p.wait_for_timeout(300)
                p.get_by_role("textbox").fill(username)
                next_page()
                if p.get_by_role("heading", level=1).inner_text() == h:
                    raise RuntimeError(f"[{profile}] Stayed on {h}")
            elif "mật khẩu" in h.lower() or "password" in h.lower():
                for tb in p.get_by_role("textbox").all():
                    tb.fill(password)
                next_page()
            else:
                raise RuntimeError(f"[{profile}] Unexpected heading: {h}")

        p.wait_for_timeout(1500)
        h2 = p.get_by_role("heading", level=1).inner_text()
        qr_link, jpg_bytes = extract_qr_jpeg(p, out_jpg)
        print(f"[{profile}] QR1 captured ({len(jpg_bytes)} bytes)", flush=True)

    with file_lock(lock_dir):
        status_json.parent.mkdir(parents=True, exist_ok=True)
        rows = json.loads(status_json.read_text(encoding="utf-8")) if status_json.exists() else []
        rows = [r for r in rows if r["profile"] != profile]
        rows.append({
            "profile": profile,
            "uuid": uuid,
            "email": email,
            "first": first,
            "last": last,
            "cdp": cdp,
            "screen": "verification_screen",
            "heading": h2,
            "saved_links": [qr_link],
            "observed": datetime.now().astimezone().isoformat(timespec="seconds"),
        })
        status_json.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    return cdp, jpg_bytes


async def verify_qr_on_phone(udid: str, jpg_bytes: bytes, tag: str, debug_dir: Path):
    await request(udid, "POST", "/wda/unlock", {}, timeout=6)
    sc = await request(udid, "GET", "/wda/screen", timeout=6)
    sz = (sc.get("value") or sc).get("screenSize") or {}
    sw, sh = sz.get("width", 375), sz.get("height", 667)
    is_plus = sw >= 410
    sx, sy = sw / 375.0, sh / 667.0
    c = await create_using_usbmux(serial=udid, connection_type="USB", autopair=True)
    try:
        async def dcim_count():
            try:
                async with AfcService(c) as afc:
                    return len(await afc.listdir("/DCIM/100APPLE"))
            except Exception:
                return 0

        before_n = await dcim_count()
        await request(udid, "POST", "/wda/apps/launchUnattached", {"bundleId": "com.facebook.WebDriverAgentRunner.xctrunner"}, timeout=8)
        await asyncio.sleep(0.6)
        res = await asyncio.wait_for(raw_post(udid, "/wda/importPhoto", jpg_bytes, "image/jpeg"), 30)
        await asyncio.sleep(0.8)
        after_n = await dcim_count()
        if res.get("http_status") != 200 and after_n <= before_n:
            await request(udid, "POST", "/wda/tap", {"x": round(188 * sx), "y": round(394 * sy)}, timeout=6)
            await asyncio.sleep(1.2)
            res = await asyncio.wait_for(raw_post(udid, "/wda/importPhoto", jpg_bytes, "image/jpeg"), 30)
            await asyncio.sleep(0.8)
            after_n = await dcim_count()
        if res.get("http_status") != 200 and after_n <= before_n:
            debug_dir.mkdir(parents=True, exist_ok=True)
            async with ScreenshotService(c) as svc:
                err_p = debug_dir / f"import_err_{tag.replace(' ', '_')}.png"
                err_p.write_bytes(await svc.take_screenshot())
            raise RuntimeError(f"[{tag}] importPhoto failed and DCIM did not grow: {res}")
    finally:
        await c.close()

    await request(udid, "POST", "/wda/apps/launchUnattached", {"bundleId": "com.apple.mobilesafari"}, timeout=8)
    await asyncio.sleep(0.8)
    if is_plus:
        await request(udid, "POST", "/wda/unlock", {}, timeout=6)
        await request(udid, "POST", "/wda/tap", {"x": 365, "y": 667}, timeout=6)  # Reload toolsurf (414x736)
        await asyncio.sleep(2.5)
        await request(udid, "POST", "/wda/tap", {"x": 110, "y": 250}, timeout=6)  # Click to Upload (50% zoom)
        await asyncio.sleep(1.0)
        await request(udid, "POST", "/wda/tap", {"x": 200, "y": 275}, timeout=6)  # Photo Library
        await asyncio.sleep(1.6)
        await request(udid, "POST", "/wda/tap", {"x": 68, "y": 215}, timeout=6)   # Newest photo
        await asyncio.sleep(1.2)
        await request(udid, "POST", "/wda/tap", {"x": 378, "y": 68}, timeout=6)   # Done
        await asyncio.sleep(3.2)
        await request(udid, "POST", "/wda/unlock", {}, timeout=6)
        await request(udid, "POST", "/wda/tap", {"x": 355, "y": 220}, timeout=6)  # Open Link
        await asyncio.sleep(7.0)
        await request(udid, "POST", "/wda/unlock", {}, timeout=6)
        await request(udid, "POST", "/wda/tap", {"x": 280, "y": 420}, timeout=6)  # Dismiss prompt / safe space
        await asyncio.sleep(0.8)
        await request(udid, "POST", "/wda/tap", {"x": 207, "y": 650}, timeout=6)  # Scroll down pill if needed
        await asyncio.sleep(1.5)
        await request(udid, "POST", "/wda/tap", {"x": 322, "y": 650}, timeout=6)  # Phải, tiếp tục
        await asyncio.sleep(3.5)
        await request(udid, "POST", "/wda/tap", {"x": 385, "y": 63}, timeout=5)   # Close X
    else:
        await request(udid, "POST", "/wda/tap", {"x": 330, "y": 597}, timeout=6)  # Reload toolsurf (375x667)
        await asyncio.sleep(2.5)
        await request(udid, "POST", "/wda/tap", {"x": 187, "y": 270}, timeout=6)  # Click to Upload (50% zoom)
        await asyncio.sleep(1.0)
        await request(udid, "POST", "/wda/tap", {"x": 205, "y": 296}, timeout=6)  # Photo Library
        await asyncio.sleep(1.6)
        await request(udid, "POST", "/wda/tap", {"x": 62, "y": 210}, timeout=6)   # Newest photo
        await asyncio.sleep(1.2)
        await request(udid, "POST", "/wda/tap", {"x": 342, "y": 68}, timeout=6)   # Done
        await asyncio.sleep(2.6)
        await request(udid, "POST", "/wda/tap", {"x": 316, "y": 435}, timeout=6)  # Open Link
        await asyncio.sleep(7.0)
        await request(udid, "POST", "/wda/tap", {"x": 255, "y": 402}, timeout=6)  # Dismiss Notif prompt
        await asyncio.sleep(0.8)
        await request(udid, "POST", "/wda/tap", {"x": 187, "y": 622}, timeout=6)  # Scroll down pill if needed
        await asyncio.sleep(1.8)
        await request(udid, "POST", "/wda/tap", {"x": 284, "y": 622}, timeout=6)  # Phải, tiếp tục
        await asyncio.sleep(3.5)
        await request(udid, "POST", "/wda/tap", {"x": 347, "y": 63}, timeout=5)   # Close X
    await asyncio.sleep(0.5)
    print(f"[{tag}] Phone verification sequence completed!", flush=True)


def wait_pc_advanced_from_qr1(cdp, timeout_s=25):
    with sync_playwright() as pw:
        b = pw.chromium.connect_over_cdp(f"http://{cdp}", timeout=10000)
        p = next(pg for c in b.contexts for pg in c.pages if "accounts.google.com" in pg.url or "youtube.com" in pg.url)
        for _ in range(timeout_s):
            if "crossflowverification" not in p.url:
                print(f"PC advanced to: {p.url[:100]}", flush=True)
                return True
            p.wait_for_timeout(1000)
    return False


def click_retry_and_get_new_qr1(cdp, out_jpg: Path):
    with sync_playwright() as pw:
        b = pw.chromium.connect_over_cdp(f"http://{cdp}", timeout=10000)
        p = next(pg for c in b.contexts for pg in c.pages if "accounts.google.com" in pg.url or "youtube.com" in pg.url)
        retry_btn = p.get_by_role("button", name=re.compile(r"Thử lại|Try again", re.I))
        if not retry_btn.count():
            retry_btn = p.get_by_text("Thử lại", exact=True)
        if not retry_btn.count():
            raise RuntimeError(f"Retry button 'Thử lại' not found on {p.url}")
        retry_btn.first.click()
        p.wait_for_timeout(2000)
        return extract_qr_jpeg(p, out_jpg)


def main():
    ap = argparse.ArgumentParser(description="End-to-end Gmail creation via PionLogin + USB iPhone QR pipeline.")
    ap.add_argument("--profile", required=True)
    ap.add_argument("--uuid", required=True)
    ap.add_argument("--username", required=True)
    ap.add_argument("--first", required=True)
    ap.add_argument("--last", required=True)
    ap.add_argument("--slot", required=True, help="Primary phone slot for QR1 (max 2 QR1 verifications per phone)")
    ap.add_argument("--udid", required=True, help="Primary phone UDID for QR1")
    ap.add_argument("--qr2-slot", default=None, help="Phone slot for QR2 (unlimited scans allowed)")
    ap.add_argument("--qr2-udid", default=None, help="Phone UDID for QR2")
    ap.add_argument("--retry-phones", default="", help="Comma-separated slot:udid pairs for QR1 retry on SMS/error")
    ap.add_argument("--batch-dir", required=True)
    ap.add_argument("--recovery-email", default=os.environ.get("GMAIL_RECOVERY_EMAIL", ""))
    ap.add_argument("--ext-id", default=os.environ.get("PASSKEY_EXT_ID", ""), help="Optional Passkey extension ID")
    ap.add_argument("--pion-url", default="http://localhost:22222")
    ap.add_argument("--master-txt", default="./outputs/DANH-SACH-GMAIL-MASTER.txt")
    ap.add_argument("--detail-json", default="./outputs/DANH-SACH-GMAIL-CHITIET.json")
    ap.add_argument("--source-json", default="", help="Optional instagram_username_source.json to reserve name")
    ap.add_argument("--run-tag", default="batch-gmail-qr")
    args = ap.parse_args()

    if not args.recovery_email:
        raise RuntimeError("Missing --recovery-email or GMAIL_RECOVERY_EMAIL env var")

    qr2_slot = args.qr2_slot or args.slot
    qr2_udid = args.qr2_udid or args.udid
    retry_list = []
    if args.retry_phones.strip():
        for item in args.retry_phones.split(","):
            if ":" in item:
                rs, ru = item.strip().split(":", 1)
                retry_list.append((rs.strip(), ru.strip()))

    batch_dir = Path(args.batch_dir)
    batch_dir.mkdir(parents=True, exist_ok=True)
    artifacts_dir = batch_dir / "artifacts"
    status_json = batch_dir / "TRANG-THAI-VA-LINK.json"
    lock_dir = batch_dir / "state.lock"
    master_path = Path(args.master_txt)
    source_path = Path(args.source_json) if args.source_json else None
    slug = args.profile.replace(" ", "_").lower()
    qr1_jpg = artifacts_dir / f"{slug}_qr1.jpg"
    qr2_jpg = artifacts_dir / f"{slug}_qr2.jpg"
    post_shot = artifacts_dir / f"{slug}_post_qr.png"

    cdp, jpg1 = create_to_qr1(
        args.profile,
        args.uuid,
        args.username,
        args.first,
        args.last,
        qr1_jpg,
        status_json,
        master_path,
        source_path,
        lock_dir,
        args.pion_url,
        args.run_tag,
    )
    # Use SelectorEventLoop locally around pymobiledevice3 USB calls so Playwright keeps ProactorEventLoop on Windows
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.run(verify_qr_on_phone(args.udid, jpg1, f"{args.profile} QR1 @ {args.slot}", artifacts_dir))

    advanced = wait_pc_advanced_from_qr1(cdp)
    if not advanced:
        print(f"[{args.profile}] PHONE {args.slot} DID NOT ADVANCE QR1 (SMS/error). Attempting 'Thử lại'...", flush=True)
        for rs, ru in retry_list:
            _, jpg1_new = click_retry_and_get_new_qr1(cdp, qr1_jpg)
            print(f"[{args.profile}] Retrying QR1 on slot {rs}...", flush=True)
            with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
                runner.run(verify_qr_on_phone(ru, jpg1_new, f"{args.profile} QR1 RETRY @ {rs}", artifacts_dir))
            if wait_pc_advanced_from_qr1(cdp):
                advanced = True
                break
            print(f"[{args.profile}] PHONE {rs} ALSO DID NOT ADVANCE QR1 (SMS/error).", flush=True)
        if not advanced:
            raise RuntimeError(f"[{args.profile}] PC did not advance after QR1 (primary {args.slot} + retries)")

    proc = subprocess.run(
        [sys.executable, str(POST_QR), "--cdp", f"http://{cdp}", "--shot", str(post_shot), "--recovery-email", args.recovery_email],
        capture_output=True,
        text=True,
    )
    print(proc.stdout, flush=True)
    if proc.stderr:
        print("POST_QR STDERR:", proc.stderr, flush=True)
    if proc.returncode != 0:
        raise RuntimeError(f"[{args.profile}] post_qr_flow failed")

    if "QR2_LINK=" in proc.stdout:
        with sync_playwright() as pw:
            b = pw.chromium.connect_over_cdp(f"http://{cdp}", timeout=10000)
            p = next(pg for c in b.contexts for pg in c.pages if "accounts.google.com" in pg.url)
            _, jpg2 = extract_qr_jpeg(p, qr2_jpg)
        with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
            runner.run(verify_qr_on_phone(qr2_udid, jpg2, f"{args.profile} QR2 @ {qr2_slot}", artifacts_dir))
        with sync_playwright() as pw:
            b = pw.chromium.connect_over_cdp(f"http://{cdp}", timeout=10000)
            for _ in range(20):
                urls = [pg.url for c in b.contexts for pg in c.pages]
                if any("youtube.com" in u and "oops" not in u for u in urls):
                    break
                b.contexts[0].pages[0].wait_for_timeout(1000)

    email = args.username + "@gmail.com"
    subprocess.run(
        [
            sys.executable,
            str(COMPLETE_SCRIPT),
            "--profile", args.profile,
            "--uuid", args.uuid,
            "--email", email,
            "--first", args.first,
            "--last", args.last,
            "--cdp", cdp,
            "--status-json", str(status_json),
            "--master-txt", str(master_path),
            "--detail-json", str(args.detail_json),
            "--recovery-email", args.recovery_email,
            "--ext-id", args.ext_id,
            "--pion-url", args.pion_url,
            "--lock-dir", str(lock_dir),
        ],
        check=True,
    )


if __name__ == "__main__":
    main()
