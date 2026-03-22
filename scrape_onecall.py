#!/usr/bin/env python3
"""Scrape NestenNy Apple products from OneCall and update an existing Excel file."""

import re
import sys
from datetime import date

from openpyxl import load_workbook
from playwright.sync_api import sync_playwright

URL = "https://nettbutikk.onecall.no/?c=NESTENNY&b=APPLE"


def scrape_products():
    """Scrape product names and prices from OneCall."""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(URL, wait_until="networkidle")

        # Scroll down to trigger lazy-loaded products
        prev_count = 0
        for _ in range(20):
            page.evaluate("window.scrollBy(0, 800)")
            page.wait_for_timeout(500)
            cards = page.query_selector_all("a[href*='/products/']")
            if len(cards) == prev_count:
                break
            prev_count = len(cards)

        cards = page.query_selector_all("a[href*='/products/']")
        products = {}
        seen = set()

        for card in cards:
            try:
                text = card.inner_text().strip()
                lines = [l.strip() for l in text.splitlines() if l.strip()]

                if len(lines) < 3:
                    continue

                name = None
                for i, line in enumerate(lines):
                    if line.upper() == "APPLE" and i + 1 < len(lines):
                        name = lines[i + 1]
                        break
                if not name:
                    continue

                href = card.get_attribute("href") or ""
                key = f"{name}|{href}"
                if key in seen:
                    continue
                seen.add(key)

                price = ""
                for i, line in enumerate(lines):
                    if line == "Fra" and i + 1 < len(lines):
                        candidate = lines[i + 1]
                        if re.match(r"[\d\s]+,–", candidate):
                            price = candidate

                # Strip "NestenNy" and clean up the name
                clean_name = re.sub(r"\s*NestenNy\s*", "", name).strip()

                numeric = re.sub(r"[^\d]", "", price)
                price_val = int(numeric) if numeric else None

                products[clean_name] = price_val
            except Exception:
                continue

        browser.close()
    return products


def update_excel(filepath, products):
    """Update column A (names) and column C (prices) in existing Excel file."""
    wb = load_workbook(filepath)
    ws = wb.active

    today = date.today()
    ws["C1"] = f"Pris OneCall (hentet {today.strftime('%d.%m')})"

    # Write scraped products starting at row 2
    for row_idx, (name, price) in enumerate(products.items(), start=2):
        ws[f"A{row_idx}"] = name
        ws[f"C{row_idx}"] = price

    # Clear leftover rows if the old sheet had more products
    row = len(products) + 2
    while ws[f"A{row}"].value is not None:
        ws[f"A{row}"] = None
        ws[f"C{row}"] = None
        row += 1

    wb.save(filepath)
    print(f"Updated {len(products)} products in {filepath}")
    for name, price in products.items():
        print(f"  {name}: {price}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python scrape_onecall.py <path-to-excel-file>")
        sys.exit(1)

    filepath = sys.argv[1]
    products = scrape_products()
    update_excel(filepath, products)
