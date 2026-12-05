import argparse
import base64
import io
import os
import re
from urllib.parse import urlsplit

from PIL import Image
from playwright.sync_api import sync_playwright
import zxingcpp


def verification_url(value):
    url = urlsplit(value)
    return (
        url.scheme == "https"
        and url.netloc == "accounts.google.com"
        and "devicephoneverification" in url.path
    )


def extract_qr_link(page):
    main_loc = page.get_by_role("main")
    if not main_loc.count():
        return None
    main_txt = main_loc.inner_text(timeout=4000)
    cands = main_loc.locator("a[href]:visible").evaluate_all("(a) => a.map(x => x.href)")
    cands += re.findall(r"""https://[^\s<>"']+""", main_txt)
    for cu in cands:
        if verification_url(cu):
            return cu
    for img in main_loc.locator("img:visible").all():
        src = img.get_attribute("src") or ""
        raw = (
            base64.b64decode(src.split(",", 1)[1])
            if src.startswith("data:image/png;base64,")
            else img.screenshot(timeout=5000)
        )
        for code in zxingcpp.read_barcodes(Image.open(io.BytesIO(raw))):
            if verification_url(code.text):
                return code.text
    return None


def main():
    ap = argparse.ArgumentParser(description="Advance Google signup after QR1 through recovery, terms, and optional QR2.")
    ap.add_argument("--cdp", required=True)
    ap.add_argument("--shot", required=True)
    ap.add_argument("--recovery-email", default=os.environ.get("GMAIL_RECOVERY_EMAIL", ""))
    args = ap.parse_args()

    if not args.recovery_email:
        raise RuntimeError("Missing --recovery-email or GMAIL_RECOVERY_EMAIL env var")

    with sync_playwright() as pw:
        b = pw.chromium.connect_over_cdp(args.cdp, timeout=10000)
        p = next(
            pg for c in b.contexts for pg in c.pages
            if urlsplit(pg.url).hostname and (
                "google.com" in urlsplit(pg.url).hostname or "youtube.com" in urlsplit(pg.url).hostname
            )
        )

        for step in range(18):
            p.wait_for_timeout(1200)
            host = urlsplit(p.url).hostname or ""
            path = urlsplit(p.url).path or ""
            print(f"[{step}] URL: {host}{path}", flush=True)

            if "youtube.com" in host:
                body_txt = p.locator("body").inner_text(timeout=5000)
                if "oops" in path.lower() or "oops" in body_txt.lower() or "sự cố" in body_txt.lower() or "signin" in path.lower():
                    p.goto("https://www.youtube.com/", wait_until="domcontentloaded", timeout=30000)
                    p.wait_for_timeout(3000)
                signin = p.locator('a[href*="accounts.google.com/ServiceLogin"]')
                if signin.count():
                    print("Clicking Sign in on YouTube...", flush=True)
                    signin.first.click()
                    p.wait_for_timeout(3500)
                    continue
                print("YT_LOGGED_IN", flush=True)
                break

            if "google.com" in host:
                try:
                    h = p.get_by_role("heading", level=1).inner_text(timeout=4000)
                except Exception:
                    h = ""
                main_loc = p.get_by_role("main")
                main_txt = main_loc.inner_text(timeout=4000) if main_loc.count() else p.locator("body").inner_text(timeout=4000)
                print(f"  H1: {h!r}", flush=True)

                if "thêm email khôi phục" in h.lower() or "recovery email" in h.lower():
                    p.get_by_role("textbox").fill(args.recovery_email)
                    p.get_by_role("main").get_by_role("button", name=re.compile("Tiếp theo|Next", re.I)).click()
                    p.wait_for_timeout(1500)
                elif "thêm số điện thoại" in h.lower() or "add phone number" in h.lower():
                    p.get_by_role("main").get_by_role("button", name=re.compile("Bỏ qua|Skip", re.I)).click()
                    p.wait_for_timeout(1500)
                elif "xem lại thông tin" in h.lower() or "review your account" in h.lower():
                    p.get_by_role("main").get_by_role("button", name=re.compile("Tiếp theo|Next", re.I)).click()
                    p.wait_for_timeout(1500)
                elif "quyền riêng tư" in h.lower() or "privacy" in h.lower() or "điều khoản" in h.lower():
                    p.get_by_role("button", name=re.compile("Tôi đồng ý|I agree", re.I)).first.click()
                    p.wait_for_timeout(2500)
                elif "video selfie" in main_txt.lower():
                    later = p.get_by_role("link", name=re.compile("Để sau|Not now|Skip", re.I))
                    if not later.count():
                        later = p.get_by_role("button", name=re.compile("Để sau|Not now|Skip", re.I))
                    later.first.click()
                    p.wait_for_timeout(3000)
                elif "chọn cách xác minh" in main_txt.lower() or p.get_by_text("Quét mã QR", exact=True).count():
                    if "qrcode" not in path.lower() and p.get_by_text("Quét mã QR", exact=True).count():
                        print("Selecting Quét mã QR...", flush=True)
                        p.get_by_text("Quét mã QR", exact=True).first.click()
                        p.wait_for_timeout(3000)
                    qr2 = extract_qr_link(p)
                    if qr2:
                        m_short = re.search(r"g\.co/verify/\S+", p.get_by_role("main").inner_text())
                        print("SHORT_LINK=" + (m_short.group(0) if m_short else ""), flush=True)
                        print("QR2_LINK=" + qr2, flush=True)
                        break
                    print("QR selection screen without decoded link yet:", main_txt[:400])
                    break
                else:
                    qr2 = extract_qr_link(p)
                    if qr2:
                        print("QR2_LINK=" + qr2, flush=True)
                        break
                    print("STOPPED_SCREEN:", h, main_txt[:600])
                    break

        p.screenshot(path=args.shot)
        print("Saved screenshot:", args.shot)


if __name__ == "__main__":
    main()
