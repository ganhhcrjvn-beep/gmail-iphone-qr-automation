import argparse
import asyncio
import json
import sys
from pathlib import Path

asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from usb_ios import apple_mux_compat  # noqa: F401
from pymobiledevice3.exceptions import ConnectionTerminatedError
from pymobiledevice3.lockdown import create_using_usbmux
from pymobiledevice3.services.amfi import AmfiService
from pymobiledevice3.services.installation_proxy import InstallationProxyService
from pymobiledevice3.services.mobile_activation import MobileActivationService
from pymobiledevice3.services.mobile_config import MobileConfigService
from pymobiledevice3.services.mobilebackup2 import Mobilebackup2Service
from pymobiledevice3.usbmux import list_devices

SKIP_KEYS = [
    "Accessibility", "AccessibilityAppearance", "ActionButton", "AdditionalPrivacySettings",
    "AgeBasedSafetySettings", "All", "Android", "AppStore", "Appearance", "AppearanceSubtitle",
    "AppleID", "AppleIDSubtitle", "AppleTVSubtitle", "Avatar", "Biometric", "CameraButton",
    "CloudStorage", "DataSubtitle", "DeviceProtection", "DeviceToDeviceMigration", "Display",
    "DisplayTone", "EnableLockdownMode", "ExpressLanguage", "FileVault", "HomeButtonSensitivity",
    "Intelligence", "IntendedUser", "Keyboard", "Language", "LanguageAndLocale", "Location",
    "LockdownMode", "MessagingActivationUsingPhoneNumber", "Multitasking", "OSShowcase",
    "OnBoarding", "OnboardingSubtitle", "Passcode", "Payment", "PreferredLang",
    "PreferredLanguage", "Privacy", "PrivacySubtitle", "Region", "Registration", "Restore",
    "RestoreCompleted", "SIMSetup", "Safety", "SafetyAndHandling", "ScreenSaver", "ScreenTime",
    "SecuritySubtitle", "Siri", "SoftwareUpdate", "SpokenLanguage", "TOS", "TVHomeScreenSync",
    "TVProviderSignIn", "TVRoom", "TapToSetup", "TermsOfAddress", "Tips", "Tone", "TouchID",
    "TrueToneDisplay", "UnlockWithWatch", "UpdateCompleted", "Wallpaper", "WatchMigration",
    "WebContentFiltering", "Welcome", "WiFi", "Zoom", "iCloudDiagnostics", "iCloudStorage",
    "iMessageAndFaceTime",
]


async def usb_serials():
    devs = await list_devices()
    return {d.serial for d in devs if d.connection_type == "USB"}


async def wait_reboot(udid: str, tag: str, disappear_timeout=60, reappear_timeout=240):
    print(f"[{tag}] Waiting for device to disconnect...", flush=True)
    for _ in range(int(disappear_timeout / 2)):
        await asyncio.sleep(2.0)
        try:
            if udid not in await usb_serials():
                print(f"[{tag}] Disconnected (rebooting)...", flush=True)
                break
        except Exception:
            pass

    await asyncio.sleep(5.0)
    print(f"[{tag}] Waiting for device to reconnect on USB...", flush=True)
    for _ in range(int(reappear_timeout / 3)):
        await asyncio.sleep(3.0)
        try:
            if udid in await usb_serials():
                await asyncio.sleep(4.0)
                print(f"[{tag}] Reconnected on USB!", flush=True)
                return True
        except Exception:
            pass
    raise TimeoutError(f"[{tag}] Device {udid} did not reappear on USB within {reappear_timeout}s")


async def apply_purplebuddy(c):
    for k, v in (("ForceNoBuddy", True), ("SetupDone", True), ("SetupFinishedAllSteps", True), ("SetupVersion", 11)):
        try:
            await c.set_value(v, domain="com.apple.purplebuddy", key=k)
        except Exception:
            pass


async def process_device(udid: str, target_name: str, skip_erase: bool, wifi_ssid: str, wifi_pass: str, panda_ipa: Path | None):
    tag = f"{target_name} ({udid[-6:]})"

    if not skip_erase:
        cur_usb = await usb_serials()
        if udid not in cur_usb:
            await wait_reboot(udid, tag, disappear_timeout=5, reappear_timeout=260)
        else:
            c0 = await create_using_usbmux(serial=udid, connection_type="USB", autopair=False)
            try:
                cur_act = str(c0.all_values.get("ActivationState") or "")
            finally:
                await c0.close()
            if cur_act == "Unactivated":
                print(f"[{tag}] Already Unactivated — skipping Erase", flush=True)
            else:
                c = await create_using_usbmux(serial=udid, connection_type="USB", autopair=True)
                erased = False
                try:
                    try:
                        fmi = await c.get_value(domain="com.apple.fmip", key="IsAssociated")
                        if fmi:
                            raise RuntimeError(f"[{tag}] Find My iPhone is ON — aborting erase")
                    except RuntimeError:
                        raise
                    except Exception:
                        pass

                    try:
                        async with Mobilebackup2Service(c) as mb:
                            await mb.erase_device()
                        erased = True
                    except (ConnectionTerminatedError, asyncio.IncompleteReadError):
                        erased = True
                    except Exception:
                        async with MobileConfigService(c) as mc:
                            await mc.erase_device()
                        erased = True
                finally:
                    try:
                        await c.close()
                    except Exception:
                        pass
                if erased:
                    await wait_reboot(udid, tag, disappear_timeout=45, reappear_timeout=260)

    for attempt in range(8):
        try:
            c = await create_using_usbmux(serial=udid, connection_type="USB", autopair=False)
            try:
                act_state = str(c.all_values.get("ActivationState") or await c.get_value(key="ActivationState") or "")
                if act_state not in ("Activated", "FactoryActivated", "WildcardActivated"):
                    ma = MobileActivationService(c)
                    await ma.activate(skip_apple_id_query=True)
                    print(f"[{tag}] Apple Activation succeeded!", flush=True)
                break
            finally:
                await c.close()
        except Exception as e:
            print(f"[{tag}] Activate retry {attempt+1}: {e}", flush=True)
            await asyncio.sleep(4.0)
    else:
        raise RuntimeError(f"[{tag}] Could not activate device")

    await asyncio.sleep(2.0)

    c = await create_using_usbmux(serial=udid, connection_type="USB", autopair=True, pair_timeout=25)
    try:
        await c.set_value(target_name, key="DeviceName")
        for dom, k, v in (
            ("com.apple.international", "Language", "vi"),
            ("com.apple.international", "Locale", "vi_VN"),
            (None, "TimeZone", "Asia/Ho_Chi_Minh"),
            (None, "Uses24HourClock", True),
        ):
            try:
                await c.set_value(v, domain=dom, key=k)
            except Exception:
                pass

        await apply_purplebuddy(c)
        async with MobileConfigService(c) as mc:
            await mc.set_cloud_configuration({
                "AllowPairing": True,
                "CloudConfigurationUIComplete": True,
                "ConfigurationSource": 2,
                "ConfigurationWasApplied": True,
                "IsMDMUnremovable": False,
                "IsMandatory": False,
                "IsSupervised": False,
                "PostSetupProfileWasInstalled": True,
                "SkipSetup": SKIP_KEYS,
            })

        if wifi_ssid:
            async with MobileConfigService(c) as mc2:
                await mc2.install_wifi_profile(
                    "WPA",
                    wifi_ssid,
                    wifi_pass,
                    disable_association_mac_randomization=True,
                )

        await apply_purplebuddy(c)
        await c.set_value(target_name, key="DeviceName")
    finally:
        await c.close()

    await asyncio.sleep(2.0)

    c = await create_using_usbmux(serial=udid, connection_type="USB", autopair=True)
    need_dev_reboot = False
    try:
        try:
            dm = bool(await c.get_value(domain="com.apple.security.mac.amfi", key="DeveloperModeStatus"))
        except Exception:
            dm = False
        if not dm:
            amfi = AmfiService(c)
            await amfi.enable_developer_mode(enable_post_restart=False)
            need_dev_reboot = True
    finally:
        await c.close()

    if need_dev_reboot:
        await wait_reboot(udid, tag, disappear_timeout=45, reappear_timeout=180)
        for _ in range(5):
            try:
                c = await create_using_usbmux(serial=udid, connection_type="USB", autopair=True, pair_timeout=20)
                try:
                    amfi = AmfiService(c)
                    await amfi.enable_developer_mode_post_restart()
                    break
                finally:
                    await c.close()
            except Exception:
                await asyncio.sleep(4.0)

    if panda_ipa and panda_ipa.exists():
        c = await create_using_usbmux(serial=udid, connection_type="USB", autopair=True)
        try:
            async with InstallationProxyService(c) as inst:
                apps = await inst.get_apps(application_type="User")
                if "com.facebook.WebDriverAgentRunner.xctrunner" not in apps:
                    await inst.install_from_local(str(panda_ipa))
                apps2 = await inst.get_apps(application_type="User")
                has_panda = "com.facebook.WebDriverAgentRunner.xctrunner" in apps2
            final_name = c.all_values.get("DeviceName", "")
            final_dm = bool(await c.get_value(domain="com.apple.security.mac.amfi", key="DeveloperModeStatus"))
            print(f"[{tag}] FINAL: Name='{final_name}' DevMode={final_dm} Panda={has_panda}", flush=True)
        finally:
            await c.close()


async def main():
    ap = argparse.ArgumentParser(description="Erase, auto-activate, skip setup, rename, set Wi-Fi, enable DevMode & install PandaHelper.")
    ap.add_argument("--udids", nargs="+", required=True)
    ap.add_argument("--names-json", default="", help="JSON mapping {udid: {preferred_name: 'iPhone XX'}}")
    ap.add_argument("--skip-erase", action="store_true")
    ap.add_argument("--wifi-ssid", default="", help="Target Wi-Fi SSID (optional; omit to skip Wi-Fi profile install)")
    ap.add_argument("--wifi-pass", default="", help="Target Wi-Fi password")
    ap.add_argument("--panda-ipa", default="", help="Path to signed WDA/PandaHelper .ipa")
    args = ap.parse_args()

    names = json.loads(Path(args.names_json).read_text(encoding="utf-8")) if args.names_json and Path(args.names_json).exists() else {}
    panda_ipa = Path(args.panda_ipa) if args.panda_ipa else None
    tasks = []
    for u in args.udids:
        entry = names.get(u) or {}
        tname = entry.get("preferred_name") or entry.get("device_name") or u[-6:]
        tasks.append(process_device(u, tname, args.skip_erase, args.wifi_ssid, args.wifi_pass, panda_ipa))
    await asyncio.gather(*tasks)


if __name__ == "__main__":
    asyncio.run(main())
