"""Real browser test of the dashboard (Playwright + Chromium), and screenshots of every main view.

    pip install playwright && python -m playwright install chromium     # once
    python scripts/browser_check.py --shots evidence/screenshots          # after run_pipeline.py

Starts the dashboard on port 8050, then, at 1280x720, 1366x768, 1440x900 and 1920x1080: no console error,
no horizontal page overflow, every page opens, every cloud button changes the numbers, a month change, a click on
the ranking and on the map choose a district, reset restores the default view. Exits with an error on any problem.
"""
import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
URL = "http://127.0.0.1:8050"
VIEWPORTS = [(1280, 720), (1366, 768), (1440, 900), (1920, 1080)]


def wait_for_server(seconds=90):
    end = time.time() + seconds
    while time.time() < end:
        try:
            with urllib.request.urlopen(URL + "/_dash-layout", timeout=3) as r:
                if r.status == 200:
                    return True
        except OSError:
            time.sleep(1)
    return False


def settle(page):
    page.wait_for_load_state("networkidle")
    page.wait_for_function("() => !document.querySelector('._dash-loading') && "
                           "!document.querySelector('[data-dash-is-loading=\"true\"]')", timeout=30000)
    page.wait_for_timeout(400)


def text(page, selector):
    return page.locator(selector).first.inner_text().strip()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--shots", help="folder for the screenshots (PNG)")
    parser.add_argument("--server-python", default=sys.executable, help="Python that runs the dashboard")
    parser.add_argument("--json", help="save the results as JSON")
    args = parser.parse_args()
    shots = Path(args.shots) if args.shots else None
    if shots:
        shots.mkdir(parents=True, exist_ok=True)

    server = subprocess.Popen([args.server_python, str(ROOT / "dashboard" / "app.py")], cwd=ROOT,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=os.environ.copy())
    results, problems = {"viewports": {}, "timings_s": {}}, []

    def expect(ok, msg):
        if not ok:
            problems.append(msg)

    try:
        t0 = time.time()
        if not wait_for_server():
            raise SystemExit("the dashboard did not start:\n" + server.stdout.read1(5000).decode(errors="replace"))
        results["timings_s"]["server_start"] = round(time.time() - t0, 1)
        with sync_playwright() as p:
            browser = p.chromium.launch()
            for width, height in VIEWPORTS:
                page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=2)
                errors = []
                page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda e: errors.append(str(e)))
                t = time.time()
                page.goto(URL)
                settle(page)
                load_s = round(time.time() - t, 2)
                info = {"first_load_s": load_s}
                overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
                expect(overflow <= 0, f"{width}x{height}: page is {overflow}px wider than the window")
                info["horizontal_overflow_px"] = max(overflow, 0)
                # charts fit their panels
                wide = page.evaluate("""() => [...document.querySelectorAll('.panel')].filter(p =>
                        p.scrollWidth > p.clientWidth + 2).length""")
                expect(wide == 0, f"{width}x{height}: {wide} panels have content wider than the panel")
                default = text(page, "#o-usable")
                expect(text(page, ".pills label:has(input:checked)") == "20 %", "default cloud limit is not 20 %")

                if (width, height) == (1440, 900):          # full interaction pass on the demo size
                    if shots:
                        page.screenshot(path=str(shots / "01_overview_default.png"), full_page=True)
                    values = {}
                    for label in ["10 %", "30 %", "50 %", "20 %"]:
                        t = time.time()
                        page.locator(".pills label", has_text=label).click()
                        settle(page)
                        results["timings_s"][f"cloud {label}"] = round(time.time() - t, 2)
                        values[label] = text(page, "#o-usable")
                        expect(text(page, "#cloud-tag") == ("approved rule" if label == "20 %" else "exploratory"),
                               f"cloud tag wrong for {label}")
                        if shots and label in ("10 %", "50 %"):
                            page.screenshot(path=str(shots / f"02_overview_cloud_{label[:2].strip()}.png"))
                    nums = [int(values[k].replace(",", "")) for k in ["10 %", "20 %", "30 %", "50 %"]]
                    expect(nums == sorted(nums) and nums[0] < nums[-1], f"usable days do not grow with the limit: {nums}")
                    expect(values["20 %"] == default, "back at 20 % the number differs from the default")
                    info["usable_days_by_limit"] = dict(zip(["10", "20", "30", "50"], nums))

                    # month
                    page.locator("#month").click()
                    page.locator(".VirtualizedSelectOption").nth(4).click()
                    settle(page)
                    month_value = text(page, "#o-usable")
                    expect(month_value != default, "changing the month does not change the usable days")
                    if shots:
                        page.screenshot(path=str(shots / "03_overview_month.png"))
                    # ranking click chooses a district
                    t = time.time()
                    bar = page.locator("#ranking .bars path").last.bounding_box()      # the top bar, as a user clicks it
                    page.mouse.click(bar["x"] + bar["width"] / 2, bar["y"] + bar["height"] / 2)
                    settle(page)
                    results["timings_s"]["ranking click"] = round(time.time() - t, 2)
                    chosen = text(page, "#district .Select-value-label")
                    expect(chosen != "All districts", "a click on the ranking does not choose a district")
                    if shots:
                        page.screenshot(path=str(shots / "04_overview_district.png"))
                    # map click (centre of the map)
                    box = page.locator("#map").bounding_box()
                    page.mouse.click(box["x"] + box["width"] * 0.45, box["y"] + box["height"] * 0.5)
                    settle(page)
                    after_map = text(page, "#district .Select-value-label")
                    info["map_click_district"] = after_map
                    expect(after_map not in ("All districts", ""), "a click on the map does not choose a district")
                    # pages
                    for tab, name in [("District explorer", "05_district_explorer"), ("Catalogue delay", "06_catalogue_delay"),
                                      ("Weather comparison", "07_weather_comparison"), ("Pipeline health", "08_pipeline_health")]:
                        t = time.time()
                        page.locator(".nav-tab", has_text=tab).click()
                        settle(page)
                        results["timings_s"][tab] = round(time.time() - t, 2)
                        expect(page.locator(".nav-tab--on").inner_text().strip() == tab, f"{tab} did not open")
                        bar_shown = page.locator("#filter-bar").is_visible()
                        expect(bar_shown == (tab != "Pipeline health"), f"{tab}: filter bar visible = {bar_shown}")
                        if shots:
                            page.screenshot(path=str(shots / f"{name}.png"), full_page=True)
                    expect(text(page, "#district .Select-value-label") == after_map, "district lost when changing page")
                    # reset
                    page.locator(".nav-tab", has_text="Overview").click()
                    page.locator("#reset").click()
                    settle(page)
                    expect(text(page, "#o-usable") == default and text(page, "#district .Select-value-label") == "All districts",
                           "reset does not restore the default view")
                expect(not errors, f"{width}x{height}: console errors {errors[:3]}")
                info["console_errors"] = len(errors)
                results["viewports"][f"{width}x{height}"] = info
                page.close()
            browser.close()
    finally:
        server.terminate()
        server.wait(timeout=20)

    results["problems"] = problems
    if args.json:
        Path(args.json).write_text(json.dumps(results, indent=1))
    print(json.dumps(results, indent=1))
    if problems:
        print("FAILED:\n- " + "\n- ".join(problems))
        sys.exit(1)
    print(f"OK: browser test passed at {', '.join(results['viewports'])}")


if __name__ == "__main__":
    main()
