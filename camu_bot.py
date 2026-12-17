#!/usr/bin/env python3
"""
Woxsen University MYCAMU Parent Portal Gate Pass Autonomous Automation
Author: Outomation Bot
"""

import os
import re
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
CAMU_THURSDAY_START_TIME = os.getenv("CAMU_THURSDAY_START_TIME", "3:00 PM")
CAMU_THURSDAY_END_TIME = os.getenv("CAMU_THURSDAY_END_TIME", "9:00 PM")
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
    Dynamically calculate the upcoming Thursday (3:00 PM - 9:00 PM) and Friday/Saturday/Sunday
    (9:00 AM - 9:00 PM) in Asia/Kolkata timezone. Skips Thursday if already in the past.
    """
    tz = zoneinfo.ZoneInfo(tz_name)
    now = datetime.now(tz)
    today = now.date()

    # weekday(): Monday=0, Tuesday=1, Wednesday=2, Thursday=3, Friday=4, Saturday=5, Sunday=6
    weekday = today.weekday()
    days_to_friday = (4 - weekday) % 7
    if days_to_friday == 0 and now.hour >= 23:
        days_to_friday = 7

    friday = today + timedelta(days=days_to_friday)
    thursday = friday - timedelta(days=1)
    saturday = friday + timedelta(days=1)
    sunday = friday + timedelta(days=2)

    targets = []
    if thursday >= today:
        targets.append({
            "day": "Thursday",
            "date": thursday.strftime("%d-%b-%Y"),
            "date_obj": thursday,
            "start_time": CAMU_THURSDAY_START_TIME,
            "end_time": CAMU_THURSDAY_END_TIME,
        })

    for day_name, date_obj in [("Friday", friday), ("Saturday", saturday), ("Sunday", sunday)]:
        targets.append({
            "day": day_name,
            "date": date_obj.strftime("%d-%b-%Y"),
            "date_obj": date_obj,
            "start_time": CAMU_START_TIME,
            "end_time": CAMU_END_TIME,
        })

    return targets


async def setup_route_interceptions(context: BrowserContext):
    """
    Aborts disable-devtool on v1 and neutralizes the disable-devtool shared module in v2 main.*.js
    regardless of Webpack's minified chunk-loader name or module ID.
    """
    await context.route("**/disable-devtool*.js", lambda r: r.abort())

    dummy_devtool_factory = (
        "(function(){"
        "var fn=function(){return {isRunning:false,isSuspend:true,isDevToolOpened:function(){return false;}};};"
        "fn.isRunning=false;fn.isSuspend=true;fn.isDevToolOpened=function(){return false;};"
        "return fn;"
        "})"
    )
    pattern = re.compile(
        r'("disable-devtool"\s*,\s*(?:"[^"]*"|\[[^\]]*\])\s*,\s*\(\s*\)\s*=>\s*[^;{}]{1,80}?\(\s*\)\s*=>\s*\(\s*\)\s*=>\s*)[a-zA-Z_$][\w$]*\(\d+\)'
    )

    async def handle_main_js(route):
        try:
            response = await route.fetch()
            text = await response.text()
            patched, count = pattern.subn(rf"\g<1>{dummy_devtool_factory}", text)
            if count == 0:
                # Fallback: match any ()=>()=><ident>(90616)
                patched, count = re.subn(
                    r"\(\)\s*=>\s*\(\)\s*=>\s*[a-zA-Z_$][\w$]*\(90616\)",
                    f"()=>()=>{dummy_devtool_factory}",
                    text,
                )
            if count > 0:
                logger.info(f"Neutralized disable-devtool in {route.request.url.split('/')[-1]} ({count} match).")
            else:
                logger.warning(f"disable-devtool pattern did not match in {route.request.url.split('/')[-1]}.")
            headers = {k: v for k, v in response.headers.items() if k.lower() not in ("content-length", "content-encoding")}
            headers["cache-control"] = "no-store"
            await route.fulfill(status=response.status, headers=headers, body=patched)
        except Exception as e:
            logger.warning(f"Failed to patch main.js: {e}")
            await route.continue_()

    await context.route("**/main.*.js", handle_main_js)


async def dismiss_cookie_banner(page: Page):
    """Dismisses the cookie consent banner if visible so it never intercepts clicks."""
    try:
        got_it = page.locator("button:has-text('Got it')").first
        if await got_it.is_visible():
            await got_it.click(timeout=1500)
    except Exception:
        pass


async def close_any_open_modals(page: Page):
    """Best-effort cleanup of open modals or forms before retrying a failed step."""
    try:
        for _ in range(3):
            modal_close = page.locator(".modal.show .btn-close, .modal.show button:has-text('Cancel')").last
            if await modal_close.is_visible():
                await modal_close.click(timeout=1500)
                await asyncio.sleep(0.2)
            else:
                break
        cancel_btn = page.locator("button:has-text('Cancel')").first
        if await cancel_btn.is_visible():
            await cancel_btn.click(timeout=1500)
            await asyncio.sleep(0.2)
    except Exception:
        pass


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
    Uses DOM-content-loaded + explicit element waits instead of slow networkidle/sleeps.
    """
    auth_locator = (
        page.locator("text=Leave and Gate Pass")
        .or_(page.locator("#loginFormInstSearch"))
        .or_(page.locator("input[placeholder*='institution' i]"))
        .or_(page.locator("input[name='Email']"))
        .or_(page.locator("input#Email"))
        .or_(page.locator("input[type='password']"))
    )

    for attempt in range(1, max_retries + 1):
        try:
            logger.info(f"Navigating to {CAMU_URL} (Attempt {attempt}/{max_retries})...")
            await page.goto(CAMU_URL, wait_until="domcontentloaded", timeout=25000)

            # Wait immediately for dashboard, institution selector, or login form
            await auth_locator.first.wait_for(state="visible", timeout=15000)

            # Check if session is already active
            leave_nav = page.locator("text=Leave and Gate Pass").first
            if await leave_nav.is_visible():
                logger.info("Active session restored successfully!")
                if await check_parent_portal(page):
                    logger.info("Verified active session is inside Parent Portal.")
                else:
                    logger.warning("Session is active but 'Parent Login' badge not found. Proceeding with caution.")
                await dismiss_cookie_banner(page)
                return True

            # If institution selection ("Select your institution") is required
            inst_input = page.locator("#loginFormInstSearch, input[placeholder*='institution' i]").first
            if await inst_input.is_visible():
                logger.info(f"Institution selection screen detected. Selecting '{CAMU_INSTITUTION}'...")
                await inst_input.click()
                await inst_input.fill("")
                await inst_input.press_sequentially(CAMU_INSTITUTION, delay=25)

                inst_option = page.locator(
                    ".ui-menu-item, [role='option'], .dropdown-item, ul li"
                ).filter(has_text=CAMU_INSTITUTION).first

                try:
                    await inst_option.wait_for(state="visible", timeout=5000)
                    await inst_option.click()
                    logger.info(f"Clicked institution option '{CAMU_INSTITUTION}'.")
                except Exception:
                    logger.warning("Autocomplete option not found by selector; trying ArrowDown + Enter...")
                    await inst_input.press("ArrowDown")
                    await asyncio.sleep(0.2)
                    await inst_input.press("Enter")

                await page.locator(
                    "input[name='Email'], input#Email, input[type='password']:visible"
                ).first.wait_for(state="visible", timeout=10000)

            # Fill credentials on login form
            email_input = page.locator("input[name='Email'], input#Email, input[type='text']:visible").first
            pwd_input = page.locator("input[name='pwd'], input#pwd, input[type='password']:visible").first

            if await email_input.is_visible():
                logger.info(f"Entering credentials for username '{CAMU_USERNAME}'...")
                await email_input.fill(CAMU_USERNAME)
                await pwd_input.fill(CAMU_PASSWORD)

                login_btn = page.locator("button:has-text('Login')").first
                await login_btn.click()
                logger.info("Clicked Login button. Waiting for dashboard...")

                await page.wait_for_selector("text=Leave and Gate Pass", timeout=25000)
                logger.info("Successfully arrived at dashboard!")

                if await check_parent_portal(page):
                    logger.info("Verified 'Parent Login' badge is visible.")
                student_card = page.locator(f"text={CAMU_STUDENT_NAME}").first
                if await student_card.is_visible():
                    logger.info(f"Verified student profile card for '{CAMU_STUDENT_NAME}'.")

                await dismiss_cookie_banner(page)
                return True

            if await leave_nav.is_visible():
                await dismiss_cookie_banner(page)
                return True

        except Exception as e:
            logger.warning(f"Login attempt {attempt} failed: {e}")
            if attempt < max_retries:
                await asyncio.sleep(min(2 * attempt, 4))

    raise RuntimeError("Failed to authenticate into MYCAMU Parent Portal after retries.")


async def navigate_to_leave_and_gatepass(page: Page):
    """Clicks the 'Leave and Gate Pass' menu and waits for the table view to populate."""
    logger.info("Navigating to 'Leave and Gate Pass' section...")
    apply_btn = page.locator("button:has-text('Apply Leave and Gate Pass')").first
    if not await apply_btn.is_visible():
        leave_nav = page.locator("text=Leave and Gate Pass").first
        await leave_nav.click()
        await apply_btn.wait_for(state="visible", timeout=20000)

    # Wait briefly for table rows to render so pre-check never sees an empty table prematurely
    try:
        await page.locator("table tbody tr").first.wait_for(state="visible", timeout=5000)
    except Exception:
        pass
    await dismiss_cookie_banner(page)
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


async def wait_for_table_status(
    page: Page,
    target_date_str: str,
    expected_statuses: tuple,
    timeout_s: float = 10.0,
    poll_interval_s: float = 0.25,
):
    """
    Polls the Leave and Gate Pass table (and checks for success toasts) until the target
    date reaches one of expected_statuses, avoiding fixed 15-second toast timeouts.
    """
    deadline = asyncio.get_running_loop().time() + timeout_s
    last_status = None
    while asyncio.get_running_loop().time() < deadline:
        try:
            rows = await parse_existing_table_rows(page)
            status, _ = check_date_status_in_table(rows, target_date_str)
            last_status = status
            if status in expected_statuses:
                return status, rows
        except Exception:
            pass
        await asyncio.sleep(poll_interval_s)
    return last_status, await parse_existing_table_rows(page)


async def select_gatepass_type(page: Page, gatepass_type: str, dry_run: bool = False) -> bool:
    """
    Reliably opens the Gate Pass Type react-select dropdown (centered away from sticky footer),
    selects gatepass_type, and verifies the control value updated.
    """
    logger.info(f"Selecting Gate Pass Type: '{gatepass_type}'...")
    gatepass_group = page.locator('div:has(> label:has-text("Gate pass type"))')
    select_ctrl = gatepass_group.locator('.rs-option__control').first
    await select_ctrl.wait_for(state="visible", timeout=10000)

    # Scroll to center so the sticky Save/Cancel footer never obscures the control or menu
    await select_ctrl.evaluate("el => el.scrollIntoView({block: 'center'})")

    option = page.locator('.rs-option__option, [role="option"]').filter(has_text=gatepass_type).first

    for attempt in range(1, 3):
        await select_ctrl.click()
        try:
            await option.wait_for(state="visible", timeout=2500)
            await option.click(timeout=5000)
            # Confirm selection rendered in the control
            if gatepass_type in await select_ctrl.inner_text():
                return True
        except Exception:
            # Fallback: type directly into react-select combobox input and press Enter
            try:
                rs_input = gatepass_group.locator("input.rs-option__input").first
                if await rs_input.is_visible():
                    await rs_input.fill(gatepass_type)
                    await asyncio.sleep(0.2)
                    await rs_input.press("Enter")
                    if gatepass_type in await select_ctrl.inner_text():
                        return True
            except Exception:
                pass
        if attempt == 1:
            await asyncio.sleep(0.4)

    msg = f"Gate Pass Type '{gatepass_type}' option is not available in dropdown (portal may be outside submission window)."
    if dry_run:
        logger.warning(f"[DRY RUN] {msg}")
        return False
    raise RuntimeError(msg)


async def apply_single_day_gatepass(
    page: Page,
    target_date_str: str,
    start_time: str = CAMU_START_TIME,
    end_time: str = CAMU_END_TIME,
    dry_run: bool = False,
) -> bool:
    """
    Submits a new single-day Week End Gate Pass for the specified date and time window.
    If dry_run is True, validates form elements and cancels without clicking Save.
    """
    logger.info(f"Initiating gate pass application for {target_date_str} ({start_time} – {end_time})...")

    # 1. Click "Apply Leave and Gate Pass" and wait for the form checkbox directly
    apply_btn = page.locator("button:has-text('Apply Leave and Gate Pass')").first
    await apply_btn.wait_for(state="visible", timeout=15000)
    await apply_btn.click()

    cb = page.locator('.form-check:has-text("Apply gate pass") input[type="checkbox"]').first
    await cb.wait_for(state="visible", timeout=10000)

    # 2. Check "Apply gate pass" checkbox
    logger.info("Checking 'Apply gate pass' checkbox...")
    await cb.evaluate("el => el.scrollIntoView({block: 'center'})")
    await cb.check()

    # 3. Select "Week End Gate Pass" under "Gate Pass Type *"
    await select_gatepass_type(page, CAMU_GATEPASS_TYPE, dry_run=dry_run)

    # 4. Set "From Date & Time *"
    from_time_formatted = format_time_for_input(start_time)
    logger.info(f"Setting From Date: {target_date_str}, Time: {from_time_formatted}...")
    frdt = page.locator('input[name="frdt"]')
    await frdt.wait_for(state="visible", timeout=5000)
    await frdt.click()
    await frdt.fill(target_date_str)

    frtm = page.locator('input[name="Frtm"]')
    await frtm.click()
    await frtm.fill(from_time_formatted)

    # 5. Set "To Date & Time"
    to_time_formatted = format_time_for_input(end_time)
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

    # Verify date & time values stuck after picker blur
    for field_name, locator in [("frdt", frdt), ("Frtm", frtm), ("todt", todt), ("ToTm", totm)]:
        if not (await locator.input_value()).strip():
            raise RuntimeError(f"Form field '{field_name}' cleared unexpectedly after blur for {target_date_str}.")

    # Screenshot before action
    await page.screenshot(path=str(LOGS_DIR / f"form_{target_date_str}.png"))

    if dry_run:
        logger.info(f"[DRY RUN] Form filled and validated for {target_date_str}. Clicking Cancel...")
        cancel_btn = page.locator("button:has-text('Cancel')").first
        await cancel_btn.click()
        await apply_btn.wait_for(state="visible", timeout=10000)
        return True

    # 7. Click "Save" button
    logger.info("Clicking Save button...")
    save_btn = page.locator("button[type='submit']:has-text('Save')").first
    await save_btn.click()

    # Wait immediately for the table to reflect the new Submitted/Approved row (instead of fixed 15s toast wait)
    logger.info(f"Verifying table update for {target_date_str}...")
    status, _ = await wait_for_table_status(page, target_date_str, ("Submitted", "Approved"), timeout_s=12.0)
    logger.info(f"Post-submission check for {target_date_str}: status is '{status}'.")
    if status in ("Submitted", "Approved"):
        return True
    raise RuntimeError(f"Submission verification failed for {target_date_str}. Table status: {status}")


async def approve_single_day_gatepass(page: Page, target_date_str: str, dry_run: bool = False) -> bool:
    """
    Performs the Parent Approval workflow for a 'Submitted' gate pass.
    """
    logger.info(f"Initiating Parent Approval for {target_date_str}...")
    expected_range = f"{target_date_str} to {target_date_str}"

    # Locate the active/Submitted row directly in one shot
    submitted_row = (
        page.locator("table tbody tr")
        .filter(has_text=expected_range)
        .filter(has_text="Week End Gate Pass")
        .filter(has_text="Submitted")
        .first
    )
    if await submitted_row.count() > 0:
        matching_row = submitted_row
    else:
        matching_row = (
            page.locator("table tbody tr")
            .filter(has_text=expected_range)
            .filter(has_text="Week End Gate Pass")
            .first
        )

    if await matching_row.count() == 0:
        raise RuntimeError(f"Could not find table row matching '{expected_range}' to approve.")

    # 1. Click "..." button on that row
    action_btn = matching_row.locator(".dropdown-toggle").first
    await action_btn.evaluate("el => el.scrollIntoView({block: 'center'})")
    await action_btn.click()

    # 2. Click "Status" in dropdown
    status_item = page.locator(".dropdown-item:has-text('Status')").first
    await status_item.wait_for(state="visible", timeout=5000)
    await status_item.click()

    # 3. Inside status modal: wait for modal content for THIS exact target_date_str to render
    # (prevents acting on stale state from the previous day's modal)
    modal = page.locator(".modal.show, [role='dialog']").first
    await modal.wait_for(state="visible", timeout=10000)
    try:
        await modal.locator(f"text={target_date_str}").first.wait_for(state="visible", timeout=8000)
    except Exception:
        content_ready = modal.locator("button:has-text('Approve')").or_(modal.locator("text=Approved"))
        await content_ready.first.wait_for(state="visible", timeout=4000)

    modal_text = await modal.inner_text()
    logger.info(f"Status modal opened. Content preview:\n{modal_text[:300]}")

    if target_date_str not in modal_text:
        raise RuntimeError(f"Status modal showed wrong/stale date instead of {target_date_str}.")

    if dry_run:
        logger.info(f"[DRY RUN] Status modal verified for {target_date_str}. Closing modal...")
        close_btn = modal.locator(".btn-close, button:has-text('Cancel')").first
        await close_btn.click()
        await modal.wait_for(state="hidden", timeout=5000)
        return True

    # 4. Click "Approve" button at top of status modal
    approve_top_btn = modal.locator("button:has-text('Approve')").first
    if not await approve_top_btn.is_visible():
        if "Approved" in modal_text:
            logger.info(f"Pass for {target_date_str} is already Approved!")
            close_btn = modal.locator(".btn-close, button:has-text('Cancel')").first
            await close_btn.click()
            await modal.wait_for(state="hidden", timeout=5000)
            return True
        raise RuntimeError(f"Approve button not found in status modal for {target_date_str}.")

    logger.info("Clicking initial 'Approve' button inside status modal...")
    await approve_top_btn.click()

    # 5. Explicitly target the confirmation dialog ("Are you sure you want to approve...")
    confirm_modal = (
        page.locator(".modal.show, [role='dialog']")
        .filter(has_text="Are you sure")
        .last
    )
    try:
        await confirm_modal.wait_for(state="visible", timeout=8000)
    except Exception:
        confirm_modal = page.locator(".modal.show, [role='dialog']").filter(has_text="Approve gate pass").last
        await confirm_modal.wait_for(state="visible", timeout=5000)

    confirm_approve_btn = confirm_modal.locator("button:has-text('Approve')").last
    await confirm_approve_btn.wait_for(state="visible", timeout=5000)
    logger.info("Confirming approval in confirmation dialog...")

    # Click and verify the confirmation modal actually closes (retry once if fade animation swallowed the click)
    for click_attempt in range(1, 3):
        await confirm_approve_btn.click()
        try:
            await confirm_modal.wait_for(state="hidden", timeout=2500)
            break
        except Exception:
            if click_attempt == 1 and await confirm_approve_btn.is_visible():
                logger.warning("Confirmation dialog remained open after click; retrying Approve click...")
                await asyncio.sleep(0.2)
            else:
                raise RuntimeError(f"Confirmation dialog did not close after clicking Approve for {target_date_str}.")

    # 6. Wait immediately for table row status to become "Approved"
    logger.info(f"Verifying table approval status for {target_date_str}...")
    status, _ = await wait_for_table_status(page, target_date_str, ("Approved",), timeout_s=12.0)
    logger.info(f"Post-approval check for {target_date_str}: table status is '{status}'.")
    if status == "Approved":
        return True
    raise RuntimeError(f"Approval verification failed for {target_date_str}. Status is '{status}'")


async def run_with_retry(page: Page, action_name: str, coro_fn, max_attempts: int = 2):
    """
    Runs a per-day UI operation with automatic modal cleanup and retry on transient glitches.
    """
    last_err = None
    for attempt in range(1, max_attempts + 1):
        try:
            return await coro_fn()
        except Exception as e:
            last_err = e
            logger.warning(f"{action_name} attempt {attempt}/{max_attempts} failed: {e}")
            if attempt < max_attempts:
                await close_any_open_modals(page)
                await navigate_to_leave_and_gatepass(page)
    raise last_err


async def run_automation(headed: bool = False, dry_run: bool = False):
    """
    Main orchestration function.
    """
    start_ts = asyncio.get_running_loop().time()
    logger.info("==================================================================")
    logger.info("Starting Woxsen MYCAMU Autonomous Gate Pass Automation Run")
    logger.info(f"Mode: {'DRY RUN' if dry_run else 'PRODUCTION'} | Headed: {headed}")
    logger.info("==================================================================")

    # 1. Dynamic date calculation
    target_dates = get_target_weekend_dates()
    logger.info("Target upcoming outing dates (Asia/Kolkata):")
    for d in target_dates:
        logger.info(f"  - {d['day']}: {d['date']} ({d['start_time']} – {d['end_time']})")

    results = {}
    for d in target_dates:
        results[d["day"]] = {
            "date": d["date"],
            "outing_time": f"{d['start_time']} – {d['end_time']}",
            "application": "Pending",
            "approval": "Pending"
        }

    errors = []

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

            # Phase C: Submissions (isolated per day with retry so one failure doesn't block other days)
            for d in target_dates:
                day_name = d["day"]
                date_str = d["date"]
                status, _ = check_date_status_in_table(existing_rows, date_str)

                if status == "Approved":
                    logger.info(f"[{day_name} {date_str}] Already APPROVED. Skipping submission & approval.")
                    results[day_name]["application"] = "Already Approved"
                    results[day_name]["approval"] = "Approved"
                    continue

                if status == "Submitted":
                    logger.info(f"[{day_name} {date_str}] Already SUBMITTED. Skipping submission, queuing for approval.")
                    results[day_name]["application"] = "Submitted"
                    continue

                logger.info(f"[{day_name} {date_str}] No active pass found (status={status}). Creating pass...")
                try:
                    async def _submit_step(
                        ds=date_str,
                        dn=day_name,
                        st=d["start_time"],
                        et=d["end_time"],
                    ):
                        # Re-check table before retrying in case previous attempt succeeded server-side
                        rows_now = await parse_existing_table_rows(page)
                        st_now, _ = check_date_status_in_table(rows_now, ds)
                        if st_now in ("Submitted", "Approved"):
                            logger.info(f"[{dn} {ds}] Found existing '{st_now}' pass on re-check.")
                            return True
                        return await apply_single_day_gatepass(
                            page, ds, start_time=st, end_time=et, dry_run=dry_run
                        )

                    applied = await run_with_retry(page, f"Submission ({day_name} {date_str})", _submit_step)
                    if applied:
                        results[day_name]["application"] = "Submitted" if not dry_run else "Validated (Dry-Run)"
                    existing_rows = await parse_existing_table_rows(page)
                except Exception as day_err:
                    logger.error(f"Failed submission for {day_name} {date_str}: {day_err}")
                    results[day_name]["application"] = "Failed"
                    errors.append(f"Submission {day_name} ({date_str}): {day_err}")
                    await close_any_open_modals(page)
                    existing_rows = await parse_existing_table_rows(page)

            # Phase D: Parent Approvals (isolated per day with retry)
            for d in target_dates:
                day_name = d["day"]
                date_str = d["date"]
                if results[day_name]["approval"] == "Approved":
                    continue

                if dry_run:
                    logger.info(f"[DRY RUN] Validating approval workflow for {day_name} {date_str}...")
                    status, _ = check_date_status_in_table(existing_rows, date_str)
                    if status:
                        try:
                            await run_with_retry(
                                page,
                                f"Dry-run approval ({day_name} {date_str})",
                                lambda ds=date_str: approve_single_day_gatepass(page, ds, dry_run=True),
                            )
                        except Exception as day_err:
                            logger.error(f"Failed dry-run approval check for {day_name} {date_str}: {day_err}")
                            errors.append(f"Dry-run approval {day_name} ({date_str}): {day_err}")
                            await close_any_open_modals(page)
                    results[day_name]["approval"] = "Validated (Dry-Run)"
                else:
                    status, _ = check_date_status_in_table(existing_rows, date_str)
                    if status == "Submitted":
                        logger.info(f"Approving pass for {day_name} {date_str}...")
                        try:
                            async def _approve_step(ds=date_str, dn=day_name):
                                rows_now = await parse_existing_table_rows(page)
                                st_now, _ = check_date_status_in_table(rows_now, ds)
                                if st_now == "Approved":
                                    logger.info(f"[{dn} {ds}] Already Approved on re-check.")
                                    return True
                                return await approve_single_day_gatepass(page, ds, dry_run=False)

                            approved = await run_with_retry(page, f"Approval ({day_name} {date_str})", _approve_step)
                            if approved:
                                results[day_name]["approval"] = "Approved"
                            existing_rows = await parse_existing_table_rows(page)
                        except Exception as day_err:
                            logger.error(f"Failed approval for {day_name} {date_str}: {day_err}")
                            results[day_name]["approval"] = "Failed"
                            errors.append(f"Approval {day_name} ({date_str}): {day_err}")
                            await close_any_open_modals(page)
                            existing_rows = await parse_existing_table_rows(page)
                    elif status == "Approved":
                        results[day_name]["approval"] = "Approved"
                    else:
                        logger.warning(f"Pass for {day_name} {date_str} has unexpected status: {status}")
                        results[day_name]["approval"] = f"Pending ({status})"

            elapsed = asyncio.get_running_loop().time() - start_ts
            if errors:
                raise RuntimeError("One or more dates failed: " + " | ".join(errors))
            logger.info(f"All target dates processed successfully in {elapsed:.1f}s!")

        except Exception as e:
            logger.error(f"Execution error: {e}", exc_info=True)
            try:
                if not page.is_closed():
                    err_screenshot = LOGS_DIR / f"error_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
                    await page.screenshot(path=str(err_screenshot), full_page=True)
                    logger.info(f"Captured full-page error screenshot at {err_screenshot}")
            except Exception as ss_err:
                logger.warning(f"Could not capture error screenshot: {ss_err}")
            raise
        finally:
            try:
                await context.close()
            except Exception:
                pass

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

