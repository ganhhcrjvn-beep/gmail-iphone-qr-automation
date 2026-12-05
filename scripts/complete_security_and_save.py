import argparse
import json
import os
import re
import time
import urllib.request
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright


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


def load_password(master_path: Path, email: str) -> str:
    for line in master_path.read_text(encoding="utf-8").splitlines():
        parts = line.strip().split("|")
        if parts and parts[0] == email and len(parts) >= 2 and parts[1]:
            return parts[1]
    raise RuntimeError(f"Password not found for {email} in {master_path}")


def save_all(
    profile,
    uuid,
    email,
    pw_val,
    first,
    last,
    recovery_email,
    twofa_secret,
    twofa_status,
    passkey_list,
    gmail_ok,
    yt_ok,
    master_path: Path,
    detail_path: Path,
    status_json_path: Path,
    lock_dir: Path,
    twofa_err=None,
):
    with file_lock(lock_dir):
        passkey_compact = json.dumps(passkey_list, separators=(",", ":"), ensure_ascii=False) if passkey_list else "[]"
        twofa_col = twofa_secret if twofa_secret else f"2FA_CHUA_BAT({twofa_status})"
        today = datetime.now().strftime("%Y-%m-%d")

        master_path.parent.mkdir(parents=True, exist_ok=True)
        lines = master_path.read_text(encoding="utf-8").splitlines() if master_path.exists() else []
        new_lines = []
        replaced = False
        row_line = f"{email}|{pw_val}|{recovery_email}|{twofa_col}|{today}|{first} {last} 01/01/1999 ({profile})|{passkey_compact}"
        for line in lines:
            if line.startswith(email + "|"):
                new_lines.append(row_line)
                replaced = True
            else:
                new_lines.append(line)
        if not replaced:
            new_lines.append(row_line)
        master_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")

        record = {
            "profile": profile,
            "profile_uuid": uuid,
            "email": email,
            "password": pw_val,
            "recovery_email": recovery_email,
            "2fa_secret": twofa_secret,
            "2fa_status": twofa_status,
            "2fa_error": twofa_err,
            "passkey_created": bool(passkey_list),
            "passkey_json": passkey_list,
            "account_info": {
                "first_name": first,
                "last_name": last,
                "dob": "1999-01-01",
                "gender": "Không muốn trả lời",
            },
            "created_date": today,
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "youtube_verified": yt_ok,
            "gmail_inbox_verified": gmail_ok,
        }
        detail_path.parent.mkdir(parents=True, exist_ok=True)
        existing = json.loads(detail_path.read_text(encoding="utf-8")) if detail_path.exists() else []
        existing = [r for r in existing if r.get("email") != email]
        existing.append(record)
        detail_path.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")

        status_json_path.parent.mkdir(parents=True, exist_ok=True)
        st = json.loads(status_json_path.read_text(encoding="utf-8")) if status_json_path.exists() else []
        for row in st:
            if row["profile"] == profile:
                row["screen"] = "completed_2fa_and_passkey_enabled" if twofa_status == "enabled" else f"completed_{twofa_status}"
                row["heading"] = f"Gmail: {gmail_ok}, 2FA: {twofa_status}"
                row["observed"] = datetime.now().astimezone().isoformat(timespec="seconds")
        status_json_path.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description="Verify YouTube & Gmail inbox, configure Passkey + 2FA TOTP, and persist results.")
    ap.add_argument("--profile", required=True)
    ap.add_argument("--uuid", required=True)
    ap.add_argument("--email", required=True)
    ap.add_argument("--first", required=True)
    ap.add_argument("--last", required=True)
    ap.add_argument("--cdp", required=True)
    ap.add_argument("--status-json", required=True)
    ap.add_argument("--master-txt", default="./outputs/DANH-SACH-GMAIL-MASTER.txt")
    ap.add_argument("--detail-json", default="./outputs/DANH-SACH-GMAIL-CHITIET.json")
    ap.add_argument("--recovery-email", default=os.environ.get("GMAIL_RECOVERY_EMAIL", ""))
    ap.add_argument("--ext-id", default=os.environ.get("PASSKEY_EXT_ID", ""), help="Optional Chrome Passkey authenticator extension ID")
    ap.add_argument("--pion-url", default="http://localhost:22222")
    ap.add_argument("--lock-dir", default="./outputs/state.lock")
    args = ap.parse_args()

    master_path = Path(args.master_txt)
    detail_path = Path(args.detail_json)
    status_json_path = Path(args.status_json)
    lock_dir = Path(args.lock_dir)

    pw_val = load_password(master_path, args.email)
    twofa_secret = None
    twofa_status = "not_started"
    twofa_err = None
    passkey_list = []
    gmail_ok = False
    yt_ok = False

    with sync_playwright() as pw:
        b = pw.chromium.connect_over_cdp(f"http://{args.cdp}", timeout=10000)
        ctx = b.contexts[0]
        p = next(
            pg for pg in ctx.pages
            if urlsplit(pg.url).hostname and (
                "youtube.com" in urlsplit(pg.url).hostname or "google.com" in urlsplit(pg.url).hostname
            )
        )
        p.wait_for_timeout(1000)
        print("START URL:", p.url, flush=True)

        if "youtube.com" not in (urlsplit(p.url).hostname or ""):
            p.goto("https://www.youtube.com/", wait_until="domcontentloaded", timeout=30000)
            p.wait_for_timeout(2500)
        if p.locator("button#avatar-btn").count():
            yt_ok = True
        print("YT logged in:", yt_ok, flush=True)

        g = ctx.new_page()
        g.goto("https://mail.google.com/", wait_until="domcontentloaded", timeout=30000)
        g.wait_for_timeout(4000)
        print("GMAIL:", g.url[:80], g.title(), flush=True)
        gmail_ok = "mail.google.com" in g.url and args.email in g.title()

        p.bring_to_front()
        p.goto("https://myaccount.google.com/security?nlr=1", wait_until="domcontentloaded", timeout=30000)
        p.wait_for_timeout(2500)
        p.get_by_text("Xác minh 2 bước", exact=True).first.click()
        p.wait_for_timeout(3000)

        if "accounts.google.com" in p.url:
            inp = p.locator('input[type="password"]')
            if inp.count():
                inp.first.fill(pw_val)
                p.get_by_role("button", name=re.compile("Tiếp theo|Next", re.I)).click()
                p.wait_for_timeout(3500)

        print("TWOSV URL:", p.url[:140], flush=True)
        if "rejected" in p.url or "Chúng tôi không thể xác minh danh tính" in p.locator("body").inner_text(timeout=4000):
            twofa_status = "rejected"
            twofa_err = "accounts.google.com/v3/signin/rejected"
            print("2FA REJECTED by Google; skipping 2SV.", flush=True)
        else:
            # 1) Create & export Passkey via virtual authenticator extension
            add_pk = p.get_by_text("Thêm khoá truy cập", exact=True)
            if add_pk.count():
                add_pk.first.click()
                p.wait_for_timeout(2500)
                pk_btn = p.get_by_role("button", name=re.compile("khoá truy cập", re.I))
                if pk_btn.count():
                    pk_btn.first.click()
                    p.wait_for_timeout(3000)
                    cont = p.get_by_role("button", name=re.compile("Tiếp tục|Continue", re.I))
                    if cont.count():
                        cont.first.click()
                        p.wait_for_timeout(3500)
                done_btn = p.get_by_text("Xong", exact=True)
                if done_btn.count():
                    done_btn.last.click(force=True)
                    p.wait_for_timeout(1200)
                if p.locator('[role="dialog"]').count():
                    p.keyboard.press("Escape")
                    p.wait_for_timeout(800)

                if args.ext_id:
                    ext_page = ctx.new_page()
                    ext_page.goto(f"chrome-extension://{args.ext_id}/popup.html", wait_until="domcontentloaded", timeout=10000)
                    ext_page.wait_for_timeout(800)
                    exp = ext_page.evaluate("""() => new Promise((res) => {
                        chrome.runtime.sendMessage({ type: 'vauth-export' }, r => res(r));
                    })""")
                    ext_page.close()
                    all_pks = exp.get("result", []) if isinstance(exp, dict) else []
                    passkey_list = [pk for pk in all_pks if pk.get("userName") == args.email] or all_pks[-1:]
                    print("Passkey exported count:", len(passkey_list), flush=True)
                else:
                    print("PASSKEY_EXPORT_SKIPPED (no --ext-id provided)", flush=True)

            # 2) Add TOTP Authenticator & enable 2-Step Verification
            p.bring_to_front()
            auth_add = p.get_by_text("Thêm ứng dụng xác thực", exact=True)
            if auth_add.count():
                auth_add.first.click()
                p.wait_for_timeout(2500)
                cant_loc = p.get_by_text(re.compile(r"không thể quét|không quét được|Can't scan", re.I))
                if not cant_loc.count():
                    setup_btn = p.get_by_role("button", name=re.compile(r"Thiết lập ứng dụng|Set up authenticator", re.I))
                    if setup_btn.count():
                        setup_btn.first.click()
                        p.wait_for_timeout(2000)
                    cant_loc = p.get_by_text(re.compile(r"không thể quét|không quét được|Can't scan", re.I))
                cant_loc.first.click()
                p.wait_for_timeout(2000)

                body_txt = p.locator("body").inner_text(timeout=5000)
                matches = re.findall(r"(?:[a-z2-7A-Z]{4}\s+){3,}[a-z2-7A-Z]{4}", body_txt)
                if not matches:
                    matches = re.findall(r"\b[A-Z2-7]{16,64}\b", body_txt.replace(" ", ""))
                twofa_secret = re.sub(r"\s+", "", matches[0]).upper() if matches else None
                if not twofa_secret:
                    raise RuntimeError("Failed to extract 2FA secret")
                print("EXTRACTED_SECRET: [REDACTED]", flush=True)

                p.get_by_role("button", name=re.compile(r"^Tiếp theo$|^Next$", re.I)).last.click()
                p.wait_for_timeout(1500)

                live = ctx.new_page()
                live.goto("https://2fa.live/", wait_until="domcontentloaded", timeout=30000)
                live.wait_for_timeout(1500)
                live.locator("#listToken").fill(twofa_secret)
                live.locator("#submit").click()
                live.wait_for_timeout(1500)
                out_val = live.locator("#output").input_value()
                otp = out_val.strip().split("|")[-1].strip()
                live.close()

                p.bring_to_front()
                p.get_by_role("textbox").last.fill(otp)
                p.get_by_role("button", name=re.compile(r"Xác minh|Verify", re.I)).last.click()
                p.wait_for_timeout(3000)

                rapt = parse_qs(urlsplit(p.url).query).get("rapt", [""])[0]
                p.goto(f"https://myaccount.google.com/signinoptions/twosv?rapt={rapt}" if rapt else "https://myaccount.google.com/signinoptions/twosv", wait_until="domcontentloaded", timeout=30000)
                p.wait_for_timeout(2500)
                turn_on = p.get_by_role("button", name=re.compile(r"Bật tính năng Xác minh 2 bước|Turn on 2-Step Verification", re.I))
                if turn_on.count():
                    turn_on.first.click()
                    p.wait_for_timeout(2500)
                    skip = p.get_by_role("button", name=re.compile(r"^Bỏ qua$|^Skip$", re.I))
                    if skip.count():
                        skip.last.click()
                        p.wait_for_timeout(2500)
                    conf = p.get_by_role("button", name=re.compile(r"^Bật$|^Turn on$|^Xong$|^Done$", re.I))
                    if conf.count():
                        conf.last.click()
                        p.wait_for_timeout(2000)

                final_txt = p.locator("body").inner_text(timeout=5000)
                twofa_status = "enabled" if ("Tắt Xác minh 2 bước" in final_txt or "được bảo vệ" in final_txt) else "check_needed"
                print("FINAL 2SV STATUS:", twofa_status, flush=True)

    save_all(
        args.profile,
        args.uuid,
        args.email,
        pw_val,
        args.first,
        args.last,
        args.recovery_email,
        twofa_secret,
        twofa_status,
        passkey_list,
        gmail_ok,
        yt_ok,
        master_path,
        detail_path,
        status_json_path,
        lock_dir,
        twofa_err,
    )
    print("SAVED ALL FOR", args.profile, flush=True)
    try:
        with urllib.request.urlopen(f"{args.pion_url}/api/profiles/{args.uuid}/close", timeout=15) as r:
            print("CLOSED PROFILE:", args.profile, r.read().decode("utf-8"), flush=True)
    except Exception as e:
        print("CLOSE ERR:", args.profile, e, flush=True)


if __name__ == "__main__":
    main()
