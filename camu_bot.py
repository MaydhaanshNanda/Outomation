#!/usr/bin/env python3
"""
Woxsen University MYCAMU Parent Portal Gate Pass Autonomous Automation
Author: Outomation Bot
"""

import os
import sys
import argparse
import asyncio
import logging
import fcntl
import subprocess
import platform
from datetime import datetime, timedelta
import zoneinfo
from pathlib import Path
from dotenv import load_dotenv
from playwright.async_api import async_playwright, Page, BrowserContext

# Load environment variables
BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

CAMU_URL = os.getenv("CAMU_URL", "https://student.camu.in/")
CAMU_INSTITUTION = os.getenv("CAMU_INSTITUTION", "Woxsen University")
CAMU_USERNAME = os.getenv("CAMU_USERNAME", "eagles07_navy@yahoo.co.in")
CAMU_PASSWORD = os.getenv("CAMU_PASSWORD", "bmzbn8vR")
CAMU_STUDENT_NAME = os.getenv("CAMU_STUDENT_NAME", "Maydhaansh Nanda")
CAMU_ROLL_NO = os.getenv("CAMU_ROLL_NO", "25WU0102155")
CAMU_GATEPASS_TYPE = os.getenv("CAMU_GATEPASS_TYPE", "Week End Gate Pass")
CAMU_START_TIME = os.getenv("CAMU_START_TIME", "9:00 AM")
CAMU_END_TIME = os.getenv("CAMU_END_TIME", "9:00 PM")
CAMU_REASON = os.getenv("CAMU_REASON", "Outing")
TIMEZONE_STR = os.getenv("TIMEZONE", "Asia/Kolkata")

LOCK_FILE_PATH = "/tmp/woxsen_mycamu_gatepass.lock"
LOGS_DIR = BASE_DIR / "logs"
LOGS_DIR.mkdir(exist_ok=True)
CHROME_PROFILE_DIR = BASE_DIR / "chrome_profile"
CHROME_PROFILE_DIR.mkdir(exist_ok=True)

# Format times for input
def format_time_for_input(time_str: str) -> str:
    # Camu's react-datetime component uses strict parsing with 'hh mm A' (space instead of colon)
    try:
        cleaned = time_str.strip().replace(":", " ")
        t = datetime.strptime(cleaned, "%I %M %p")
        return t.strftime("%I %M %p")
    except Exception:
        return time_str.strip().replace(":", " ")

# Setup logging
def setup_logging():
    today_str = datetime.now().strftime("%Y-%m-%d")
    log_file = LOGS_DIR / f"execution_{today_str}.log"
    
    logger = logging.getLogger("camu_bot")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    formatter = logging.Formatter(
        "[%(asctime)s] [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )

    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setFormatter(formatter)
    logger.addHandler(fh)

    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(formatter)
    logger.addHandler(ch)

    return logger

logger = setup_logging()

# File lock for single-instance concurrency control
class FileLock:
    def __init__(self, path: str):
        self.path = path
        self.file = None

    def __enter__(self):
        self.file = open(self.path, "w")
        try:
            fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.file.write(str(os.getpid()))
            self.file.flush()
            logger.info(f"Acquired single-instance file lock: {self.path}")
            return self
        except BlockingIOError:
            logger.error("Another instance of camu_bot is already running. Exiting.")
            sys.exit(0)

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.file:
            try:
                fcntl.flock(self.file.fileno(), fcntl.LOCK_UN)
                self.file.close()
            except Exception:
                pass


def get_target_weekend_dates(tz_name: str = TIMEZONE_STR):
    """
    Dynamically calculate the upcoming Friday, Saturday, and Sunday in Asia/Kolkata timezone.
    Returns list of dicts: [{'day': 'Friday', 'date': 'DD-MMM-YYYY', 'date_obj': date}, ...]
    """
    tz = zoneinfo.ZoneInfo(tz_name)
    now = datetime.now(tz)
    today = now.date()
    
    # Calculate days to upcoming Friday
    # weekday(): Monday=0, Tuesday=1, Wednesday=2, Thursday=3, Friday=4, Saturday=5, Sunday=6
    weekday = today.weekday()
    days_to_friday = (4 - weekday) % 7
    if days_to_friday == 0 and now.hour >= 23:
        days_to_friday = 7

    friday = today + timedelta(days=days_to_friday)
    saturday = friday + timedelta(days=1)
    sunday = friday + timedelta(days=2)

    return [
        {"day": "Friday", "date": friday.strftime("%d-%b-%Y"), "date_obj": friday},
        {"day": "Saturday", "date": saturday.strftime("%d-%b-%Y"), "date_obj": saturday},
        {"day": "Sunday", "date": sunday.strftime("%d-%b-%Y"), "date_obj": sunday},
    ]


async def setup_route_interceptions(context: BrowserContext):
    """
    Aborts disable-devtool on v1 and neutralizes module 90616 in v2 main.js
    """
    await context.route("**/disable-devtool*.js", lambda r: r.abort())

    async def handle_main_js(route):
        try:
            response = await route.fetch()
            text = await response.text()
            # Replace disable-devtool module initialization with safe dummy
            patched = text.replace(
                "()=>()=>f(90616)",
                "()=>()=>(function(){return {isRunning:false,isDevToolOpened:()=>false};})"
            )
            await route.fulfill(response=response, body=patched)
        except Exception as e:
            logger.warning(f"Failed to patch main.js: {e}")
            await route.continue_()

    await context.route("**/main.*.js", handle_main_js)


async def check_parent_portal(page: Page) -> bool:
    """Verifies that we are strictly inside the Parent Portal (Parent Login badge)."""
    try:
        parent_badge = page.locator("text=Parent Login").first
        return await parent_badge.is_visible()
    except Exception:
        return False


async def ensure_logged_in(page: Page, max_retries: int = 3):
    """
    Ensures that the browser is logged in to the Woxsen University Parent Portal.
    Handles institution selection, credential input, session restore, and Parent Login verification.
    """
    for attempt in range(1, max_retries + 1):
        try:
            logger.info(f"Navigating to {CAMU_URL} (Attempt {attempt}/{max_retries})...")
            await page.goto(CAMU_URL, wait_until="networkidle", timeout=30000)
            await asyncio.sleep(2)

            # Wait briefly for one of: active dashboard, institution selector, or login form
            try:
                await page.locator(
                    "text=Leave and Gate Pass, #loginFormInstSearch, input[placeholder*='institution' i], input[name='Email'], input#Email, input[type='password']"
                ).first.wait_for(state="visible", timeout=10000)
            except Exception:
                pass

            # Check if session is already active
            leave_nav = page.locator("text=Leave and Gate Pass").first
            if await leave_nav.is_visible():
                logger.info("Active session restored successfully!")
                if await check_parent_portal(page):
                    logger.info("Verified active session is inside Parent Portal.")
                    return True
                else:
                    logger.warning("Session is active but 'Parent Login' badge not found. Proceeding with caution.")
                    return True

            # If institution selection ("Select your institution") is required
            inst_input = page.locator("#loginFormInstSearch, input[placeholder*='institution' i]").first
            if await inst_input.is_visible():
                logger.info(f"Institution selection screen detected. Selecting '{CAMU_INSTITUTION}'...")
                await inst_input.click()
                await inst_input.fill("")
                await inst_input.press_sequentially(CAMU_INSTITUTION, delay=40)

                # Wait for autocomplete dropdown option (jQuery UI or React list)
                inst_option = page.locator(
                    ".ui-menu-item, [role='option'], .dropdown-item, ul li"
                ).filter(has_text=CAMU_INSTITUTION).first

                try:
                    await inst_option.wait_for(state="visible", timeout=6000)
                    await inst_option.click()
                    logger.info(f"Clicked institution option '{CAMU_INSTITUTION}'.")
                except Exception:
                    logger.warning("Autocomplete option not found by selector; trying ArrowDown + Enter...")
                    await inst_input.press("ArrowDown")
                    await asyncio.sleep(0.5)
                    await inst_input.press("Enter")

                # Wait for the login form to load after selecting institution
                await page.locator(
                    "input[name='Email'], input#Email, input[type='password']:visible"
                ).first.wait_for(state="visible", timeout=10000)
                await asyncio.sleep(0.5)

            # Fill credentials on login form
            email_input = page.locator("input[name='Email'], input#Email, input[type='text']:visible").first
            pwd_input = page.locator("input[name='pwd'], input#pwd, input[type='password']:visible").first

            if await email_input.is_visible():
                logger.info(f"Entering credentials for username '{CAMU_USERNAME}'...")
                await email_input.fill(CAMU_USERNAME)
                await pwd_input.fill(CAMU_PASSWORD)
                await asyncio.sleep(0.5)

                login_btn = page.locator("button:has-text('Login')").first
                await login_btn.click()
                logger.info("Clicked Login button. Waiting for dashboard...")

                # Wait for dashboard element
                await page.wait_for_selector("text=Leave and Gate Pass", timeout=25000)
                logger.info("Successfully arrived at dashboard!")

                # Verify student details and Parent Login badge
                if await check_parent_portal(page):
                    logger.info("Verified 'Parent Login' badge is visible.")
                student_card = page.locator(f"text={CAMU_STUDENT_NAME}").first
                if await student_card.is_visible():
                    logger.info(f"Verified student profile card for '{CAMU_STUDENT_NAME}'.")

                return True

            # If Leave and Gate Pass is visible now
            if await page.locator("text=Leave and Gate Pass").first.is_visible():
                return True

        except Exception as e:
            logger.warning(f"Login attempt {attempt} failed: {e}")
            await asyncio.sleep(3)

    raise RuntimeError("Failed to authenticate into MYCAMU Parent Portal after retries.")


async def navigate_to_leave_and_gatepass(page: Page):
    """Clicks the 'Leave and Gate Pass' menu and ensures table view is loaded."""
    logger.info("Navigating to 'Leave and Gate Pass' section...")
    leave_nav = page.locator("text=Leave and Gate Pass").first
    await leave_nav.click()
    await page.wait_for_selector("button:has-text('Apply Leave and Gate Pass')", timeout=20000)
    await asyncio.sleep(2)
    logger.info("At 'Leave and Gate Pass' view.")


async def parse_existing_table_rows(page: Page):
    """
    Extracts all rows from the Leave and Gate Pass table.
    Returns list of dicts: [{'date_text': str, 'reason': str, 'status': str, 'row_index': int}]
    """
    rows_data = await page.eval_on_selector_all("table tbody tr", """
        rows => rows.map((r, idx) => {
            const cells = Array.from(r.querySelectorAll('td, th')).map(c => c.innerText.trim());
            return {
                idx: idx,
                date_cell: cells[0] || '',
                reason_cell: cells[2] || '',
                status_cell: cells[3] || ''
            };
        })
    """)
    parsed = []
    for r in rows_data:
        date_txt = r["date_cell"]
        status_txt = r["status_cell"]
        reason_txt = r["reason_cell"]
        parsed.append({
            "index": r["idx"],
            "date_text": date_txt,
            "reason": reason_txt,
            "status": status_txt
        })
    return parsed


def check_date_status_in_table(rows: list, target_date_str: str):
    """
    Checks if a target date has an entry in the table, prioritizing active statuses
    (Approved > Submitted > other) over historical/cancelled/expired statuses.
    """
    expected_range = f"{target_date_str} to {target_date_str}"
    matches = [
        r for r in rows
        if expected_range in r["date_text"] and "Week End Gate Pass" in r["date_text"]
    ]
    if not matches:
        return None, -1

    # Priority 1: Approved
    for r in matches:
        if r["status"] == "Approved":
            return r["status"], r["index"]

    # Priority 2: Submitted / In Progress
    for r in matches:
        if r["status"] in ("Submitted", "In Progress", "Pending"):
            return r["status"], r["index"]

    # Priority 3: First match (e.g. Cancelled / Expired)
    return matches[0]["status"], matches[0]["index"]


async def apply_single_day_gatepass(page: Page, target_date_str: str, dry_run: bool = False) -> bool:
    """
    Submits a new single-day Week End Gate Pass for the specified date.
    If dry_run is True, validates form elements and cancels without clicking Save.
    """
    logger.info(f"Initiating gate pass application for {target_date_str}...")

    # 1. Click "Apply Leave and Gate Pass"
    apply_btn = page.locator("button:has-text('Apply Leave and Gate Pass')").first
    await apply_btn.click()
    await asyncio.sleep(2)

    # 2. Check "Apply gate pass" checkbox
    logger.info("Checking 'Apply gate pass' checkbox...")
    cb = page.locator('.form-check:has-text("Apply gate pass") input[type="checkbox"]').first
    await cb.scroll_into_view_if_needed()
    await cb.check()
    await asyncio.sleep(1)

    # 3. Select "Week End Gate Pass" under "Gate Pass Type *"
    logger.info(f"Selecting Gate Pass Type: '{CAMU_GATEPASS_TYPE}'...")
    gatepass_group = page.locator('div:has(> label:has-text("Gate pass type"))')
    select_ctrl = gatepass_group.locator('.rs-option__control').first
    await select_ctrl.scroll_into_view_if_needed()
    await select_ctrl.click()
    await asyncio.sleep(1)

    option = page.locator('.rs-option__option').filter(has_text=CAMU_GATEPASS_TYPE).first
    try:
        if await option.is_visible():
            await option.click(timeout=10000)
        else:
            await page.locator(f'[role="option"]:has-text("{CAMU_GATEPASS_TYPE}")').first.click(timeout=10000)
    except Exception:
        logger.warning("Standard option click timed out; retrying with force click / Enter...")
        try:
            await option.click(force=True, timeout=5000)
        except Exception:
            await page.keyboard.press("Enter")
    await asyncio.sleep(1)

    # 4. Set "From Date & Time *"
    from_time_formatted = format_time_for_input(CAMU_START_TIME)
    logger.info(f"Setting From Date: {target_date_str}, Time: {from_time_formatted}...")
    frdt = page.locator('input[name="frdt"]')
    await frdt.click()
    await frdt.fill(target_date_str)

    frtm = page.locator('input[name="Frtm"]')
    await frtm.click()
    await frtm.fill(from_time_formatted)

    # 5. Set "To Date & Time"
    to_time_formatted = format_time_for_input(CAMU_END_TIME)
    logger.info(f"Setting To Date: {target_date_str}, Time: {to_time_formatted}...")
    todt = page.locator('input[name="todt"]')
    await todt.click()
    await todt.fill(target_date_str)

    totm = page.locator('input[name="ToTm"]')
    await totm.click()
    await totm.fill(to_time_formatted)

    # 6. Set "Reason for Gate Pass *"
    # Clicking the Reason textarea blurs the pickers and commits the formatted values cleanly into React state
    logger.info(f"Entering Reason: '{CAMU_REASON}'...")
    rson = page.locator('textarea[name="rson"]')
    await rson.click()
    await rson.fill(CAMU_REASON)
    await asyncio.sleep(1)

    # Screenshot before action
    await page.screenshot(path=str(LOGS_DIR / f"form_{target_date_str}.png"))

    if dry_run:
        logger.info(f"[DRY RUN] Form filled and validated for {target_date_str}. Clicking Cancel...")
        cancel_btn = page.locator("button:has-text('Cancel')").first
        await cancel_btn.click()
        await asyncio.sleep(2)
        return True

    # 7. Click "Save" button
    logger.info("Clicking Save button...")
    save_btn = page.locator("button[type='submit']:has-text('Save')").first
    await save_btn.click()

    # Wait for success toast
    logger.info("Waiting for 'Gatepass Created Successfully' confirmation toast...")
    toast = page.locator('.Toastify:has-text("Gatepass Created Successfully"), .Toastify__toast--success')
    try:
        await toast.wait_for(state="visible", timeout=15000)
        logger.info("Confirmed green toast: 'Gatepass Created Successfully'!")
    except Exception as e:
        logger.warning(f"Toast notification wait timed out: {e}. Verifying table directly...")

    await asyncio.sleep(3)

    # Verify new row appears in table with status "Submitted"
    rows = await parse_existing_table_rows(page)
    status, _ = check_date_status_in_table(rows, target_date_str)
    logger.info(f"Post-submission check for {target_date_str}: status is '{status}'.")
    if status in ["Submitted", "Approved"]:
        return True
    else:
        raise RuntimeError(f"Submission verification failed for {target_date_str}. Table status: {status}")


async def approve_single_day_gatepass(page: Page, target_date_str: str, dry_run: bool = False) -> bool:
    """
    Performs the Parent Approval workflow for a 'Submitted' gate pass.
    """
    logger.info(f"Initiating Parent Approval for {target_date_str}...")

    # Find the row in table matching the target date (prioritize active/Submitted rows)
    expected_range = f"{target_date_str} to {target_date_str}"
    matching_row = None
    all_rows = await page.locator("table tbody tr").all()
    for row in all_rows:
        text = await row.inner_text()
        if expected_range in text and "Week End Gate Pass" in text:
            if "Submitted" in text:
                matching_row = row
                break
            elif not matching_row and "Cancelled" not in text and "Expired" not in text:
                matching_row = row

    if not matching_row:
        # Fallback to any matching row
        for row in all_rows:
            text = await row.inner_text()
            if expected_range in text and "Week End Gate Pass" in text:
                matching_row = row
                break

    if not matching_row:
        raise RuntimeError(f"Could not find table row matching '{expected_range}' to approve.")

    # 1. Click "..." button on that row
    action_btn = matching_row.locator(".dropdown-toggle").first
    await action_btn.scroll_into_view_if_needed()
    await action_btn.click()
    await asyncio.sleep(1)

    # 2. Click "Status" in dropdown
    status_item = page.locator(".dropdown-item:has-text('Status')").first
    await status_item.click()
    await asyncio.sleep(2)

    # 3. Inside status modal: verify details
    modal = page.locator(".modal, [role='dialog']").first
    await modal.wait_for(state="visible", timeout=10000)
    modal_text = await modal.inner_text()
    logger.info(f"Status modal opened. Content preview:\n{modal_text[:300]}")

    if target_date_str not in modal_text:
        logger.warning(f"Target date {target_date_str} not clearly found in modal text.")

    if dry_run:
        logger.info(f"[DRY RUN] Status modal verified for {target_date_str}. Closing modal...")
        close_btn = modal.locator(".btn-close, button:has-text('Cancel')").first
        await close_btn.click()
        await asyncio.sleep(2)
        return True

    # 4. Click "Approve" button at top of status modal
    approve_top_btn = modal.locator("button:has-text('Approve')").first
    if not await approve_top_btn.is_visible():
        # Check if already approved
        if "Approved" in modal_text:
            logger.info(f"Pass for {target_date_str} is already Approved!")
            close_btn = modal.locator(".btn-close, button:has-text('Cancel')").first
            await close_btn.click()
            await asyncio.sleep(1)
            return True
        raise RuntimeError(f"Approve button not found in status modal for {target_date_str}.")

    logger.info("Clicking initial 'Approve' button inside status modal...")
    await approve_top_btn.click()
    await asyncio.sleep(2)

    # 5. Inside confirmation popup ("Are you sure you want to approve..."), click blue "Approve" button
    confirm_modal = page.locator(".modal, [role='dialog']").last
    confirm_approve_btn = confirm_modal.locator("button:has-text('Approve')").last
    logger.info("Confirming approval in confirmation dialog...")
    await confirm_approve_btn.click()

    # 6. Wait for toast: "Status Update Successfully"
    logger.info("Waiting for 'Status Update Successfully' toast banner...")
    toast = page.locator('.Toastify:has-text("Status Update Successfully"), .Toastify__toast--success')
    try:
        await toast.wait_for(state="visible", timeout=15000)
        logger.info("Confirmed green toast: 'Status Update Successfully'!")
    except Exception as e:
        logger.warning(f"Status update toast wait timed out: {e}. Verifying table...")

    await asyncio.sleep(3)

    # 7. Verify table row STATUS pill transitions to "Approved"
    rows = await parse_existing_table_rows(page)
    status, _ = check_date_status_in_table(rows, target_date_str)
    logger.info(f"Post-approval check for {target_date_str}: table status is '{status}'.")
    if status == "Approved":
        return True
    else:
        raise RuntimeError(f"Approval verification failed for {target_date_str}. Status is '{status}'")


async def run_automation(headed: bool = False, dry_run: bool = False):
    """
    Main orchestration function.
    """
    logger.info("==================================================================")
    logger.info("Starting Woxsen MYCAMU Autonomous Gate Pass Automation Run")
    logger.info(f"Mode: {'DRY RUN' if dry_run else 'PRODUCTION'} | Headed: {headed}")
    logger.info("==================================================================")

    # 1. Dynamic date calculation
    target_dates = get_target_weekend_dates()
    logger.info(f"Target upcoming weekend dates (Asia/Kolkata):")
    for d in target_dates:
        logger.info(f"  - {d['day']}: {d['date']}")

    results = {}
    for d in target_dates:
        results[d["day"]] = {
            "date": d["date"],
            "outing_time": f"{CAMU_START_TIME} – {CAMU_END_TIME}",
            "application": "Pending",
            "approval": "Pending"
        }

    async with async_playwright() as p:
        logger.info("Launching persistent Chromium browser context...")
        args = [
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--disable-infobars"
        ]
        context = await p.chromium.launch_persistent_context(
            user_data_dir=str(CHROME_PROFILE_DIR),
            headless=not headed,
            viewport={"width": 1440, "height": 900},
            args=args
        )

        await setup_route_interceptions(context)
        page = context.pages[0] if context.pages else await context.new_page()

        if headed:
            try:
                await page.bring_to_front()
                if platform.system() == "Darwin":
                    subprocess.run(["osascript", "-e", 'tell application "Chromium" to activate'], capture_output=True)
            except Exception:
                pass

        try:
            # 2. Authentication
            await ensure_logged_in(page)

            # 3. Navigate to Leave & Gate Pass
            await navigate_to_leave_and_gatepass(page)

            # 4. Idempotent Pre-Check: inspect existing table rows
            existing_rows = await parse_existing_table_rows(page)
            logger.info(f"Found {len(existing_rows)} existing rows in Leave and Gate Pass table.")
            for r in existing_rows[:5]:
                logger.info(f"  Existing entry: {repr(r['date_text'][:40])} | Status: {r['status']}")

            # Phase C: Submissions
            for d in target_dates:
                day_name = d["day"]
                date_str = d["date"]
                status, _ = check_date_status_in_table(existing_rows, date_str)

                if status == "Approved":
                    logger.info(f"[{day_name} {date_str}] Already APPROVED. Skipping submission & approval.")
                    results[day_name]["application"] = "Already Approved"
                    results[day_name]["approval"] = "Approved"

                elif status == "Submitted":
                    logger.info(f"[{day_name} {date_str}] Already SUBMITTED. Skipping submission, queuing for approval.")
                    results[day_name]["application"] = "Submitted"

                else:
                    logger.info(f"[{day_name} {date_str}] No active pass found (status={status}). Creating pass...")
                    applied = await apply_single_day_gatepass(page, date_str, dry_run=dry_run)
                    if applied:
                        results[day_name]["application"] = "Submitted" if not dry_run else "Validated (Dry-Run)"
                    # Refresh table rows after submission
                    await asyncio.sleep(2)
                    existing_rows = await parse_existing_table_rows(page)

            # Phase D: Parent Approvals
            for d in target_dates:
                day_name = d["day"]
                date_str = d["date"]
                current_app = results[day_name]["application"]
                current_appr = results[day_name]["approval"]

                if current_appr == "Approved":
                    continue

                if dry_run:
                    logger.info(f"[DRY RUN] Validating approval workflow for {day_name} {date_str}...")
                    # In dry run, check if we can inspect status modal on any existing row
                    status, _ = check_date_status_in_table(existing_rows, date_str)
                    if status:
                        await approve_single_day_gatepass(page, date_str, dry_run=True)
                    results[day_name]["approval"] = "Validated (Dry-Run)"
                else:
                    # Check if status in table is 'Submitted'
                    status, _ = check_date_status_in_table(existing_rows, date_str)
                    if status == "Submitted":
                        logger.info(f"Approving pass for {day_name} {date_str}...")
                        approved = await approve_single_day_gatepass(page, date_str, dry_run=False)
                        if approved:
                            results[day_name]["approval"] = "Approved"
                    elif status == "Approved":
                        results[day_name]["approval"] = "Approved"
                    else:
                        logger.warning(f"Pass for {day_name} {date_str} has unexpected status: {status}")
                        results[day_name]["approval"] = f"Pending ({status})"

            logger.info("All target dates processed successfully!")

        except Exception as e:
            logger.error(f"Execution error: {e}", exc_info=True)
            err_screenshot = LOGS_DIR / f"error_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
            await page.screenshot(path=str(err_screenshot), full_page=True)
            logger.info(f"Captured full-page error screenshot at {err_screenshot}")
            raise
        finally:
            await context.close()

    # 5. Print Markdown Completion Report
    print("\n" + "=" * 60)
    print("### AUTOMATION EXECUTION COMPLETION REPORT")
    print("=" * 60)
    print("| Day | Date | Outing Time | Application | Parent Approval |")
    print("| :--- | :--- | :--- | :--- | :--- |")
    for d in target_dates:
        day_name = d["day"]
        res = results[day_name]
        print(f"| {day_name} | {res['date']} | {res['outing_time']} | {res['application']} | {res['approval']} |")
    print("=" * 60 + "\n")


def main():
    parser = argparse.ArgumentParser(description="MYCAMU Parent Portal Autonomous Automation")
    parser.add_argument("--headed", action="store_true", help="Run browser in visible headed mode")
    parser.add_argument("--dry-run", action="store_true", help="Validate selectors and inputs without submitting")
    args = parser.parse_args()

    with FileLock(LOCK_FILE_PATH):
        asyncio.run(run_automation(headed=args.headed, dry_run=args.dry_run))


if __name__ == "__main__":
    main()

